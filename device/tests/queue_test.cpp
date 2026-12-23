#include "queue.h"

#include <sqlite3.h>
#include <unistd.h>

#include <filesystem>
#include <stdexcept>
#include <thread>

#include "check.h"

namespace fs = std::filesystem;

namespace {

fs::path directory;

std::string new_file() {
    static int count = 0;
    return directory / ("queue" + std::to_string(count++) + ".db");
}

Sample reading(double heart_rate) {
    Sample s;
    s.ts_ms = 1000;
    s.heart_rate = heart_rate;
    s.motion = 1.5;
    return s;
}

std::vector<std::int64_t> seqs(const std::vector<Sample>& samples) {
    std::vector<std::int64_t> out;
    for (const Sample& s : samples) out.push_back(s.seq);
    return out;
}

using Seqs = std::vector<std::int64_t>;

// A second connection, to look at the file without trusting Queue itself.
void run_sql(const std::string& path, const std::string& sql) {
    sqlite3* db = nullptr;
    CHECK(sqlite3_open(path.c_str(), &db) == SQLITE_OK);
    CHECK(sqlite3_exec(db, sql.c_str(), nullptr, nullptr, nullptr) == SQLITE_OK);
    sqlite3_close(db);
}

std::int64_t read_int(const std::string& path, const std::string& sql) {
    sqlite3* db = nullptr;
    sqlite3_stmt* query = nullptr;
    CHECK(sqlite3_open(path.c_str(), &db) == SQLITE_OK);
    CHECK(sqlite3_prepare_v2(db, sql.c_str(), -1, &query, nullptr) == SQLITE_OK);
    CHECK(sqlite3_step(query) == SQLITE_ROW);
    const std::int64_t value = sqlite3_column_int64(query, 0);
    sqlite3_finalize(query);
    sqlite3_close(db);
    return value;
}

void peek_returns_oldest_first_and_keeps_them() {
    Queue queue(new_file());
    CHECK(queue.peek(10).empty());
    for (int i = 0; i < 5; ++i) CHECK(queue.push(reading(100 + i)) == i);

    CHECK(seqs(queue.peek(3)) == (Seqs{0, 1, 2}));
    CHECK(queue.size() == 5);
    const Sample last = queue.peek(5).back();
    CHECK(last.ts_ms == 1000 && last.heart_rate == 104.0 && last.motion == 1.5);
}

void missing_readings_stay_missing() {
    Queue queue(new_file());
    queue.push(Sample{});
    const Sample stored = queue.peek(1).at(0);
    CHECK(!stored.heart_rate && !stored.motion);
}

void remove_deletes_only_what_was_sent() {
    Queue queue(new_file());
    queue.push(reading(100));
    queue.push(reading(101));
    const auto sent = queue.peek(10);
    queue.push(reading(102));  // sampled while the upload was running
    queue.remove(sent);
    CHECK(seqs(queue.peek(10)) == (Seqs{2}));
}

void seq_continues_after_the_queue_empties_and_the_process_restarts() {
    const std::string path = new_file();
    std::string session;
    {
        Queue queue(path);
        session = queue.session_id();
        CHECK(session.size() == 36);
        queue.push(reading(100));
        queue.push(reading(101));
        queue.remove(queue.peek(10));
        CHECK(queue.size() == 0);
        CHECK(queue.push(reading(102)) == 2);
        queue.remove(queue.peek(10));
    }
    Queue reopened(path);
    CHECK(reopened.session_id() == session);
    CHECK(reopened.push(reading(103)) == 3);
    CHECK(Queue(new_file()).session_id() != session);
}

void reject_moves_only_that_batch() {
    const std::string path = new_file();
    Queue queue(path);
    for (int i = 0; i < 3; ++i) queue.push(reading(100 + i));
    queue.reject(queue.peek(2), 422);

    CHECK(seqs(queue.peek(10)) == (Seqs{2}));
    CHECK(read_int(path, "SELECT count(*) FROM rejected WHERE seq IN (0, 1) "
                         "AND http_status = 422 AND heart_rate = 100 + seq") == 2);
    CHECK(read_int(path, "SELECT count(*) FROM rejected") == 2);
}

// The triggers make the second write of each transaction fail, as a full disk could.
void a_failed_write_leaves_nothing_half_done() {
    const std::string path = new_file();
    Queue queue(path);
    queue.push(reading(100));

    const auto throws = [](auto action) {
        try {
            action();
        } catch (const std::runtime_error&) {
            return true;
        }
        return false;
    };

    run_sql(path, "CREATE TRIGGER t BEFORE UPDATE ON state BEGIN SELECT RAISE(ABORT, 'test'); END");
    CHECK(throws([&] { queue.push(reading(101)); }));
    run_sql(path, "DROP TRIGGER t");
    CHECK(queue.size() == 1);

    run_sql(path, "CREATE TRIGGER t BEFORE DELETE ON samples BEGIN SELECT RAISE(ABORT, 'test'); END");
    CHECK(throws([&] { queue.reject(queue.peek(1), 422); }));
    run_sql(path, "DROP TRIGGER t");
    CHECK(queue.size() == 1);
    CHECK(read_int(path, "SELECT count(*) FROM rejected") == 0);

    CHECK(queue.push(reading(101)) == 1);
}

void two_threads_can_push_and_remove() {
    Queue queue(new_file());
    constexpr std::int64_t total = 500;
    std::thread producer([&] {
        for (int i = 0; i < total; ++i) queue.push(reading(100));
    });
    Seqs received;
    while (static_cast<std::int64_t>(received.size()) < total) {
        const auto batch = queue.peek(20);
        for (const Sample& s : batch) received.push_back(s.seq);
        queue.remove(batch);
    }
    producer.join();
    for (std::int64_t i = 0; i < total; ++i) CHECK(received[i] == i);
    CHECK(queue.size() == 0);
}

}  // namespace

int main() {
    std::string pattern = fs::temp_directory_path() / "queue_test_XXXXXX";
    CHECK(mkdtemp(pattern.data()) != nullptr);
    directory = pattern;

    peek_returns_oldest_first_and_keeps_them();
    missing_readings_stay_missing();
    remove_deletes_only_what_was_sent();
    seq_continues_after_the_queue_empties_and_the_process_restarts();
    reject_moves_only_that_batch();
    a_failed_write_leaves_nothing_half_done();
    two_threads_can_push_and_remove();

    fs::remove_all(directory);
    std::cout << "queue_test passed\n";
}
