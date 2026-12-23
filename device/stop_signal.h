#pragma once

#include <chrono>
#include <condition_variable>
#include <mutex>

// Lets a sleeping thread wake at once on shutdown instead of finishing its sleep.
class StopSignal {
public:
    void request() {
        {
            std::lock_guard<std::mutex> lock(mutex_);
            stopped_ = true;
        }
        changed_.notify_all();
    }

    // Returns true if shutdown was requested before the deadline.
    bool wait_until(std::chrono::steady_clock::time_point deadline) {
        std::unique_lock<std::mutex> lock(mutex_);
        return changed_.wait_until(lock, deadline, [this] { return stopped_; });
    }

    bool wait_for(std::chrono::milliseconds duration) {
        return wait_until(std::chrono::steady_clock::now() + duration);
    }

private:
    std::mutex mutex_;
    std::condition_variable changed_;
    bool stopped_ = false;
};
