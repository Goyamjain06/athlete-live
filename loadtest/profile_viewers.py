"""python loadtest/profile_viewers.py   (about 3 minutes)

Splits the server CPU spent on one viewer update into its steps.
"""

import argparse
import json
import os

import load_test
from stack import COMPOSE, compose, environment, remove_stack, save

WARMUP_S = 10
MEASURE_S = 30


def profile(athletes, viewers, compression):
    os.environ["LOAD_COMPRESSION"] = compression
    level = argparse.Namespace(viewers=viewers, warmup=WARMUP_S, measure=MEASURE_S)
    report = load_test.run_level(athletes, level)
    lines = [
        # The access log can end up on the same line, after the JSON.
        json.JSONDecoder().raw_decode(line.split("PROFILE ", 1)[1])[0]
        for line in compose("logs", "--no-log-prefix", "server").splitlines()
        if "PROFILE {" in line
    ]
    # The run ends a few seconds before the logs are read.
    busy = [b for a, b in zip(lines, lines[1:]) if b["process"] - a["process"] > 0.1]
    first, last = busy[-MEASURE_S + 2], busy[-3]
    seconds = last["at"] - first["at"]
    spent = {name: last["cpu_s"][name] - first["cpu_s"][name] for name in last["cpu_s"]}
    spent["frame"] = spent.pop("frame_and_compress") - spent["compress"]
    messages = last["calls"]["frame_and_compress"] - first["calls"]["frame_and_compress"]
    return {
        "compression": compression,
        "viewers": viewers,
        "server_cpu_ms_per_second": round(1000 * (last["process"] - first["process"]) / seconds, 1),
        "messages": messages,
        "cpu_ms_per_message": {
            name: round(1000 * total / messages, 3) for name, total in spent.items()
        } if messages else None,
        "report": report,
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--athletes", type=int, default=1000)
    parser.add_argument("--name", default="profile")
    args = parser.parse_args()
    COMPOSE.extend(["-f", "loadtest/profile.yml"])
    result = {"environment": environment(), "runs": []}
    try:
        for viewers, compression in [(20, "true"), (20, "false"), (0, "true")]:
            run = profile(args.athletes, viewers, compression)
            result["runs"].append(run)
            print({k: v for k, v in run.items() if k != "report"}, flush=True)
            print("  p95", run["report"]["upload_latency"]["p95_ms"], run["report"]["per_viewer_per_second"])
    finally:
        remove_stack()
    print("saved", save(args.name, result))


if __name__ == "__main__":
    main()
