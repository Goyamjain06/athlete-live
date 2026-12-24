"""Runs without a watch: tests/fake/bleak replays bytes in the form a watch sends."""

import json
import os
import signal
import subprocess
import sys
import threading
import time
from datetime import datetime
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

WATCH = Path(__file__).parents[1]
sys.path.insert(0, str(WATCH))
from heart_rate import backoff, parse_measurement  # noqa: E402


@pytest.mark.parametrize(
    "value, bpm",
    [
        ("067f", 127),
        ("0676", 118),
        ("0476", None),  # contact is supported but not detected
        ("0076", 118),  # contact is not supported, so its bit means nothing
        ("0276", 118),
        ("0600", None),
        ("077600", 118),  # 16 bit
        ("072c01", 300),
        ("052c01", None),
        ("070000", None),
        ("1e76210003ff", 118),  # energy and beat intervals after the heart rate
        ("", None),
        ("06", None),
        ("0776", None),
    ],
)
def test_parse_measurement(value, bpm):
    assert parse_measurement(bytes.fromhex(value)) == bpm


def test_backoff_grows_to_a_limit():
    assert [backoff(n) for n in (0, 1, 2, 3, 4, 5, 500)] == [1, 2, 4, 8, 16, 30, 30]


def environment(steps, **extra):
    fake = str(WATCH / "tests" / "fake")
    return {**os.environ, "PYTHONPATH": fake, "FAKE_WATCH": json.dumps(steps), **extra}


def run_script(steps, seconds):
    """Returns [(time in seconds, bpm text)] and the log."""
    script = subprocess.Popen(
        [sys.executable, WATCH / "heart_rate.py"],
        env=environment(steps), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )
    time.sleep(seconds)
    script.send_signal(signal.SIGINT)
    output, log = script.communicate(timeout=5)
    assert script.returncode == 0, log
    lines = [line.split() for line in output.splitlines()]
    return [(int(ms) / 1000, bpm) for ms, bpm in lines], log


def test_silence_becomes_no_reading_and_never_an_old_value():
    samples, _ = run_script(["067f", 0.5, "0676", "0676", 4.2, "0677", 60], 6.5)
    assert [bpm for _, bpm in samples][:6] == ["127", "118", "118", "-", "-", "119"]
    times = [at for at, _ in samples]
    assert times[3] - times[2] == pytest.approx(2.5, abs=0.3)
    assert times[4] - times[3] == pytest.approx(1, abs=0.3)


def test_reconnects_after_a_failure_and_after_losing_the_watch():
    samples, log = run_script(["refuse", "0664", "drop", "0665", 60], 4)
    assert [bpm for _, bpm in samples][:2] == ["100", "101"]
    assert log.count("connected\n") == 2
    assert "refused, next try in 1 s" in log
    assert "disconnected, next try in 1 s" in log


@pytest.fixture
def batches():
    received = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            received.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            self.send_response(200)
            self.end_headers()

        def log_message(self, *args):
            pass

    http = HTTPServer(("127.0.0.1", 0), Handler)
    received_url = f"http://127.0.0.1:{http.server_port}/ingest"
    threading.Thread(target=http.serve_forever, args=(0.02,), daemon=True).start()
    yield received, received_url
    http.shutdown()
    http.server_close()


@pytest.fixture
def pipeline(batches, tmp_path):
    """run.sh with the real device client, in its own process group like in a terminal."""
    process = subprocess.Popen(
        [WATCH / "run.sh"],
        env=environment(["067f", 0.3, "0676", 0.3] * 100, SERVER_URL=batches[1],
                        QUEUE_PATH=str(tmp_path / "queue.db")),
        stderr=(tmp_path / "log").open("w"), start_new_session=True,
    )
    yield process
    if members(process):
        os.killpg(process.pid, signal.SIGKILL)
    process.wait()
    print((tmp_path / "log").read_text())


def members(process):
    """Process ids and commands of everything run.sh started, itself included."""
    listing = subprocess.run(["ps", "-axo", "pid=,pgid=,stat=,command="],
                             capture_output=True, text=True).stdout
    rows = [line.split(None, 3) for line in listing.splitlines()]
    return {int(pid): command for pid, group, state, command in rows
            if int(group) == process.pid and not state.startswith("Z")}


def wait_until(condition, timeout=10):
    deadline = time.monotonic() + timeout
    while not condition():
        assert time.monotonic() < deadline, "condition not met in time"
        time.sleep(0.02)


def test_ctrl_c_stops_both_and_everything_is_uploaded(batches, pipeline, tmp_path):
    received, _ = batches
    wait_until(lambda: sum(len(batch["samples"]) for batch in received) >= 4)
    os.killpg(pipeline.pid, signal.SIGINT)
    wait_until(lambda: not members(pipeline) or pipeline.poll() is not None, timeout=5)
    assert members(pipeline) == {}

    assert "stopped with 0 queued" in (tmp_path / "log").read_text()
    first = received[0]
    assert (first["device_id"], first["athlete_id"]) == ("noise-watch", 100)
    assert first["simulated"] is False
    samples = [sample for batch in received for sample in batch["samples"]]
    assert [sample["seq"] for sample in samples] == list(range(len(samples)))
    assert {sample["heart_rate"] for sample in samples} == {127, 118}
    assert {sample["motion_g"] for sample in samples} == {None}
    age = time.time() - datetime.fromisoformat(samples[-1]["recorded_at"]).timestamp()
    assert 0 <= age < 5


def test_script_exits_when_the_client_is_killed(batches, pipeline):
    wait_until(lambda: batches[0])
    client = next(pid for pid, command in members(pipeline).items() if "build/device" in command)
    os.kill(client, signal.SIGKILL)
    pipeline.wait(timeout=5)
    assert members(pipeline) == {}
