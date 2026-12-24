#include "simulator.h"

#include <cmath>
#include <limits>

namespace {

constexpr int kIntervalSeconds = 60;  // hard for this long, then easy for as long
constexpr int kContactCycle = 75;
constexpr int kContactLost = 12;

}  // namespace

Simulator::Simulator(Effort effort, bool loses_contact)
    : effort_(effort),
      loses_contact_(loses_contact),
      personal_offset_(std::uniform_real_distribution<double>(-8, 8)(random_)),
      second_(std::uniform_int_distribution<int>(0, 2 * kIntervalSeconds)(random_)),
      heart_rate_(target()) {}

double Simulator::target() const {
    switch (effort_) {
        case Effort::Resting:
            return 64 + personal_offset_;
        case Effort::Steady:
            return 142 + personal_offset_;
        case Effort::Intervals:
            break;
    }
    const bool hard = second_ / kIntervalSeconds % 2 == 0;
    return (hard ? 172 : 112) + personal_offset_;
}

RawReading Simulator::next() {
    ++second_;
    const double goal = target();
    heart_rate_ += (goal - heart_rate_) * 0.05;

    RawReading reading;
    reading.heart_rate = heart_rate_ + std::normal_distribution<double>(0, 1)(random_);
    // Movement changes at once when the effort does; heart rate follows slowly.
    const double effort = (goal - 60) / 100;
    reading.motion_g =
        std::abs(std::normal_distribution<double>(1 + effort, 0.02 + 0.15 * effort)(random_));

    if (loses_contact_ && second_ % kContactCycle < kContactLost) {
        reading.heart_rate = std::numeric_limits<double>::quiet_NaN();
    }
    return reading;
}
