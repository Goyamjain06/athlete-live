#include "simulator.h"

#include <cmath>

#include "check.h"

namespace {

struct Summary {
    double average = 0;
    int missing = 0;
    int above_180 = 0;
    int shaking = 0;
};

Summary run(Effort effort, SensorFault fault = SensorFault::None) {
    Simulator sensor(effort, fault);
    Summary summary;
    double sum = 0;
    for (int i = 0; i < 630; ++i) {
        const RawReading reading = sensor.next();
        CHECK(reading.motion_g >= 0 && reading.motion_g < 10);
        summary.shaking += reading.motion_g > 3.5;
        if (std::isnan(reading.heart_rate)) {
            ++summary.missing;
            continue;
        }
        CHECK(reading.heart_rate > 40 && reading.heart_rate < 240);
        summary.above_180 += reading.heart_rate > 180;
        sum += reading.heart_rate;
    }
    summary.average = sum / (630 - summary.missing);
    return summary;
}

}  // namespace

int main() {
    const Summary resting = run(Effort::Resting);
    const Summary steady = run(Effort::Steady);
    CHECK(resting.average < 80 && steady.average > 120);
    for (const Summary& healthy : {resting, steady, run(Effort::Intervals)}) {
        CHECK(healthy.missing == 0 && healthy.shaking == 0);
    }
    CHECK(steady.above_180 == 0);
    // Three cycles, each at least 40 seconds above the alert limit.
    CHECK(run(Effort::Overload).above_180 >= 120);

    const Summary contact = run(Effort::Steady, SensorFault::Contact);
    CHECK(contact.missing > 0 && contact.missing < 200);
    const Summary spike = run(Effort::Steady, SensorFault::Spike);
    CHECK(spike.above_180 >= 8 && spike.above_180 <= 9);
    const Summary motion = run(Effort::Steady, SensorFault::Motion);
    CHECK(motion.shaking > 0 && motion.shaking < 100);
    std::cout << "simulator_test passed\n";
}
