#include "upload.h"

#include <curl/curl.h>

#include <algorithm>
#include <cmath>
#include <cstdio>
#include <ctime>
#include <iostream>
#include <memory>
#include <stdexcept>

using std::chrono::milliseconds;

namespace {

constexpr milliseconds kMaxBackoff{30000};
constexpr milliseconds kIdleWait{200};
constexpr milliseconds kOutageCycle{180000};
constexpr milliseconds kOutageLength{40000};

std::string iso_utc(std::int64_t ts_ms) {
    const std::time_t seconds = ts_ms / 1000;
    std::tm utc{};
    gmtime_r(&seconds, &utc);
    char date[32];
    std::strftime(date, sizeof date, "%Y-%m-%dT%H:%M:%S", &utc);
    char out[48];
    std::snprintf(out, sizeof out, "%s.%03dZ", date, static_cast<int>(ts_ms % 1000));
    return out;
}

std::size_t append_body(char* data, std::size_t size, std::size_t count, void* body) {
    static_cast<std::string*>(body)->append(data, size * count);
    return size * count;
}

class HttpClient {
public:
    explicit HttpClient(const std::string& url)
        : curl_(curl_easy_init(), curl_easy_cleanup),
          headers_(curl_slist_append(nullptr, "Content-Type: application/json"),
                   curl_slist_free_all) {
        if (!curl_ || !headers_) throw std::runtime_error("curl init failed");
        curl_easy_setopt(curl_.get(), CURLOPT_URL, url.c_str());
        curl_easy_setopt(curl_.get(), CURLOPT_HTTPHEADER, headers_.get());
        curl_easy_setopt(curl_.get(), CURLOPT_WRITEFUNCTION, append_body);
        curl_easy_setopt(curl_.get(), CURLOPT_WRITEDATA, &response_);
        // Shutdown waits for the current request, so the total must stay below
        // the 10 seconds Docker allows between SIGTERM and SIGKILL.
        curl_easy_setopt(curl_.get(), CURLOPT_CONNECTTIMEOUT_MS, 3000L);
        curl_easy_setopt(curl_.get(), CURLOPT_TIMEOUT_MS,
                         static_cast<long>(kRequestTimeout.count()));
        // curl's default timeout uses SIGALRM, which is unsafe with threads.
        curl_easy_setopt(curl_.get(), CURLOPT_NOSIGNAL, 1L);
    }

    // Returns the HTTP status, or 0 if no complete response arrived.
    long post(const std::string& body) {
        response_.clear();
        curl_easy_setopt(curl_.get(), CURLOPT_POSTFIELDS, body.c_str());
        curl_easy_setopt(curl_.get(), CURLOPT_POSTFIELDSIZE, static_cast<long>(body.size()));
        const CURLcode rc = curl_easy_perform(curl_.get());
        if (rc != CURLE_OK) {
            response_ = curl_easy_strerror(rc);
            return 0;
        }
        long status = 0;
        curl_easy_getinfo(curl_.get(), CURLINFO_RESPONSE_CODE, &status);
        return status;
    }

    // Response body, or curl's error text when post() returned 0.
    const std::string& response() const { return response_; }

private:
    std::unique_ptr<CURL, decltype(&curl_easy_cleanup)> curl_;
    std::unique_ptr<curl_slist, decltype(&curl_slist_free_all)> headers_;
    std::string response_;
};

}  // namespace

Outcome classify(long http_status) {
    if (http_status == 200) return Outcome::Delivered;
    if (http_status == 408 || http_status == 429) return Outcome::Retry;
    if (http_status >= 400 && http_status < 500) return Outcome::Rejected;
    return Outcome::Retry;
}

std::string to_json(const UploadConfig& config, const std::string& session_id,
                    const std::vector<Sample>& batch) {
    std::string json = "{\"device_id\":\"" + config.device_id +
                       "\",\"session_id\":\"" + session_id +
                       "\",\"athlete_id\":" + std::to_string(config.athlete_id) +
                       ",\"simulated\":" + (config.simulated ? "true" : "false") + ",\"samples\":[";
    for (std::size_t i = 0; i < batch.size(); ++i) {
        const Sample& s = batch[i];
        if (i > 0) json += ',';
        json += "{\"seq\":" + std::to_string(s.seq) +
                ",\"recorded_at\":\"" + iso_utc(s.ts_ms) + "\",\"heart_rate\":";
        // The server stores whole beats per minute and rejects fractions.
        json += s.heart_rate ? std::to_string(std::lround(*s.heart_rate)) : "null";
        json += ",\"motion_g\":";
        json += s.motion ? std::to_string(*s.motion) : "null";
        json += '}';
    }
    return json + "]}";
}

milliseconds backoff(milliseconds base, int failures, std::mt19937& random) {
    // The shift is capped so a long outage cannot overflow it.
    const auto ceiling = std::min(kMaxBackoff, base * (1 << std::min(failures, 10)));
    // Half fixed, half random: always some pause, but devices that failed
    // together do not all come back at the same moment.
    std::uniform_int_distribution<milliseconds::rep> delay(ceiling.count() / 2,
                                                           ceiling.count());
    return milliseconds(delay(random));
}

bool in_simulated_outage(milliseconds since_start) {
    return since_start % kOutageCycle >= kOutageCycle - kOutageLength;
}

void upload_loop(Queue& queue, const UploadConfig& config, StopSignal& stop) {
    HttpClient http(config.url);
    std::mt19937 random{std::random_device{}()};
    int failures = 0;
    int queue_errors = 0;
    milliseconds wait{0};
    const auto started = std::chrono::steady_clock::now();

    while (!stop.wait_for(wait)) {
        // Sampling goes on, so the queue fills and catches up later as it would
        // for an athlete who runs out of range.
        const auto running = std::chrono::steady_clock::now() - started;
        if (config.simulate_outages &&
            in_simulated_outage(std::chrono::duration_cast<milliseconds>(running))) {
            wait = kIdleWait;
            continue;
        }
        try {
            const std::vector<Sample> batch = queue.peek(kMaxBatch);
            if (batch.empty()) {
                wait = kIdleWait;
                continue;
            }

            const long status = http.post(to_json(config, queue.session_id(), batch));
            const Outcome outcome = classify(status);
            if (outcome == Outcome::Retry) {
                wait = backoff(config.backoff_base, failures++, random);
                std::cerr << "upload failed, status " << status << ": " << http.response()
                          << "; " << queue.size() << " queued, retry in " << wait.count()
                          << " ms" << std::endl;
                continue;
            }
            if (outcome == Outcome::Delivered) {
                queue.remove(batch);
            } else {
                queue.reject(batch, static_cast<int>(status));
                std::cerr << "rejected seq " << batch.front().seq << "-" << batch.back().seq
                          << ", status " << status << ": " << http.response() << std::endl;
            }
        } catch (const std::runtime_error& error) {
            // The batch is still queued and will be sent again. That is safe, the
            // server ignores duplicates, but without a pause it would never stop.
            wait = backoff(config.backoff_base, failures++, random);
            if (queue_errors++ == 0) {
                std::cerr << "queue error, will retry: " << error.what() << std::endl;
            }
            continue;
        }

        wait = milliseconds(0);
        failures = 0;
        if (queue_errors > 0) {
            std::cerr << "queue works again after " << queue_errors << " errors" << std::endl;
            queue_errors = 0;
        }
    }
}
