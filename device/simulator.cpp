#include "simulator.h"

#include <cmath>
#include <limits>

namespace {

constexpr int kIntervalSeconds = 60;  // hard for this long, then easy for as long
// Long enough above 180 bpm to start an alert, then low enough to end it.
constexpr int kOverloadHard = 120;
constexpr int kOverloadEasy = 90;

constexpr int kFaultCycle = 75;
constexpr int kContactLost = 12;
constexpr int kShaking = 8;

}  // namespace

Simulator::Simulator(Effort effort, SensorFault fault)
    : effort_(effort),
      fault_(fault),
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
            return (second_ / kIntervalSeconds % 2 == 0 ? 172 : 112) + personal_offset_;
        case Effort::Overload:
            break;
    }
    const bool hard = second_ % (kOverloadHard + kOverloadEasy) < kOverloadHard;
    return (hard ? 194 : 130) + personal_offset_;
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

    const int in_cycle = second_ % kFaultCycle;
    if (fault_ == SensorFault::Contact && in_cycle < kContactLost) {
        reading.heart_rate = std::numeric_limits<double>::quiet_NaN();
    }
    if (fault_ == SensorFault::Spike && in_cycle == 0) reading.heart_rate += 70;
    if (fault_ == SensorFault::Motion && in_cycle < kShaking) reading.motion_g += 3;
    return reading;
}
