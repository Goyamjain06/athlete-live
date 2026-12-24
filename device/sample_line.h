#pragma once

#include <optional>
#include <string>

#include "sample.h"

// One line from watch/heart_rate.py: "<unix ms> <bpm>", or "-" for no reading.
// Returns nothing if the line has any other form.
std::optional<Sample> parse_line(const std::string& line);
