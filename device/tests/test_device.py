"""Runs the real device binary against a scripted server, faster than 1 Hz."""

import json
import os
import re
import signal
import sqlite3
import subprocess
import threading
import time
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

DEVICE = Path(__file__).parents[1] / "build" / "device"


class FakeServer:
    """Stores batches like the real one. Each entry in `script` answers one request
    differently: a status code, or "drop" to store the batch but never reply."""

    def __init__(self, script=(), delay=0):
        self.script = list(script)
        self.delay = delay
        self.requests = []
        self.stored = {}
        self.reused = []
        self.port = 0
        self.http = None

    def start(self):
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                batch = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                fake.requests.append([s["seq"] for s in batch["samples"]])
                time.sleep(fake.delay)
                answer = fake.script.pop(0) if fake.script else 200
                if answer in (200, "drop"):
                    for sample in batch["samples"]:
                        if fake.stored.setdefault(sample["seq"], sample) != sample:
                            fake.reused.append(sample["seq"])
                if answer != "drop":
                    self.send_response(answer)
                    self.end_headers()

            def log_message(self, *args):
                pass

        class Server(ThreadingHTTPServer):
            def handle_error(self, request, client_address):
                pass  # killing the device mid-request breaks the socket, as intended

        self.http = Server(("127.0.0.1", self.port), Handler)
        self.port = self.http.server_port
        threading.Thread(target=self.http.serve_forever, args=(0.02,), daemon=True).start()

    def stop(self):
        if self.http:
            self.http.shutdown()
            self.http.server_close()
            self.http = None


class Device:
    def __init__(self, directory, server, **env):
        self.queue_path = directory / "queue.db"
        self.log_path = directory / "device.log"
        self.env = {
            **os.environ,
            "SERVER_URL": f"http://127.0.0.1:{server.port}/ingest",
            "QUEUE_PATH": str(self.queue_path),
            "SAMPLE_INTERVAL_MS": "5",
            "BACKOFF_BASE_MS": "20",
            **env,
        }
        self.process = None

    def start(self):
        with self.log_path.open("a") as log:
            self.process = subprocess.Popen([DEVICE], env=self.env, stderr=log)

    def log(self):
        return self.log_path.read_text()

    def terminate(self):
        self.process.send_signal(signal.SIGTERM)
        assert self.process.wait(timeout=7) == 0

    def query(self, sql):
        db = sqlite3.connect(self.queue_path, timeout=5)
        try:
            with db:
                return db.execute(sql).fetchall()
        finally:
            db.close()

    def break_queue(self, operation):
        """Makes this SQL operation on the samples table fail, as a full disk would."""
        self.query(
            f"CREATE TRIGGER broken BEFORE {operation} ON samples "
            "BEGIN SELECT RAISE(ABORT, 'simulated failure'); END"
        )

    def repair_queue(self):
        self.query("DROP TRIGGER broken")

    def next_seq(self):
        return self.query("SELECT next_seq FROM state")[0][0]

    def seqs_in(self, table):
        return [seq for (seq,) in self.query(f"SELECT seq FROM {table} ORDER BY seq")]


@pytest.fixture
def server():
    fake = FakeServer()
    fake.start()
    yield fake
    fake.stop()


@pytest.fixture
def make_device(tmp_path, server):
    devices = []

    def make(**env):
        device = Device(tmp_path, server, **env)
        devices.append(device)
        return device

    yield make
    for device in devices:
        if device.process and device.process.poll() is None:
            device.process.kill()
            device.process.wait()
        if device.log_path.exists():
            print(device.log())  # pytest shows this when a test fails


def wait_until(condition, timeout=15):
    deadline = time.monotonic() + timeout
    while not condition():
        assert time.monotonic() < deadline, "condition not met in time"
        time.sleep(0.01)


def assert_nothing_missing(device, server):
    """Every seq ever assigned is on the server, still queued, or rejected."""
    everywhere = set(server.stored) | set(device.seqs_in("samples")) | set(
        device.seqs_in("rejected")
    )
    assert everywhere == set(range(device.next_seq()))
    assert server.reused == []


def test_server_down_then_back_loses_nothing(server, make_device):
    device = make_device(SAMPLE_INTERVAL_MS="1")
    device.start()
    wait_until(lambda: len(server.stored) > 20)
    server.stop()
    stored_before_outage = len(server.stored)
    # More than one full batch, so recovery has to respect the batch limit.
    wait_until(lambda: len(device.seqs_in("samples")) > 600)
    assert len(server.stored) == stored_before_outage

    server.start()
    wait_until(lambda: len(server.stored) > stored_before_outage + 600)
    device.terminate()

    assert_nothing_missing(device, server)
    assert max(len(seqs) for seqs in server.requests) == 500


def test_kill_9_and_restart_never_loses_or_reuses_a_seq(server, make_device):
    device = make_device()
    for _ in range(5):
        stored = len(server.stored)
        device.start()
        wait_until(lambda: len(server.stored) > stored + 20)
        device.process.kill()
        device.process.wait()
        assert_nothing_missing(device, server)
    assert len(device.query("SELECT session_id FROM state")) == 1


def test_rejected_batch_does_not_block_the_next_one(server, make_device):
    server.script = [422]
    device = make_device()
    device.start()
    wait_until(lambda: len(server.stored) > 20)
    device.terminate()

    assert device.seqs_in("rejected") == server.requests[0]
    assert device.query("SELECT DISTINCT http_status FROM rejected") == [(422,)]
    assert not set(server.requests[0]) & set(server.stored)
    assert_nothing_missing(device, server)


@pytest.mark.parametrize("answer", [408, 429, 503, "drop"])
def test_temporary_failure_is_retried(server, make_device, answer):
    server.script = [answer, answer]
    device = make_device()
    device.start()
    wait_until(lambda: len(server.stored) > 20)
    device.terminate()

    first, second, third = server.requests[:3]
    assert first[0] == second[0] == third[0] == 0
    assert device.seqs_in("rejected") == []
    assert_nothing_missing(device, server)


def test_slow_server_does_not_delay_sampling(server, make_device):
    server.delay = 1
    device = make_device(SAMPLE_INTERVAL_MS="50")
    device.start()
    wait_until(lambda: len(server.stored) > 25)
    device.terminate()

    times = [
        datetime.fromisoformat(server.stored[seq]["recorded_at"]) for seq in sorted(server.stored)
    ]
    longest_gap = max((b - a).total_seconds() for a, b in zip(times, times[1:]))
    assert longest_gap < 0.5


def test_sigterm_interrupts_a_long_backoff(server, make_device):
    device = make_device(BACKOFF_BASE_MS="30000")
    device.start()
    wait_until(lambda: len(server.stored) > 5)
    server.stop()
    wait_until(lambda: len(device.seqs_in("samples")) > 20)
    started = time.monotonic()
    device.terminate()
    assert time.monotonic() - started < 2
    assert_nothing_missing(device, server)


def test_failed_push_loses_and_counts_samples_then_recovers(server, make_device):
    device = make_device(SAMPLE_INTERVAL_MS="20")
    device.start()
    wait_until(lambda: len(server.stored) > 10)
    device.break_queue("INSERT")
    time.sleep(1)
    assert device.process.poll() is None
    device.repair_queue()
    wait_until(lambda: "saving samples again" in device.log())
    stored = len(server.stored)
    wait_until(lambda: len(server.stored) > stored + 10)
    device.terminate()

    assert device.log().count("cannot save samples") == 1
    assert device.log().count("saving samples again") == 1
    lost = int(re.search(r"saving samples again, (\d+) lost", device.log())[1])
    times = [
        datetime.fromisoformat(server.stored[seq]["recorded_at"]) for seq in sorted(server.stored)
    ]
    outage = max((b - a).total_seconds() for a, b in zip(times, times[1:]))
    assert abs(lost - (outage / 0.02 - 1)) <= 3
    assert_nothing_missing(device, server)


def test_lost_samples_are_reported_on_shutdown(server, make_device):
    device = make_device()
    device.start()
    wait_until(lambda: len(server.stored) > 5)
    device.break_queue("INSERT")
    wait_until(lambda: "cannot save samples" in device.log())
    device.terminate()
    assert re.search(r"stopping while samples cannot be saved, \d+ lost", device.log())


@pytest.mark.parametrize("answer", [200, 422])
def test_failed_cleanup_after_upload_backs_off_then_recovers(server, make_device, answer):
    device = make_device(BACKOFF_BASE_MS="200")
    device.start()
    wait_until(lambda: len(server.stored) > 5)
    server.script = [answer] * 1000
    device.break_queue("DELETE")
    wait_until(lambda: "queue error" in device.log())
    requests_before = len(server.requests)
    time.sleep(1.5)
    # Waits of at least 100, 200, 400 and 800 ms leave room for 3 resends.
    assert 1 <= len(server.requests) - requests_before <= 3
    assert device.process.poll() is None

    device.repair_queue()
    wait_until(lambda: "queue works again" in device.log())
    wait_until(lambda: len(device.seqs_in("samples")) < 5)
    device.terminate()

    assert device.log().count("queue error") == 1
    assert bool(device.seqs_in("rejected")) == (answer == 422)
    assert_nothing_missing(device, server)


def test_startup_errors_exit_with_a_message(server, make_device, tmp_path):
    corrupt = tmp_path / "corrupt.db"
    corrupt.write_text("not a database " * 100)
    for path in (tmp_path / "missing" / "queue.db", corrupt):
        device = make_device(QUEUE_PATH=str(path))
        device.start()
        assert device.process.wait(timeout=5) == 1
    assert "unable to open database file" in device.log()
    assert "file is not a database" in device.log()
    assert device.log().count("fatal: ") == 2
