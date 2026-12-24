#include "simulator.h"

#include <cmath>

#include "check.h"

namespace {

struct Summary {
    double average;
    int missing;
};

Summary run(Effort effort, bool loses_contact) {
    Simulator sensor(effort, loses_contact);
    double sum = 0;
    int missing = 0;
    for (int i = 0; i < 600; ++i) {
        const RawReading reading = sensor.next();
        CHECK(reading.motion_g >= 0 && reading.motion_g < 10);
        if (std::isnan(reading.heart_rate)) {
            ++missing;
            continue;
        }
        CHECK(reading.heart_rate > 40 && reading.heart_rate < 200);
        sum += reading.heart_rate;
    }
    return {sum / (600 - missing), missing};
}

}  // namespace

int main() {
    const Summary resting = run(Effort::Resting, false);
    const Summary steady = run(Effort::Steady, false);
    CHECK(resting.average < 80 && steady.average > 120);
    CHECK(resting.missing == 0 && steady.missing == 0);
    CHECK(run(Effort::Intervals, false).missing == 0);

    const int missing = run(Effort::Steady, true).missing;
    CHECK(missing > 0 && missing < 200);
    std::cout << "simulator_test passed\n";
}
