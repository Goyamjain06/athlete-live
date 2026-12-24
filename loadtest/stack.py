"""Starts and inspects the separate athlete-load stack. Used by both tests."""

import json
import os
import platform
import subprocess
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).parents[1]
PROJECT = "athlete-load"
COMPOSE = [
    "docker", "compose", "-p", PROJECT, "-f", "docker-compose.yml", "-f", "loadtest/compose.yml",
]


def run(*command: str) -> str:
    done = subprocess.run(command, cwd=ROOT, capture_output=True, text=True)
    if done.returncode != 0:
        raise RuntimeError(f"{' '.join(command)} failed: {done.stderr.strip()}")
    return done.stdout.strip()


def compose(*args: str) -> str:
    return run(*COMPOSE, *args)


def query(sql: str) -> list[list[str]]:
    out = compose(
        "exec", "-T", "db", "psql", "-U", "athlete", "athlete_live", "-tA", "-F", "\t", "-c", sql
    )
    return [line.split("\t") for line in out.splitlines()]


def fresh_stack() -> None:
    remove_stack()
    compose("up", "-d", "--build", "--wait", "db", "server")
    # Without this a server that crashes at startup would still be "measured".
    give_up_at = time.monotonic() + 15
    while True:
        try:
            with urllib.request.urlopen("http://127.0.0.1:8001/", timeout=2):
                return
        except OSError:
            if time.monotonic() > give_up_at:
                raise RuntimeError("server did not start:\n" + compose("logs", "--tail", "20", "server"))
            time.sleep(0.2)


def remove_stack() -> None:
    compose("--profile", "load", "--profile", "demo", "down", "-v", "--remove-orphans")


def environment() -> dict:
    docker = json.loads(run("docker", "info", "--format", "{{json .}}"))
    others = run("docker", "ps", "--format", "{{.Names}}").splitlines()
    return {
        "date": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "commit": run("git", "rev-parse", "--short", "HEAD"),
        "uncommitted_files": run("git", "status", "--short").splitlines(),
        "machine": run("sysctl", "-n", "machdep.cpu.brand_string"),
        "machine_cpus": os.cpu_count(),
        "machine_memory_gb": round(int(run("sysctl", "-n", "hw.memsize")) / 2**30, 1),
        "os": f"macOS {platform.mac_ver()[0]}",
        "power": run("pmset", "-g", "batt").splitlines()[0],
        "docker_version": docker["ServerVersion"],
        "docker_cpus": docker["NCPU"],
        "docker_memory_gb": round(docker["MemTotal"] / 2**30, 1),
        "container_limits": "none, all containers share the Docker limits above",
        "client_and_server_share_one_laptop": True,
        "other_containers_running": [name for name in others if not name.startswith(PROJECT)],
    }


def save(name: str, result: dict) -> Path:
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H%M%SZ")
    path = ROOT / "loadtest" / "results" / f"{name}-{stamp}.json"
    path.write_text(json.dumps(result, indent=2) + "\n")
    return path
