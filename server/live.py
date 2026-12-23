from dataclasses import dataclass
from datetime import datetime, timezone
from uuid import UUID

import asyncpg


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


class LiveState:
    """The newest reading of each athlete.

    Every change gets the next version number, so a viewer only has to remember
    the last version it was sent.
    """

    def __init__(self):
        self.version = 0
        self._latest: dict[int, tuple[int, Reading]] = {}

    def update(self, reading: Reading) -> None:
        current = self._latest.get(reading.athlete_id)
        if current and not reading.is_newer_than(current[1]):
            return
        self.version += 1
        self._latest[reading.athlete_id] = (self.version, reading)

    def changed_since(self, version: int) -> list[dict]:
        now = datetime.now(timezone.utc)
        return [
            {
                "athlete_id": r.athlete_id,
                "name": r.name,
                "simulated": r.simulated,
                "heart_rate": r.heart_rate,
                "motion_g": r.motion_g,
                # An age, not a timestamp: the browser clock may be wrong too.
                "age_s": max(0.0, round((now - r.taken_at).total_seconds(), 1)),
            }
            for changed_at, r in self._latest.values()
            if changed_at > version
        ]


# One backwards primary key lookup per session, instead of reading every sample.
LATEST_PER_SESSION = """
    SELECT s.athlete_id, a.name, s.simulated, s.device_id, s.session_id,
           last.seq, last.heart_rate, last.motion_g, last.recorded_at, last.received_at
    FROM sessions s
    JOIN athletes a USING (athlete_id)
    CROSS JOIN LATERAL (
        SELECT seq, heart_rate, motion_g, recorded_at, received_at
        FROM samples
        WHERE device_id = s.device_id AND session_id = s.session_id
        ORDER BY seq DESC
        LIMIT 1
    ) AS last
"""


async def load_live_state(pool: asyncpg.Pool) -> LiveState:
    live = LiveState()
    for row in await pool.fetch(LATEST_PER_SESSION):
        live.update(Reading(**row))
    return live
