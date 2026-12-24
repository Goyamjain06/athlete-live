"""python loadtest/compare.py old=cb40d50:on new=.:on new-uncompressed=.:off

Runs variants of the server in turn, so that a slow change in the machine hits all
of them alike. A variant is name=source:compression, where source is a git commit
or "." for the working tree.
"""

import argparse
import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

import load_test
from stack import ROOT, environment, remove_stack, save


def copy_source(source, directory):
    """A copy, so that editing the project during a run changes nothing."""
    if source == ".":
        for part in ("server", "web"):
            shutil.copytree(
                ROOT / part, directory / part, ignore=shutil.ignore_patterns(".venv", "__pycache__")
            )
        return
    archive = subprocess.run(
        ["git", "archive", source, "server", "web"], cwd=ROOT, capture_output=True, check=True
    )
    directory.mkdir()
    subprocess.run(["tar", "-x", "-C", directory], input=archive.stdout, check=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("variants", nargs="+")
    parser.add_argument("--rounds", type=int, default=3)
    parser.add_argument("--athletes", type=int, default=1000)
    parser.add_argument("--viewers", type=int, default=20)
    parser.add_argument("--warmup", type=int, default=60)
    parser.add_argument("--measure", type=int, default=180)
    parser.add_argument("--name", default="compare")
    args = parser.parse_args()

    result = {
        "environment": environment(), "pass_limits": load_test.PASS_LIMITS,
        "variants": args.variants, "runs": [],
    }
    partial = ROOT / "loadtest" / "results" / f"{args.name}-partial.json"
    with tempfile.TemporaryDirectory() as temporary:
        for variant in args.variants:
            name, rest = variant.split("=")
            copy_source(rest.split(":")[0], Path(temporary) / name)
        try:
            for number in range(1, args.rounds + 1):
                for variant in args.variants:
                    name, rest = variant.split("=")
                    os.environ["LOAD_SOURCE"] = str(Path(temporary) / name)
                    os.environ["LOAD_COMPRESSION"] = {"on": "true", "off": "false"}[
                        rest.split(":")[1]
                    ]
                    report = load_test.run_level(args.athletes, args)
                    result["runs"].append({"variant": name, "round": number, "report": report})
                    # Saved after every run, so a crash keeps what was measured.
                    partial.write_text(json.dumps(result))
                    latency = report["upload_latency"]
                    print(
                        f"round {number} {name}: {'PASS' if report['passed'] else report['failed_checks']}"
                        f" p50 {latency['p50_ms']} p95 {latency['p95_ms']} p99 {latency['p99_ms']}"
                        f" max {latency['max_ms']}, viewer p95 {report['upload_to_viewer']['p95_ms']},"
                        f" server CPU {report['containers']['server']['cpu_percent_mean']},"
                        f" bytes/s per viewer {report['per_viewer_per_second']['bytes_on_the_wire']}",
                        flush=True,
                    )
        finally:
            remove_stack()
    partial.unlink()
    print("saved", save(args.name, result))


if __name__ == "__main__":
    main()
