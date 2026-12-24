#include "upload.h"

#include <cmath>
#include <limits>

#include "check.h"

using std::chrono::milliseconds;

int main() {
    const double infinity = std::numeric_limits<double>::infinity();
    CHECK(usable(0, kMaxHeartRate) == 0.0);
    CHECK(usable(300, kMaxHeartRate) == 300.0);
    CHECK(!usable(300.1, kMaxHeartRate));
    CHECK(!usable(-1, kMaxHeartRate));
    CHECK(usable(100, kMaxMotionG) == 100.0);
    CHECK(!usable(100.1, kMaxMotionG));
    CHECK(!usable(-0.1, kMaxMotionG));
    CHECK(!usable(std::nan(""), kMaxMotionG));
    CHECK(!usable(infinity, kMaxMotionG));
    CHECK(!usable(-infinity, kMaxMotionG));

    CHECK(classify(200) == Outcome::Delivered);
    for (long status : {0, 408, 429, 500, 503}) CHECK(classify(status) == Outcome::Retry);
    for (long status : {400, 404, 409, 422}) CHECK(classify(status) == Outcome::Rejected);

    std::mt19937 random(1);
    for (int i = 0; i < 1000; ++i) {
        const auto first = backoff(milliseconds(1000), 0, random);
        CHECK(first >= milliseconds(500) && first <= milliseconds(1000));
        const auto fourth = backoff(milliseconds(1000), 3, random);
        CHECK(fourth >= milliseconds(4000) && fourth <= milliseconds(8000));
        const auto late = backoff(milliseconds(1000), 1000000, random);
        CHECK(late >= milliseconds(15000) && late <= milliseconds(30000));
    }

    CHECK(!in_simulated_outage(milliseconds(0)));
    CHECK(!in_simulated_outage(milliseconds(139999)));
    CHECK(in_simulated_outage(milliseconds(140000)));
    CHECK(in_simulated_outage(milliseconds(179999)));
    CHECK(!in_simulated_outage(milliseconds(180000)));

    const UploadConfig config{"", "dev-1", 7, milliseconds(1), false};
    const std::vector<Sample> batch = {{3, 1767261600005, 71.6, 1.5}, {4, 1767261601000, {}, {}}};
    CHECK(to_json(config, "abc", batch) ==
          R"({"device_id":"dev-1","session_id":"abc","athlete_id":7,"simulated":true,"samples":[)"
          R"({"seq":3,"recorded_at":"2026-01-01T10:00:00.005Z","heart_rate":72,"motion_g":1.500000},)"
          R"({"seq":4,"recorded_at":"2026-01-01T10:00:01.000Z","heart_rate":null,"motion_g":null}]})");

    const UploadConfig watch{"", "dev-1", 7, milliseconds(1), false, false};
    CHECK(to_json(watch, "abc", {}) ==
          R"({"device_id":"dev-1","session_id":"abc","athlete_id":7,"simulated":false,"samples":[]})");

    std::cout << "upload_test passed\n";
}
