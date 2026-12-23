#include "queue.h"

#include <sqlite3.h>

#include <cstdio>
#include <random>
#include <stdexcept>

namespace {

[[noreturn]] void fail(sqlite3* db, const std::string& what) {
    throw std::runtime_error(what + ": " + sqlite3_errmsg(db));
}

void exec(sqlite3* db, const char* sql) {
    if (sqlite3_exec(db, sql, nullptr, nullptr, nullptr) != SQLITE_OK) {
        fail(db, sql);
    }
}

// Prepared statement; finalized automatically.
class Stmt {
public:
    Stmt(sqlite3* db, const char* sql) : db_(db) {
        if (sqlite3_prepare_v2(db_, sql, -1, &stmt_, nullptr) != SQLITE_OK) {
            fail(db_, "prepare");
        }
    }
    ~Stmt() { sqlite3_finalize(stmt_); }
    Stmt(const Stmt&) = delete;
    Stmt& operator=(const Stmt&) = delete;

    void bind(int i, std::int64_t value) {
        check(sqlite3_bind_int64(stmt_, i, value));
    }
    void bind(int i, const std::string& value) {
        check(sqlite3_bind_text(stmt_, i, value.c_str(), -1, SQLITE_TRANSIENT));
    }
    void bind(int i, const std::optional<double>& value) {
        check(value ? sqlite3_bind_double(stmt_, i, *value)
                    : sqlite3_bind_null(stmt_, i));
    }

    // true = got a row, false = finished
    bool step() {
        const int rc = sqlite3_step(stmt_);
        if (rc == SQLITE_ROW) return true;
        if (rc == SQLITE_DONE) return false;
        fail(db_, "step");
    }

    void reset() { check(sqlite3_reset(stmt_)); }

    std::int64_t int_at(int col) { return sqlite3_column_int64(stmt_, col); }

    std::string text_at(int col) {
        const auto* p = sqlite3_column_text(stmt_, col);
        return p ? reinterpret_cast<const char*>(p) : "";
    }

    std::optional<double> double_at(int col) {
        if (sqlite3_column_type(stmt_, col) == SQLITE_NULL) return std::nullopt;
        return sqlite3_column_double(stmt_, col);
    }

private:
    void check(int rc) {
        if (rc != SQLITE_OK) fail(db_, "sqlite");
    }

    sqlite3* db_;
    sqlite3_stmt* stmt_ = nullptr;
};

// Rolls back unless commit() succeeded.
class Transaction {
public:
    explicit Transaction(sqlite3* db) : db_(db) { exec(db_, "BEGIN IMMEDIATE"); }
    ~Transaction() {
        if (!committed_) {
            sqlite3_exec(db_, "ROLLBACK", nullptr, nullptr, nullptr);
        }
    }
    Transaction(const Transaction&) = delete;
    Transaction& operator=(const Transaction&) = delete;

    void commit() {
        exec(db_, "COMMIT");
        committed_ = true;
    }

private:
    sqlite3* db_;
    bool committed_ = false;
};

// Random UUID v4
std::string make_session_id() {
    std::random_device rd;
    std::uniform_int_distribution<int> byte(0, 255);
    unsigned char b[16];
    for (auto& x : b) x = static_cast<unsigned char>(byte(rd));
    b[6] = (b[6] & 0x0F) | 0x40;
    b[8] = (b[8] & 0x3F) | 0x80;

    std::string out;
    char hex[3];
    for (int i = 0; i < 16; ++i) {
        if (i == 4 || i == 6 || i == 8 || i == 10) out += '-';
        std::snprintf(hex, sizeof hex, "%02x", static_cast<unsigned>(b[i]));
        out += hex;
    }
    return out;
}

}  // namespace

void Queue::DbCloser::operator()(sqlite3* db) const { sqlite3_close(db); }

Queue::Queue(const std::string& path) {
    sqlite3* raw = nullptr;
    const int rc = sqlite3_open(path.c_str(), &raw);
    db_.reset(raw);  // must be closed even if open failed
    if (rc != SQLITE_OK) fail(db_.get(), "open " + path);

    sqlite3_busy_timeout(db_.get(), 5000);
    exec(db_.get(), "PRAGMA journal_mode=WAL");
    exec(db_.get(), "PRAGMA synchronous=FULL");

    Transaction tx(db_.get());
    exec(db_.get(), R"sql(
        CREATE TABLE IF NOT EXISTS state (
            id         INTEGER PRIMARY KEY CHECK (id = 1),
            session_id TEXT    NOT NULL,
            next_seq   INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS samples (
            seq        INTEGER PRIMARY KEY,
            ts_ms      INTEGER NOT NULL,
            heart_rate REAL,
            motion     REAL
        );
        CREATE TABLE IF NOT EXISTS rejected (
            seq         INTEGER PRIMARY KEY,
            ts_ms       INTEGER NOT NULL,
            heart_rate  REAL,
            motion      REAL,
            http_status INTEGER NOT NULL
        );
    )sql");

    {
        // First run only. On restart the existing row is kept.
        Stmt init(db_.get(),
                  "INSERT OR IGNORE INTO state (id, session_id, next_seq) "
                  "VALUES (1, ?, 0)");
        init.bind(1, make_session_id());
        init.step();
    }
    {
        Stmt read(db_.get(), "SELECT session_id FROM state WHERE id = 1");
        if (!read.step()) throw std::runtime_error("state row missing");
        session_id_ = read.text_at(0);
    }
    tx.commit();
}

std::int64_t Queue::push(const Sample& sample) {
    std::lock_guard<std::mutex> lock(mutex_);
    Transaction tx(db_.get());

    std::int64_t seq = 0;
    {
        Stmt read(db_.get(), "SELECT next_seq FROM state WHERE id = 1");
        if (!read.step()) throw std::runtime_error("state row missing");
        seq = read.int_at(0);
    }
    {
        Stmt insert(db_.get(),
                    "INSERT INTO samples (seq, ts_ms, heart_rate, motion) "
                    "VALUES (?, ?, ?, ?)");
        insert.bind(1, seq);
        insert.bind(2, sample.ts_ms);
        insert.bind(3, sample.heart_rate);
        insert.bind(4, sample.motion);
        insert.step();
    }
    {
        Stmt advance(db_.get(), "UPDATE state SET next_seq = ? WHERE id = 1");
        advance.bind(1, seq + 1);
        advance.step();
    }

    tx.commit();
    return seq;
}

std::vector<Sample> Queue::peek(std::size_t limit) {
    std::lock_guard<std::mutex> lock(mutex_);
    Stmt select(db_.get(),
                "SELECT seq, ts_ms, heart_rate, motion FROM samples "
                "ORDER BY seq LIMIT ?");
    select.bind(1, static_cast<std::int64_t>(limit));

    std::vector<Sample> batch;
    while (select.step()) {
        Sample s;
        s.seq = select.int_at(0);
        s.ts_ms = select.int_at(1);
        s.heart_rate = select.double_at(2);
        s.motion = select.double_at(3);
        batch.push_back(s);
    }
    return batch;
}

void Queue::remove(const std::vector<Sample>& batch) {
    std::lock_guard<std::mutex> lock(mutex_);
    Transaction tx(db_.get());
    {
        Stmt del(db_.get(), "DELETE FROM samples WHERE seq = ?");
        for (const Sample& s : batch) {
            del.bind(1, s.seq);
            del.step();
            del.reset();
        }
    }
    tx.commit();
}

void Queue::reject(const std::vector<Sample>& batch, int http_status) {
    std::lock_guard<std::mutex> lock(mutex_);
    Transaction tx(db_.get());
    {
        Stmt copy(db_.get(),
                  "INSERT INTO rejected "
                  "(seq, ts_ms, heart_rate, motion, http_status) "
                  "SELECT seq, ts_ms, heart_rate, motion, ? "
                  "FROM samples WHERE seq = ?");
        Stmt del(db_.get(), "DELETE FROM samples WHERE seq = ?");
        for (const Sample& s : batch) {
            copy.bind(1, static_cast<std::int64_t>(http_status));
            copy.bind(2, s.seq);
            copy.step();
            copy.reset();

            del.bind(1, s.seq);
            del.step();
            del.reset();
        }
    }
    tx.commit();
}

std::size_t Queue::size() {
    std::lock_guard<std::mutex> lock(mutex_);
    Stmt count(db_.get(), "SELECT COUNT(*) FROM samples");
    count.step();
    return static_cast<std::size_t>(count.int_at(0));
}