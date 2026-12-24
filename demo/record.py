"""Saves 10 minutes of the simulated athletes as recording.json for the browser demo.

The replay repeats these minutes forever, so this looks for a stretch whose end leads
back into its start, and checks with the server's own rules that it does.
"""

import asyncio
import json
import os
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from statistics import median

import asyncpg

ROOT = Path(__file__).parents[1]
sys.path.insert(0, str(ROOT / "server"))
from rules import (  # noqa: E402
    ALERT_START_AFTER_S, MAX_HEART_RATE_BPM, ZONES_FROM_PERCENT, Sample, State, advance,
)

LAP_S = 600
MAX_STEP_AT_THE_END_BPM = 6
OUTPUT = ROOT / "demo" / "recording.json"


@dataclass
class Recorded:
    sample: Sample
    delay_s: float
    good: bool = False
    alerting: bool = False


async def load(conn):
    # The real watch uploads to the same tables. Its data must never end up here, so
    # one real session is enough to refuse the whole database.
    sessions = await conn.fetch(
        "SELECT device_id, session_id, athlete_id, name, simulated FROM sessions "
        "JOIN athletes USING (athlete_id) ORDER BY athlete_id"
    )
    if not all(s["simulated"] and re.fullmatch("sim-[0-9]+", s["device_id"]) for s in sessions):
        sys.exit("this database has data that is not simulated, use a fresh one")
    if [s["athlete_id"] for s in sessions] != list(range(1, 13)):
        sys.exit("expected one session for each of the 12 demo athletes")

    athletes = {}
    for session in sessions:
        rows = await conn.fetch(
            "SELECT seq, recorded_at, received_at, heart_rate, motion_g FROM samples "
            "WHERE device_id = $1 AND session_id = $2 ORDER BY seq",
            session["device_id"], session["session_id"],
        )
        recorded = []
        state = State()
        for row in rows:
            time = row["recorded_at"].timestamp()
            sample = Sample(row["seq"], time, row["heart_rate"], row["motion_g"])
            outcome = advance(state, [sample])
            state = outcome.state
            recorded.append(Recorded(
                sample,
                max(0, row["received_at"].timestamp() - time),
                outcome.verdicts[sample.seq].quality == "good",
                state.alert.active is not None or state.alert.high_since is not None,
            ))
        athletes[session["athlete_id"]] = (session["name"], recorded)
    return athletes


def lap_from(recorded, start):
    return [r for r in recorded if start <= r.sample.time < start + LAP_S]


def step_at_the_end(lap):
    """How far the end of the lap is from its start in bpm. None if it cannot be a loop."""
    edges = lap[-5:] + lap[:5]
    if any(not r.good or r.alerting or r.delay_s > 1 for r in edges):
        return None
    return abs(
        median(r.sample.heart_rate for r in lap[-5:]) - median(r.sample.heart_rate for r in lap[:5])
    )


def find_start(athletes):
    first = max(recorded[0].sample.time for _, recorded in athletes.values()) + 5
    last = min(recorded[-1].sample.time for _, recorded in athletes.values()) - LAP_S - 60
    best = None
    for start in range(int(first), int(last)):
        steps = [step_at_the_end(lap_from(recorded, start)) for _, recorded in athletes.values()]
        if None not in steps and (best is None or max(steps) < best[0]):
            best = max(steps), start
    if best is None or best[0] > MAX_STEP_AT_THE_END_BPM:
        sys.exit(f"no stretch that loops yet, record for longer (best: {best})")
    print(f"largest step where the loop restarts: {best[0]:.0f} bpm")
    return best[1]


def play(lap, start, laps):
    """Runs the server's rules over the same lap several times without a break."""
    state = State()
    played = []
    for number in range(laps):
        entries, alerts = [], []
        for r in lap:
            sample = Sample(
                len(played) * len(lap) + len(entries),
                r.sample.time - start + number * LAP_S,
                r.sample.heart_rate,
                r.sample.motion_g,
            )
            outcome = advance(state, [sample])
            state = outcome.state
            alerts += [a for a in outcome.alerts if a.ended_at is not None]
            entries.append((r, outcome.verdicts[sample.seq], state.alert.active, state.totals))
        played.append((entries, alerts))
    return played


def seconds_in_zones(totals):
    return [totals.below_s, *totals.zones_s]


def describe(name, lap, start):
    # The first lap starts from nothing. The second is what every later one looks like.
    first, second, third = play(lap, start, 3)

    def shape(played, number):
        entries, alerts = played
        shift = number * LAP_S
        return (
            [(verdict, active and round(active.started_at - shift, 2))
             for _, verdict, active, _ in entries],
            [(round(a.started_at - shift, 2), round(a.ended_at - shift, 2)) for a in alerts],
        )

    if not shape(first, 0) == shape(second, 1) == shape(third, 2):
        sys.exit(f"{name}: the rules judge the repeated lap differently")

    before = seconds_in_zones(first[0][-1][3])
    samples = []
    for r, verdict, active, totals in second[0]:
        so_far = [round(b - a, 1) for a, b in zip(before, seconds_in_zones(totals))]
        samples.append([
            round(r.sample.time - start, 2),
            round(r.delay_s, 1),
            r.sample.heart_rate,
            None if r.sample.motion_g is None else round(r.sample.motion_g, 2),
            verdict.quality,
            verdict.reason,
            active and round(active.started_at - LAP_S, 2),
            so_far,
        ])
    totals = second[0][-1][3]
    return {
        "name": name,
        "low": totals.low,
        "high": totals.high,
        "samples": samples,
        "alerts": shape(second, 1)[1],
    }


def check_contents(athletes):
    samples = [sample for athlete in athletes.values() for sample in athlete["samples"]]
    seen = {
        "an alert": any(athlete["alerts"] for athlete in athletes.values()),
        "a spike": any(s[5] == "Sudden jump" for s in samples),
        "high motion": any(s[5] == "High motion" for s in samples),
        "a lost signal": any(s[4] == "lost" for s in samples),
        "an athlete going offline": any(s[1] > 20 for s in samples),
    }
    missing = [name for name, found in seen.items() if not found]
    if missing:
        sys.exit(f"missing from the recording: {', '.join(missing)}")


async def main():
    port = os.environ["DB_PORT"]
    conn = await asyncpg.connect(
        f"postgresql://athlete:local-dev-only@127.0.0.1:{port}/athlete_live"
    )
    loaded = await load(conn)
    await conn.close()

    start = find_start(loaded)
    athletes = {
        athlete_id: describe(name, lap_from(recorded, start), start)
        for athlete_id, (name, recorded) in loaded.items()
    }
    check_contents(athletes)
    first_alert = min(a["alerts"][0][0] for a in athletes.values() if a["alerts"])
    recording = {
        "lap_s": LAP_S,
        # A first visit starts here, a few seconds into an alert.
        "opens_at": round(first_alert + ALERT_START_AFTER_S + 5),
        "max_heart_rate": MAX_HEART_RATE_BPM,
        "zones_from_percent": ZONES_FROM_PERCENT,
        "athletes": athletes,
    }
    OUTPUT.write_text(json.dumps(recording, separators=(",", ":")) + "\n")
    print(f"{OUTPUT.name}: {OUTPUT.stat().st_size / 1e6:.2f} MB, "
          f"{sum(len(a['samples']) for a in athletes.values())} samples")


asyncio.run(main())
