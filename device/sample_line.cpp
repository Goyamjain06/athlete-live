#include "sample_line.h"

#include <regex>

std::optional<Sample> parse_line(const std::string& line) {
    static const std::regex form("([0-9]{13}) ([0-9]{1,5}|-)");
    std::smatch match;
    if (!std::regex_match(line, match, form)) return std::nullopt;
    Sample sample;
    sample.ts_ms = std::stoll(match[1]);
    if (match[2] != "-") sample.heart_rate = usable(std::stoi(match[2]), kMaxHeartRate);
    return sample;
}
