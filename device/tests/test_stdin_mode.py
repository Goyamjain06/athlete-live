"""The device reading samples from stdin, as it does behind watch/heart_rate.py."""

import signal
import subprocess
import time

import pytest
from test_device import DEVICE, assert_nothing_missing, make_device, server, wait_until

FIRST_MS = 1767261600005


@pytest.fixture
def make_reader(make_device):
    def make(**env):
        device = make_device(SOURCE="stdin", **env)

        def start():
            with device.log_path.open("a") as log:
                device.process = subprocess.Popen(
                    [DEVICE], env=device.env, stdin=subprocess.PIPE, stderr=log, bufsize=0
                )

        device.start = start
        return device

    return make


def send(device, bpms, first=0):
    for n, bpm in enumerate(bpms, first):
        device.process.stdin.write(f"{FIRST_MS + n * 1000} {bpm}\n".encode())


def close_input(device):
    """Returns how long the device took to exit."""
    started = time.monotonic()
    device.process.stdin.close()
    assert device.process.wait(timeout=12) == 0
    return time.monotonic() - started


def test_lines_become_samples_with_their_own_time(server, make_reader):
    device = make_reader()
    device.start()
    send(device, [127])
    device.process.stdin.write(b"not a sample\n")
    send(device, ["-", 118], first=1)
    device.process.stdin.write(b"1767261609005 12")  # cut off, so not a sample
    close_input(device)

    assert [server.stored[seq] for seq in sorted(server.stored)] == [
        {"seq": 0, "recorded_at": "2026-01-01T10:00:00.005Z", "heart_rate": 127, "motion_g": None},
        {"seq": 1, "recorded_at": "2026-01-01T10:00:01.005Z", "heart_rate": None, "motion_g": None},
        {"seq": 2, "recorded_at": "2026-01-01T10:00:02.005Z", "heart_rate": 118, "motion_g": None},
    ]
    assert device.log().count("not a sample") == 1
    assert "0 queued" in device.log().splitlines()[-1]


def test_the_rest_stays_queued_and_the_next_start_uploads_it(server, make_reader):
    device = make_reader()
    device.start()
    send(device, [100])
    wait_until(lambda: len(server.stored) == 1)
    server.stop()
    send(device, [101, 102], first=1)
    assert 4 < close_input(device) <= 10
    assert device.seqs_in("samples") == [1, 2]
    session = device.query("SELECT session_id FROM state")

    server.start()
    device.start()
    send(device, [103], first=3)
    close_input(device)
    assert device.query("SELECT session_id FROM state") == session
    assert [server.stored[seq]["heart_rate"] for seq in range(4)] == [100, 101, 102, 103]
    assert_nothing_missing(device, server)


def test_a_long_backoff_does_not_stop_the_last_upload(server, make_reader):
    device = make_reader(BACKOFF_BASE_MS="30000")
    server.script = [503]
    device.start()
    send(device, [100, 101])
    wait_until(lambda: "retry in" in device.log())
    assert close_input(device) < 3
    assert len(server.stored) == 2


def test_a_server_that_never_answers_cannot_hold_the_exit(server, make_reader):
    server.delay = 30
    device = make_reader()
    device.start()
    send(device, [100])
    wait_until(lambda: server.requests)
    assert close_input(device) <= 10.5
    assert device.seqs_in("samples") == [0]


def test_only_sigterm_stops_it_while_the_input_is_open(server, make_reader):
    device = make_reader()
    device.start()
    send(device, [100])
    wait_until(lambda: len(server.stored) == 1)
    device.process.send_signal(signal.SIGINT)
    send(device, [101], first=1)
    wait_until(lambda: len(server.stored) == 2)
    started = time.monotonic()
    device.terminate()
    assert time.monotonic() - started < 2


def test_an_unknown_source_is_refused(server, make_device):
    device = make_device(SOURCE="watch")
    device.start()
    assert device.process.wait(timeout=5) == 1
    assert "SOURCE must be simulator or stdin" in device.log()
