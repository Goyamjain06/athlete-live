#pragma once

#include <cstdlib>
#include <iostream>

// Unlike assert, this still runs when NDEBUG is defined.
#define CHECK(condition)                                                          \
    do {                                                                          \
        if (!(condition)) {                                                       \
            std::cerr << __FILE__ << ":" << __LINE__ << ": " #condition << "\n"; \
            std::exit(1);                                                         \
        }                                                                         \
    } while (false)
