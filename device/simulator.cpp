#include "simulator.h"

#include <cmath>
#include <limits>

RawReading Simulator::next() {
    std::uniform_real_distribution<double> chance(0, 1);

    // A new effort level about once a minute, approached gradually.
    if (chance(random_) < 1.0 / 60) {
        target_ = std::uniform_real_distribution<double>(80, 175)(random_);
    }
    heart_rate_ += (target_ - heart_rate_) * 0.05;

    RawReading reading;
    reading.heart_rate = heart_rate_ + std::normal_distribution<double>(0, 1)(random_);
    const double effort = (heart_rate_ - 80) / 100;
    reading.motion_g = std::abs(std::normal_distribution<double>(1 + effort, 0.2)(random_));

    if (chance(random_) < 0.01) {
        reading.heart_rate = std::numeric_limits<double>::quiet_NaN();
    }
    return reading;
}
