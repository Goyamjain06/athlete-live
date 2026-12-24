"""python loadtest/network_drop.py   (about 8 minutes)

Cuts the real C++ device off the network, kills it with SIGKILL halfway, reconnects
it, and compares every seq it created with Postgres.
"""

import argparse
import sqlite3
import subprocess
import tempfile
import time
from pathlib import Path

from stack import PROJECT, compose, environment, fresh_stack, query, remove_stack, run, save

CONTAINER = f"{PROJECT}-device-1"
NETWORK = f"{PROJECT}_default"


def stored():
    """(rows, highest seq, age of the newest sample in seconds)"""
    row = query(
        "SELECT count(*), coalesce(max(seq), -1), "
        "coalesce(extract(epoch FROM clock_timestamp() - max(recorded_at)), 1e9) FROM samples"
    )[0]
    return int(row[0]), int(row[1]), float(row[2])


def device_file():
    """seqs the device created, still holds, and gave up on, from its own SQLite file."""
    with tempfile.TemporaryDirectory() as directory:
        run("docker", "cp", f"{CONTAINER}:/data/.", directory)
        db = sqlite3.connect(Path(directory) / "queue.db")
        next_seq = db.execute("SELECT next_seq FROM state").fetchone()[0]
        queued = {seq for (seq,) in db.execute("SELECT seq FROM samples")}
        rejected = {seq for (seq,) in db.execute("SELECT seq FROM rejected")}
        db.close()
    return set(range(next_seq)), queued, rejected


def device_log():
    # The device logs to stderr, which run() only shows for failed commands.
    done = subprocess.run(["docker", "logs", CONTAINER], capture_output=True, text=True, check=True)
    return done.stderr.splitlines()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--outage", type=int, default=300)
    parser.add_argument("--online", type=int, default=60)
    args = parser.parse_args()
    result = {"environment": environment(), "outage_s": args.outage}
    try:
        fresh_stack()
        compose("up", "-d", "--build", "device")
        time.sleep(args.online)

        run("docker", "network", "disconnect", NETWORK, CONTAINER)
        cut_at = time.monotonic()
        rows_at_cut, _, _ = stored()
        time.sleep(args.outage / 2)
        run("docker", "kill", "--signal", "KILL", CONTAINER)
        run("docker", "start", CONTAINER)
        time.sleep(max(0, cut_at + args.outage - time.monotonic()))
        rows_before_reconnect, _, _ = stored()

        run("docker", "network", "connect", NETWORK, CONTAINER)
        connected_at = time.monotonic()
        result["measured_outage_s"] = round(connected_at - cut_at, 1)
        first_upload_s = None
        while True:
            rows, _, newest_age = stored()
            elapsed = time.monotonic() - connected_at
            if first_upload_s is None and rows > rows_before_reconnect:
                first_upload_s = round(elapsed, 1)
            if newest_age < 2:
                break
            if elapsed > 120:
                raise RuntimeError("the device did not catch up within 2 minutes")
            time.sleep(0.1)
        result["first_upload_after_reconnect_s"] = first_upload_s
        result["caught_up_after_reconnect_s"] = round(elapsed, 1)
        time.sleep(10)

        compose("stop", "device")
        created, queued, rejected = device_file()
        in_postgres = [int(seq) for (seq,) in query("SELECT seq FROM samples ORDER BY seq")]
        missing = created - set(in_postgres) - queued
        gap = query(
            "SELECT round(max(step)::numeric, 1) FROM (SELECT extract(epoch FROM "
            "recorded_at - lag(recorded_at) OVER (ORDER BY seq)) AS step FROM samples) AS steps"
        )[0][0]
        result |= {
            "created_by_device": len(created),
            "rows_in_postgres": len(in_postgres),
            "still_queued_on_device": len(queued),
            "rejected_by_server": len(rejected),
            "missing": sorted(missing),
            "never_created_by_device": sorted(set(in_postgres) - created),
            "duplicates": len(in_postgres) - len(set(in_postgres)),
            "sessions": int(query("SELECT count(*) FROM sessions")[0][0]),
            "rows_uploaded_during_outage": rows_before_reconnect - rows_at_cut,
            "longest_pause_between_samples_s": float(gap),
            "device_log": device_log(),
        }
    finally:
        remove_stack()
    for key, value in result.items():
        if key not in ("environment", "device_log"):
            print(f"{key}: {value}")
    print("saved", save("network-drop", result))


if __name__ == "__main__":
    main()
