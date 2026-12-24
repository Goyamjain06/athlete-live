#pragma once

#include <random>

struct RawReading {
    double heart_rate;  // NaN when the sensor lost contact
    double motion_g;
};

enum class Effort { Resting, Steady, Intervals };

// Invented numbers for demos. This does not model human physiology.
class Simulator {
public:
    Simulator(Effort effort, bool loses_contact);

    // Call once per simulated second.
    RawReading next();

private:
    double target() const;

    Effort effort_;
    bool loses_contact_;
    std::mt19937 random_{std::random_device{}()};
    double personal_offset_;  // so two athletes with the same effort differ
    int second_;
    double heart_rate_;
};
