#pragma once

#include <cstdint>
#include <optional>

constexpr double kMaxHeartRate = 300;
constexpr double kMaxMotionG = 100;

struct Sample {
    std::int64_t seq = 0;  // assigned by Queue::push
    std::int64_t ts_ms = 0;
    std::optional<double> heart_rate;
    std::optional<double> motion;
};

// The server rejects a whole batch for one impossible value, so impossible
// values become "no reading" before they are queued. NaN fails both comparisons.
inline std::optional<double> usable(double value, double max) {
    if (value >= 0 && value <= max) return value;
    return std::nullopt;
}
