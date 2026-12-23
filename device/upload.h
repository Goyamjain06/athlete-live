#pragma once

#include <chrono>
#include <cstddef>
#include <random>
#include <string>
#include <vector>

#include "queue.h"
#include "stop_signal.h"

constexpr std::size_t kMaxBatch = 500;  // the server rejects larger batches

struct UploadConfig {
    std::string url;
    std::string device_id;
    int athlete_id;
    std::chrono::milliseconds backoff_base;
};

enum class Outcome { Delivered, Retry, Rejected };

// http_status 0 means no response arrived: network error or timeout.
Outcome classify(long http_status);

std::string to_json(const UploadConfig& config, const std::string& session_id,
                    const std::vector<Sample>& batch);

std::chrono::milliseconds backoff(std::chrono::milliseconds base, int failures,
                                  std::mt19937& random);

// Uploads until stop is requested.
void upload_loop(Queue& queue, const UploadConfig& config, StopSignal& stop);
