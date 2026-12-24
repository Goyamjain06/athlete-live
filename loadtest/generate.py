"""Simulates devices and dashboard viewers. Runs inside the load stack.

Every sample has a fixed due time that does not depend on the server, and latency
is measured from it. A slow server therefore shows up as latency instead of
quietly slowing the test down.
"""

import argparse
import asyncio
import json
import math
import multiprocessing
import random
import sys
import time
from collections import Counter
from datetime import datetime, timezone

from websockets.asyncio.client import ClientConnection, connect

# The same numbers as in device/upload.cpp and device/upload.h.
POLL_S = 0.2
MAX_BATCH = 500
TIMEOUT_S = 5
BACKOFF_BASE_S = 1
MAX_BACKOFF_S = 30

DRAIN_LIMIT_S = 60


class Plan:
    """Every process builds the same plan, so a viewer knows when a sample was due."""

    def __init__(self, args, start):
        self.athletes = args.athletes
        self.start = start
        self.measure_from = start + args.warmup
        self.measure_to = self.measure_from + args.measure
        self.samples = args.warmup + args.measure
        self.wall_offset = time.time() - time.monotonic()
        dice = random.Random(1)
        # When in the second each device samples, and how much later it uploads:
        # the real device looks into its queue every 200 ms.
        self.phase = [dice.random() for _ in range(args.athletes + 1)]
        self.poll_delay = [dice.random() * POLL_S for _ in range(args.athletes + 1)]

    def due(self, athlete, seq):
        return self.start + self.phase[athlete] + self.poll_delay[athlete] + seq

    def measured(self, due):
        return self.measure_from <= due < self.measure_to


def make_batch(plan, athlete, first, last):
    samples = []
    for seq in range(first, last):
        recorded = plan.due(athlete, seq) - plan.poll_delay[athlete] + plan.wall_offset
        base = 100 + athlete % 80
        samples.append(
            {
                "seq": seq,
                "recorded_at": datetime.fromtimestamp(recorded, timezone.utc).isoformat(),
                "heart_rate": base + round(15 * math.sin((seq + athlete) / 20)) + seq % 2,
                # Carries seq to the viewer, which otherwise only sees readings.
                "motion_g": 1 + seq / 1000,
            }
        )
    return json.dumps(
        {
            "device_id": f"load-{athlete}",
            "session_id": f"00000000-0000-0000-0000-{athlete:012d}",
            "athlete_id": athlete,
            "simulated": True,
            "samples": samples,
        }
    ).encode()


class Connection:
    """Minimal HTTP/1.1 with keep-alive. General clients cost several times more
    CPU per request, and the generator must not become the bottleneck."""

    def __init__(self, host, port):
        self.host, self.port = host, port
        self.reader = self.writer = None

    async def post(self, body):
        if self.writer is None:
            self.reader, self.writer = await asyncio.open_connection(self.host, self.port)
        self.writer.write(
            b"POST /ingest HTTP/1.1\r\nHost: load\r\nContent-Type: application/json\r\n"
            b"Content-Length: %d\r\n\r\n" % len(body) + body
        )
        head = (await self.reader.readuntil(b"\r\n\r\n")).lower()
        length = int(head.split(b"content-length:")[1].split(b"\r\n")[0])
        await self.reader.readexactly(length)
        return int(head.split(b" ", 2)[1])

    def close(self):
        if self.writer:
            self.writer.close()
        self.reader = self.writer = None


async def simulate_device(plan, athlete, host, port, result):
    connection = Connection(host, port)
    seq = 0
    failures = 0
    give_up_at = plan.start + plan.samples + DRAIN_LIMIT_S
    while seq < plan.samples and time.monotonic() < give_up_at:
        due = plan.due(athlete, seq)
        wait = due - time.monotonic()
        if wait > 0:
            await asyncio.sleep(wait)
            if plan.measured(due):
                result["send_delay"].append(time.monotonic() - due)
        ready = int(time.monotonic() - plan.due(athlete, 0)) + 1
        last = min(max(ready, seq + 1), plan.samples, seq + MAX_BATCH)

        try:
            async with asyncio.timeout(TIMEOUT_S):
                outcome = await connection.post(make_batch(plan, athlete, seq, last))
        except (OSError, asyncio.IncompleteReadError) as error:
            outcome = type(error).__name__
            connection.close()

        if outcome == 200:
            acknowledged = time.monotonic()
            for sent in range(seq, last):
                if plan.measured(plan.due(athlete, sent)):
                    result["latency"].append(acknowledged - plan.due(athlete, sent))
            if plan.measured(acknowledged):
                result["acknowledged_in_window"] += last - seq
            result["batch_sizes"][last - seq] += 1
            result["acknowledged"] += last - seq
            seq = last
            failures = 0
            continue

        result["errors"][str(outcome)] += 1
        if isinstance(outcome, int) and 400 <= outcome < 500 and outcome not in (408, 429):
            result["rejected"] += last - seq
            seq = last
            continue
        ceiling = min(MAX_BACKOFF_S, BACKOFF_BASE_S * 2 ** min(failures, 10))
        failures += 1
        await asyncio.sleep(random.uniform(ceiling / 2, ceiling))
    connection.close()


def counting_connection(plan, result):
    class Counting(ClientConnection):
        def data_received(self, data):
            # Before decompression, so this is what crosses the network.
            if plan.measured(time.monotonic()):
                result["viewer_bytes"] += len(data)
            super().data_received(data)

    return Counting


async def simulate_viewer(plan, host, port, result):
    end = plan.measure_to
    while time.monotonic() < end:
        try:
            async with connect(
                f"ws://{host}:{port}/ws",
                max_size=None,
                create_connection=counting_connection(plan, result),
            ) as ws:
                while (left := end - time.monotonic()) > 0:
                    text = await asyncio.wait_for(ws.recv(), left)
                    received = time.monotonic()
                    message = json.loads(text)
                    if plan.measured(received):
                        result["viewer_messages"] += 1
                        result["viewer_text_bytes"] += len(text)
                    if message["type"] == "snapshot":
                        continue
                    for athlete in message["athletes"]:
                        seq = round((athlete["motion_g"] - 1) * 1000)
                        due = plan.due(athlete["athlete_id"], seq)
                        if plan.measured(due):
                            result["delay_ms"][round((received - due) * 1000)] += 1
        except TimeoutError:
            return
        except Exception as error:  # refused, dropped as too slow, or closed
            result["disconnects"][type(error).__name__] += 1
            await asyncio.sleep(1)


async def watch_event_loop(plan, lags):
    """If this process is overloaded, its own sleeps end late."""
    while time.monotonic() < plan.measure_to:
        before = time.monotonic()
        await asyncio.sleep(0.05)
        if plan.measured(before):
            lags.append(time.monotonic() - before - 0.05)


def percentiles(values):
    ordered = sorted(values)
    if not ordered:
        return None
    at = lambda share: round(ordered[math.ceil(share * len(ordered)) - 1] * 1000, 1)
    return {
        "count": len(ordered), "p50_ms": at(0.5), "p95_ms": at(0.95), "p99_ms": at(0.99),
        "max_ms": at(1),
    }


def histogram_percentiles(counts):
    total = sum(counts.values())
    if not total:
        return None
    out = {"count": total}
    for name, share in [("p50_ms", 0.5), ("p95_ms", 0.95), ("p99_ms", 0.99), ("max_ms", 1)]:
        seen = 0
        for value in sorted(counts):
            seen += counts[value]
            if seen >= math.ceil(share * total):
                out[name] = value
                break
    return out


async def run_role(role, share, args, start):
    plan = Plan(args, start)
    lags = []
    result = {
        "latency": [], "send_delay": [], "batch_sizes": Counter(), "errors": Counter(),
        "acknowledged": 0, "acknowledged_in_window": 0, "rejected": 0,
        "delay_ms": Counter(), "disconnects": Counter(),
        "viewer_bytes": 0, "viewer_text_bytes": 0, "viewer_messages": 0,
    }
    if role == "devices":
        jobs = [simulate_device(plan, a, args.host, args.port, result) for a in share]
    else:
        jobs = [simulate_viewer(plan, args.host, args.port, result) for _ in share]
    cpu_before, wall_before = time.process_time(), time.monotonic()
    await asyncio.gather(watch_event_loop(plan, lags), *jobs)
    result["cpu_percent"] = round(
        100 * (time.process_time() - cpu_before) / (time.monotonic() - wall_before), 1
    )
    result["loop_lag"] = lags
    result["finished_at"] = time.monotonic()
    return result


def run_process(role, share, args, start, results):
    results.put((role, asyncio.run(run_role(role, share, args, start))))


async def answer_everything(reader, writer):
    """Stand-in server that does no work, to measure the generator alone."""
    try:
        while True:
            head = (await reader.readuntil(b"\r\n\r\n")).lower()
            await reader.readexactly(int(head.split(b"content-length:")[1].split(b"\r\n")[0]))
            writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\n{}")
    except (asyncio.IncompleteReadError, ConnectionError):
        writer.close()


async def serve_stub(port):
    server = await asyncio.start_server(answer_everything, "127.0.0.1", port)
    await server.serve_forever()


def run_stub(port):
    asyncio.run(serve_stub(port))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--athletes", type=int, required=True)
    parser.add_argument("--viewers", type=int, default=20)
    parser.add_argument("--warmup", type=int, default=60)
    parser.add_argument("--measure", type=int, default=300)
    parser.add_argument("--host", default="server")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--stub", action="store_true")
    args = parser.parse_args()
    if args.warmup + args.measure > 999:
        parser.error("motion_g can only carry seq up to 999")

    if args.stub:
        args.host, args.port, args.viewers = "127.0.0.1", 9000, 0
        multiprocessing.Process(target=run_stub, args=(args.port,), daemon=True).start()

    start = time.monotonic() + 3
    ids = range(1, args.athletes + 1)
    work = [("devices", ids[0::2]), ("devices", ids[1::2])]
    if args.viewers:
        work.append(("viewers", range(args.viewers)))
    results = multiprocessing.Queue()
    for role, share in work:
        multiprocessing.Process(target=run_process, args=(role, share, args, start, results)).start()

    # The caller samples container CPU between these two lines.
    time.sleep(start + args.warmup - time.monotonic())
    print("MEASURE_START", file=sys.stderr, flush=True)
    time.sleep(args.measure)
    print("MEASURE_END", file=sys.stderr, flush=True)

    collected = [results.get() for _ in work]
    devices = [r for role, r in collected if role == "devices"]
    viewers = [r for role, r in collected if role == "viewers"]
    add = lambda key: sum((r[key] for r in devices), Counter())
    report = {
        "athletes": args.athletes,
        "viewers": args.viewers,
        "warmup_s": args.warmup,
        "measure_s": args.measure,
        "upload_latency": percentiles([v for r in devices for v in r["latency"]]),
        "samples_per_second": round(
            sum(r["acknowledged_in_window"] for r in devices) / args.measure, 1
        ),
        "errors": dict(add("errors")),
        "samples_created": args.athletes * (args.warmup + args.measure),
        "samples_acknowledged": sum(r["acknowledged"] for r in devices),
        "samples_rejected": sum(r["rejected"] for r in devices),
        "batch_sizes": dict(sorted(add("batch_sizes").items())),
        "finished_after_last_sample_s": round(
            max(r["finished_at"] for r in devices) - (start + args.warmup + args.measure), 1
        ),
        "upload_to_viewer": histogram_percentiles(
            sum((r["delay_ms"] for r in viewers), Counter())
        ),
        "per_viewer_per_second": {
            name: round(sum(r[key] for r in viewers) / args.viewers / args.measure, 2)
            for name, key in [
                ("bytes_on_the_wire", "viewer_bytes"),
                ("bytes_before_compression", "viewer_text_bytes"),
                ("messages", "viewer_messages"),
            ]
        } if args.viewers else None,
        "viewer_disconnects": dict(sum((r["disconnects"] for r in viewers), Counter())),
        "generator": {
            "send_delay": percentiles([v for r in devices for v in r["send_delay"]]),
            "event_loop_lag": percentiles([v for _, r in collected for v in r["loop_lag"]]),
            "cpu_percent_of_one_core_per_process": [
                {role: r["cpu_percent"]} for role, r in collected
            ],
        },
    }
    print(json.dumps(report))


if __name__ == "__main__":
    main()
