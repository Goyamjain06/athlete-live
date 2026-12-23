#pragma once

#include <random>

struct RawReading {
    double heart_rate;  // NaN when the sensor lost contact
    double motion_g;
};

// Invented numbers for demos. This does not model human physiology.
class Simulator {
public:
    RawReading next();

private:
    std::mt19937 random_{std::random_device{}()};
    double heart_rate_ = 90;
    double target_ = 120;
};
