from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from uuid import UUID

import asyncpg

TRACE_LENGTH = timedelta(seconds=60)


@dataclass(frozen=True)
class Reading:
    athlete_id: int
    name: str
    simulated: bool
    device_id: str
    session_id: UUID
    seq: int
    heart_rate: int | None
    motion_g: float | None
    recorded_at: datetime
    received_at: datetime

    @property
    def taken_at(self) -> datetime:
        # A reading cannot be taken after it arrived. This stops a device clock
        # that runs ahead from making old readings look live.
        return min(self.recorded_at, self.received_at)

    def is_newer_than(self, other: "Reading") -> bool:
        # Within a session seq is the true order, even if the device clock jumps.
        # Between sessions seq means nothing, so time has to decide.
        if (self.device_id, self.session_id) == (other.device_id, other.session_id):
            return self.seq > other.seq
        return self.taken_at > other.taken_at


@dataclass
class TracePoint:
    version: int
    taken_at: datetime
    heart_rate: int | None


@dataclass
class Athlete:
    newest: Reading
    version: int = 0
    trace: list[TracePoint] = field(default_factory=list)


class LiveState:
    """The newest reading and the last 60 seconds of each athlete.

    Every upload gets the next version number, so a viewer only has to remember
    the last version it was sent.
    """

    def __init__(self):
        self.version = 0
        self._athletes: dict[int, Athlete] = {}

    def add(self, readings: list[Reading]) -> None:
        self.version += 1
        trace_start = datetime.now(timezone.utc) - TRACE_LENGTH
        for reading in readings:
            athlete = self._athletes.get(reading.athlete_id)
            if athlete is None:
                athlete = self._athletes[reading.athlete_id] = Athlete(reading, self.version)
            elif reading.is_newer_than(athlete.newest):
                athlete.newest = reading
                athlete.version = self.version
            # A late reading never becomes the newest, but it does fill its gap
            # in the trace.
            if reading.taken_at >= trace_start:
                athlete.trace = [p for p in athlete.trace if p.taken_at >= trace_start]
                athlete.trace.append(
                    TracePoint(self.version, reading.taken_at, reading.heart_rate)
                )
                athlete.version = self.version

    def changed_since(self, version: int) -> list[dict]:
        now = datetime.now(timezone.utc)
        return [
            {
                "athlete_id": a.newest.athlete_id,
                "name": a.newest.name,
                "simulated": a.newest.simulated,
                "heart_rate": a.newest.heart_rate,
                "motion_g": a.newest.motion_g,
                "age_s": age_s(a.newest.taken_at, now),
                # Only the points this viewer does not have yet.
                "trace": [
                    [age_s(p.taken_at, now), p.heart_rate]
                    for p in a.trace
                    if p.version > version and p.taken_at >= now - TRACE_LENGTH
                ],
            }
            for a in self._athletes.values()
            if a.version > version
        ]


def age_s(taken_at: datetime, now: datetime) -> float:
    # An age, not a timestamp: the browser clock may be wrong too.
    return max(0.0, round((now - taken_at).total_seconds(), 1))


# Walks the primary key backwards once per session instead of reading every
# sample. Devices sample at 1 Hz, so 60 rows cover the trace; a session that has
# been quiet for longer only needs its last reading.
RECENT_PER_SESSION = """
    SELECT s.athlete_id, a.name, s.simulated, s.device_id, s.session_id,
           recent.seq, recent.heart_rate, recent.motion_g,
           recent.recorded_at, recent.received_at
    FROM sessions s
    JOIN athletes a USING (athlete_id)
    CROSS JOIN LATERAL (
        SELECT received_at
        FROM samples
        WHERE device_id = s.device_id AND session_id = s.session_id
        ORDER BY seq DESC
        LIMIT 1
    ) AS last
    CROSS JOIN LATERAL (
        SELECT seq, heart_rate, motion_g, recorded_at, received_at
        FROM samples
        WHERE device_id = s.device_id AND session_id = s.session_id
        ORDER BY seq DESC
        LIMIT CASE WHEN last.received_at > $1 THEN 60 ELSE 1 END
    ) AS recent
"""


async def load_live_state(pool: asyncpg.Pool) -> LiveState:
    live = LiveState()
    trace_start = datetime.now(timezone.utc) - TRACE_LENGTH
    rows = await pool.fetch(RECENT_PER_SESSION, trace_start)
    live.add([Reading(**row) for row in rows])
    return live
