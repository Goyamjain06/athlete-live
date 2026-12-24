#include <curl/curl.h>
#include <pthread.h>

#include <chrono>
#include <csignal>
#include <cstdlib>
#include <iostream>
#include <regex>
#include <stdexcept>
#include <string>
#include <thread>

#include "queue.h"
#include "simulator.h"
#include "stop_signal.h"
#include "upload.h"

using std::chrono::milliseconds;

namespace {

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

void sample_loop(Queue& queue, Simulator& sensor, milliseconds interval, StopSignal& stop) {
    int lost = 0;
    // Absolute deadlines: sleeping a fixed time after each write would drift.
    auto next = std::chrono::steady_clock::now();
    while (!stop.wait_until(next)) {
        const RawReading raw = sensor.next();
        Sample sample;
        sample.ts_ms = std::chrono::duration_cast<milliseconds>(
                           std::chrono::system_clock::now().time_since_epoch())
                           .count();
        sample.heart_rate = usable(raw.heart_rate, kMaxHeartRate);
        sample.motion = usable(raw.motion_g, kMaxMotionG);
        next += interval;
        try {
            queue.push(sample);
        } catch (const std::runtime_error& error) {
            // Exiting would not help, a restart meets the same full disk. Staying
            // alive means sampling resumes as soon as writes work again.
            if (lost == 0) {
                std::cerr << "cannot save samples: " << error.what() << std::endl;
            }
            ++lost;
            continue;
        }
        if (lost > 0) {
            std::cerr << "saving samples again, " << lost << " lost" << std::endl;
            lost = 0;
        }
    }
    if (lost > 0) {
        std::cerr << "stopping while samples cannot be saved, " << lost << " lost" << std::endl;
    }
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

    const std::string fault = env("FAULT", "none");
    config.simulate_outages = fault == "network";
    Simulator sensor(effort_from(env("EFFORT", "steady")), sensor_fault_from(fault));

    Queue queue(env("QUEUE_PATH", "queue.db"));

    // Blocked before any thread starts, so every thread inherits the mask and
    // only the sigwait below receives the signal.
    sigset_t shutdown_signals;
    sigemptyset(&shutdown_signals);
    sigaddset(&shutdown_signals, SIGTERM);
    sigaddset(&shutdown_signals, SIGINT);
    pthread_sigmask(SIG_BLOCK, &shutdown_signals, nullptr);

    StopSignal stop;
    std::thread sampler([&] { sample_loop(queue, sensor, interval, stop); });
    std::thread uploader([&] { upload_loop(queue, config, stop); });
    std::cerr << "device " << config.device_id << " session " << queue.session_id()
              << " started with " << queue.size() << " queued" << std::endl;

    int received = 0;
    sigwait(&shutdown_signals, &received);
    stop.request();
    sampler.join();
    uploader.join();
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
