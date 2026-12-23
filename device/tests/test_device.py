"""Runs the real device binary against a scripted server, faster than 1 Hz."""

import json
import os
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
        self.process = subprocess.Popen([DEVICE], env=self.env)

    def terminate(self):
        self.process.send_signal(signal.SIGTERM)
        assert self.process.wait(timeout=7) == 0

    def query(self, sql):
        db = sqlite3.connect(self.queue_path, timeout=5)
        try:
            return db.execute(sql).fetchall()
        finally:
            db.close()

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
