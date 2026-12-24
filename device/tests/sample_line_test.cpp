#include "sample_line.h"

#include "check.h"

int main() {
    const auto reading = parse_line("1767261600005 127");
    CHECK(reading && reading->ts_ms == 1767261600005 && reading->heart_rate == 127);
    CHECK(!reading->motion);

    const auto silence = parse_line("1767261600005 -");
    CHECK(silence && silence->ts_ms == 1767261600005 && !silence->heart_rate);

    // 16-bit values can be larger than the server accepts.
    const auto impossible = parse_line("1767261600005 65535");
    CHECK(impossible && !impossible->heart_rate);

    for (const char* bad : {"", "127", "1767261600005", "1767261600005 ", "1767261600005 -5",
                            "1767261600005 12.5", "1767261600005 127 ", "176726160000 127",
                            "1767261600005 1271767261601005 128"}) {
        CHECK(!parse_line(bad));
    }
    std::cout << "sample_line_test passed\n";
}
