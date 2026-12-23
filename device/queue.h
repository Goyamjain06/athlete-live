#pragma once

#include <cstddef>
#include <cstdint>
#include <memory>
#include <mutex>
#include <string>
#include <vector>

#include "sample.h"

struct sqlite3;

// Samples waiting for upload, in a SQLite file that survives kill -9.
// The sampling and upload threads share one Queue, so every public method
// locks mutex_. Any SQLite failure throws std::runtime_error.
//
// Tables (the tests read these names):
//   state     id = 1, session_id, next_seq
//   samples   seq, ts_ms, heart_rate, motion
//   rejected  seq, ts_ms, heart_rate, motion, http_status
class Queue {
public:
    // Opens or creates the file. The first run stores a new random session_id
    // and next_seq = 0; later runs keep both.
    explicit Queue(const std::string& path);

    // Stores the sample and advances next_seq in one transaction. Returns the
    // seq it assigned; sample.seq is ignored.
    std::int64_t push(const Sample& sample);

    // Oldest samples first, at most `limit`. Does not remove them.
    std::vector<Sample> peek(std::size_t limit);

    // Deletes exactly these samples, matched by seq.
    void remove(const std::vector<Sample>& batch);

    // Moves exactly these samples to the rejected table in one transaction.
    void reject(const std::vector<Sample>& batch, int http_status);

    std::size_t size();

    // Never changes after construction, so it needs no lock.
    const std::string& session_id() const { return session_id_; }

private:
    struct DbCloser {
        void operator()(sqlite3* db) const;
    };

    std::mutex mutex_;
    std::unique_ptr<sqlite3, DbCloser> db_;
    std::string session_id_;
};
