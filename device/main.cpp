#include <curl/curl.h>
#include <poll.h>
#include <pthread.h>
#include <unistd.h>

#include <chrono>
#include <csignal>
#include <cstdlib>
#include <iostream>
#include <regex>
#include <stdexcept>
#include <string>
#include <thread>

#include "queue.h"
#include "sample_line.h"
#include "simulator.h"
#include "stop_signal.h"
#include "upload.h"

using std::chrono::milliseconds;

namespace {

constexpr milliseconds kLastUploads{10000};

std::string env(const char* name, const std::string& fallback) {
    const char* value = std::getenv(name);
    return value ? value : fallback;
}

int positive_env(const char* name, const std::string& fallback) {
    const std::string text = env(name, fallback);
    if (!std::regex_match(text, std::regex("[1-9][0-9]{0,8}"))) {
        throw std::runtime_error(std::string(name) + " must be a positive whole number");
    }
    return std::stoi(text);
}

Effort effort_from(const std::string& name) {
    if (name == "resting") return Effort::Resting;
    if (name == "steady") return Effort::Steady;
    if (name == "intervals") return Effort::Intervals;
    if (name == "overload") return Effort::Overload;
    throw std::runtime_error("EFFORT must be resting, steady, intervals or overload");
}

// "network" is not a sensor fault. The uploader simulates it.
SensorFault sensor_fault_from(const std::string& name) {
    if (name == "none" || name == "network") return SensorFault::None;
    if (name == "contact") return SensorFault::Contact;
    if (name == "spike") return SensorFault::Spike;
    if (name == "motion") return SensorFault::Motion;
    throw std::runtime_error("FAULT must be none, contact, spike, motion or network");
}

std::int64_t now_ms() {
    return std::chrono::duration_cast<milliseconds>(
               std::chrono::system_clock::now().time_since_epoch())
        .count();
}

// Saves samples and counts the ones that could not be saved.
class Recorder {
public:
    explicit Recorder(Queue& queue) : queue_(queue) {}

    void save(const Sample& sample) {
        try {
            queue_.push(sample);
        } catch (const std::runtime_error& error) {
            // Exiting would not help, a restart meets the same full disk. Staying
            // alive means sampling resumes as soon as writes work again.
            if (lost_ == 0) {
                std::cerr << "cannot save samples: " << error.what() << std::endl;
            }
            ++lost_;
            return;
        }
        if (lost_ > 0) {
            std::cerr << "saving samples again, " << lost_ << " lost" << std::endl;
            lost_ = 0;
        }
    }

    void report_lost() const {
        if (lost_ > 0) {
            std::cerr << "stopping while samples cannot be saved, " << lost_ << " lost"
                      << std::endl;
        }
    }

private:
    Queue& queue_;
    int lost_ = 0;
};

void simulator_loop(Queue& queue, Simulator& sensor, milliseconds interval, StopSignal& stop) {
    Recorder recorder(queue);
    // Absolute deadlines: sleeping a fixed time after each write would drift.
    auto next = std::chrono::steady_clock::now();
    while (!stop.wait_until(next)) {
        const RawReading raw = sensor.next();
        Sample sample;
        sample.ts_ms = now_ms();
        sample.heart_rate = usable(raw.heart_rate, kMaxHeartRate);
        sample.motion = usable(raw.motion_g, kMaxMotionG);
        next += interval;
        recorder.save(sample);
    }
    recorder.report_lost();
}

// Returns true when the input ended, false when stop was requested.
bool stdin_loop(Queue& queue, StopSignal& stop) {
    Recorder recorder(queue);
    std::string received;
    char buffer[4096];
    pollfd input{STDIN_FILENO, POLLIN, 0};
    bool ended = false;
    while (!ended && !stop.wait_for(milliseconds(0))) {
        // read alone could block forever and never notice a stop request.
        if (poll(&input, 1, 100) <= 0) continue;
        const ssize_t count = read(STDIN_FILENO, buffer, sizeof buffer);
        if (count <= 0) {
            ended = true;
            continue;
        }
        received.append(buffer, static_cast<std::size_t>(count));
        std::size_t end;
        while ((end = received.find('\n')) != std::string::npos) {
            const std::string line = received.substr(0, end);
            received.erase(0, end + 1);
            if (const auto sample = parse_line(line)) {
                recorder.save(*sample);
            } else {
                std::cerr << "ignored a line that is not a sample" << std::endl;
            }
        }
    }
    recorder.report_lost();
    return ended;
}

// A new upload loop, because the old one may be in the middle of a long backoff.
void upload_the_rest(Queue& queue, const UploadConfig& config,
                     std::chrono::steady_clock::time_point deadline) {
    StopSignal stop;
    std::thread uploader([&] { upload_loop(queue, config, stop); });
    sigset_t pending;
    do {
        sigpending(&pending);
    } while (queue.size() > 0 && !sigismember(&pending, SIGTERM) &&
             std::chrono::steady_clock::now() < deadline && !stop.wait_for(milliseconds(50)));
    stop.request();
    uploader.join();
}

void run() {
    UploadConfig config;
    config.url = env("SERVER_URL", "http://127.0.0.1:8000/ingest");
    config.device_id = env("DEVICE_ID", "sim-1");
    // Goes into JSON unescaped, so only the characters the server allows.
    if (!std::regex_match(config.device_id, std::regex("[A-Za-z0-9_-]{1,64}"))) {
        throw std::runtime_error("DEVICE_ID must be 1-64 letters, digits, _ or -");
    }
    config.athlete_id = positive_env("ATHLETE_ID", "1");
    config.backoff_base = milliseconds(positive_env("BACKOFF_BASE_MS", "1000"));
    const milliseconds interval(positive_env("SAMPLE_INTERVAL_MS", "1000"));

    const std::string source = env("SOURCE", "simulator");
    if (source != "simulator" && source != "stdin") {
        throw std::runtime_error("SOURCE must be simulator or stdin");
    }
    const bool from_stdin = source == "stdin";
    config.simulated = !from_stdin;

    const std::string fault = env("FAULT", "none");
    config.simulate_outages = !from_stdin && fault == "network";
    Simulator sensor(effort_from(env("EFFORT", "steady")), sensor_fault_from(fault));

    Queue queue(env("QUEUE_PATH", "queue.db"));

    // Blocked before any thread starts, so every thread inherits the mask and
    // only the sigwait below receives the signal.
    sigset_t shutdown_signals;
    sigemptyset(&shutdown_signals);
    sigaddset(&shutdown_signals, SIGTERM);
    if (from_stdin) {
        // Ctrl+C reaches the script on the other end of the pipe too. It stops, the
        // input ends, and that is the signal to finish here.
        std::signal(SIGINT, SIG_IGN);
    } else {
        sigaddset(&shutdown_signals, SIGINT);
    }
    pthread_sigmask(SIG_BLOCK, &shutdown_signals, nullptr);

    StopSignal stop;
    bool input_ended = false;  // written by the sampler, read after it has joined
    std::thread sampler([&] {
        if (from_stdin) {
            input_ended = stdin_loop(queue, stop);
            if (input_ended) kill(getpid(), SIGTERM);  // wakes the sigwait below
        } else {
            simulator_loop(queue, sensor, interval, stop);
        }
    });
    std::thread uploader([&] { upload_loop(queue, config, stop); });
    std::cerr << "device " << config.device_id << " session " << queue.session_id()
              << " started with " << queue.size() << " queued" << std::endl;

    int received = 0;
    sigwait(&shutdown_signals, &received);
    // The last request may still run after the deadline, so leave room for it.
    const auto deadline = std::chrono::steady_clock::now() + kLastUploads - kRequestTimeout;
    stop.request();
    sampler.join();
    uploader.join();
    if (input_ended) upload_the_rest(queue, config, deadline);
    std::cerr << "stopped with " << queue.size() << " queued" << std::endl;
}

}  // namespace

int main() {
    curl_global_init(CURL_GLOBAL_DEFAULT);
    try {
        run();
    } catch (const std::exception& error) {
        std::cerr << "fatal: " << error.what() << std::endl;
        return 1;
    }
    curl_global_cleanup();
    return 0;
}
