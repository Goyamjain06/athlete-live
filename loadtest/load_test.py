"""python loadtest/load_test.py   (about 25 minutes)"""

import argparse
import json
import subprocess
import threading
from statistics import mean

from stack import COMPOSE, PROJECT, ROOT, compose, environment, fresh_stack, query, remove_stack, save

# Decided before the first run.
PASS_LIMITS = {"upload_p95_ms": 1000, "viewer_p95_ms": 2000, "errors": 0, "missing_rows": 0}
UNITS = {"KiB": 1 / 1024, "MiB": 1, "GiB": 1024}


class ContainerStats:
    """Reads `docker stats` continuously, keeps only the measured minutes."""

    def __init__(self):
        self.measuring = False
        self.samples = {}
        self.process = subprocess.Popen(
            ["docker", "stats", "--format", "{{json .}}"], stdout=subprocess.PIPE, text=True
        )
        threading.Thread(target=self.read, daemon=True).start()

    def read(self):
        for line in self.process.stdout:
            start = line.find("{")  # docker puts cursor codes in front
            if not self.measuring or start < 0:
                continue
            row = json.loads(line[start : line.rindex("}") + 1])
            if row["CPUPerc"] == "--":
                continue
            used = row["MemUsage"].split(" / ")[0]
            unit = next(u for u in UNITS if used.endswith(u))
            self.samples.setdefault(row["Name"], []).append(
                (float(row["CPUPerc"].rstrip("%")), float(used.removesuffix(unit)) * UNITS[unit])
            )

    def stop(self):
        self.process.terminate()

    def summary(self):
        named, demo_cpu = {}, 0
        for name, rows in self.samples.items():
            cpu, memory = zip(*rows)
            if not name.startswith(PROJECT):
                demo_cpu += mean(cpu)
                continue
            role = next((r for r in ("server", "db", "loadgen") if r in name), name)
            named[role] = {
                "cpu_percent_mean": round(mean(cpu), 1), "cpu_percent_max": max(cpu),
                "memory_mb_mean": round(mean(memory), 1), "memory_mb_max": round(max(memory), 1),
                "readings": len(rows),
            }
        named["other_containers_cpu_percent_mean"] = round(demo_cpu, 1)
        return named


def generate(stats, *args):
    process = subprocess.Popen(
        [*COMPOSE, "run", "--rm", "-T", "--no-deps", "loadgen", "python", "generate.py", *args],
        cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )
    log = []
    for line in process.stderr:
        if "MEASURE_START" in line:
            stats.measuring = True
        elif "MEASURE_END" in line:
            stats.measuring = False
        else:
            log.append(line)
    output = process.stdout.read()
    if process.wait() != 0:
        raise RuntimeError("generator failed:\n" + "".join(log[-20:]))
    return json.loads(output)


def failures(report):
    found = []
    latency = report["upload_latency"]
    viewer = report["upload_to_viewer"]
    if latency is None or latency["p95_ms"] > PASS_LIMITS["upload_p95_ms"]:
        found.append("upload p95")
    if viewer is None or viewer["p95_ms"] > PASS_LIMITS["viewer_p95_ms"]:
        found.append("viewer p95")
    if sum(report["errors"].values()) > PASS_LIMITS["errors"]:
        found.append("errors")
    if report["rows_missing"] > PASS_LIMITS["missing_rows"]:
        found.append("missing rows")
    return found


def run_level(athletes, args):
    fresh_stack()
    query(
        "INSERT INTO athletes SELECT n, 'Load Athlete ' || n "
        f"FROM generate_series(13, {max(13, athletes)}) AS n"
    )
    stats = ContainerStats()
    report = generate(
        stats, "--athletes", str(athletes), "--viewers", str(args.viewers),
        "--warmup", str(args.warmup), "--measure", str(args.measure),
    )
    stats.stop()
    report["containers"] = stats.summary()
    report["rows_expected"] = report["samples_created"]
    report["rows_stored"] = int(query("SELECT count(*) FROM samples")[0][0])
    report["rows_missing"] = report["rows_expected"] - report["rows_stored"]
    report["alerts_stored"] = int(query("SELECT count(*) FROM alerts")[0][0])
    report["server_tracebacks"] = compose("logs", "server").count("Traceback")
    report["failed_checks"] = failures(report)
    report["passed"] = not report["failed_checks"]
    return report


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--levels", type=int, nargs="+", default=[100, 500, 1000])
    parser.add_argument("--viewers", type=int, default=20)
    parser.add_argument("--warmup", type=int, default=60)
    parser.add_argument("--measure", type=int, default=300)
    parser.add_argument("--name", default="load")
    args = parser.parse_args()

    result = {"environment": environment(), "pass_limits": PASS_LIMITS, "levels": []}
    try:
        fresh_stack()
        stats = ContainerStats()
        result["generator_alone"] = generate(
            stats, "--stub", "--athletes", str(max(args.levels)), "--warmup", "10",
            "--measure", "30",
        )
        stats.stop()
        for athletes in args.levels:
            report = run_level(athletes, args)
            result["levels"].append(report)
            verdict = "PASS" if report["passed"] else f"FAIL {report['failed_checks']}"
            print(f"{athletes} athletes: {verdict} {json.dumps(report['upload_latency'])}", flush=True)
            # Saved after every level, so a crash keeps what was measured.
            (ROOT / "loadtest" / "results" / f"{args.name}-partial.json").write_text(json.dumps(result))
    finally:
        remove_stack()
    (ROOT / "loadtest" / "results" / f"{args.name}-partial.json").unlink()
    print("saved", save(args.name, result))


if __name__ == "__main__":
    main()
