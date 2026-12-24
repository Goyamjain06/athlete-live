import json
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from itertools import groupby
from uuid import UUID

import asyncpg

from alerts import to_datetime, to_sample
from rules import Alert, State, Totals, Verdict, advance, state_from_json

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
    verdict: Verdict

    @property
    def session(self) -> tuple[str, UUID]:
        return self.device_id, self.session_id

    @property
    def taken_at(self) -> datetime:
        # A reading cannot be taken after it arrived. This stops a device clock
        # that runs ahead from making old readings look live.
        return min(self.recorded_at, self.received_at)

    def is_newer_than(self, other: "Reading") -> bool:
        # Within a session seq is the true order, even if the device clock jumps.
        # Between sessions seq means nothing, so time has to decide.
        if self.session == other.session:
            return self.seq > other.seq
        return self.taken_at > other.taken_at


@dataclass
class TracePoint:
    version: int
    taken_at: datetime
    heart_rate: int | None
    good: bool


@dataclass
class Athlete:
    newest: Reading
    version: int = 0
    # Both belong to the session of the newest reading.
    alert: Alert | None = None
    totals: Totals | None = None
    trace: list[TracePoint] = field(default_factory=list)


class LiveState:
    """The newest reading and the last 60 seconds of each athlete.

    Every upload gets the next version number, so a viewer only has to remember
    the last version it was sent.
    """

    def __init__(self):
        self.version = 0
        self._athletes: dict[int, Athlete] = {}

    def add(
        self, readings: list[Reading], open_alert: Alert | None, totals: Totals | None = None
    ) -> None:
        """All readings must come from one session. open_alert is its alert, if any."""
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
                    TracePoint(
                        self.version,
                        reading.taken_at,
                        reading.heart_rate,
                        reading.verdict.quality == "good",
                    )
                )
                athlete.version = self.version
        # Late data from an older session can add a past alert, never a current one.
        if athlete.newest.session == reading.session and (
            (athlete.alert, athlete.totals) != (open_alert, totals)
        ):
            athlete.alert = open_alert
            athlete.totals = totals
            athlete.version = self.version

    def open_alert(self, athlete_id: int) -> tuple[str, UUID, int] | None:
        athlete = self._athletes.get(athlete_id)
        if athlete is None or athlete.alert is None:
            return None
        return *athlete.newest.session, athlete.alert.start_seq

    def changed_since(self, version: int, until: int) -> list[dict]:
        """What a viewer that has seen `version` needs to reach `until`."""
        now = datetime.now(timezone.utc)
        return [
            describe(a, version, until, now) for a in self._athletes.values() if a.version > version
        ]

    def athlete_since(self, athlete_id: int, version: int) -> list[dict]:
        """The same for one athlete, with the session totals. Empty if nothing changed."""
        athlete = self._athletes.get(athlete_id)
        if athlete is None or athlete.version <= version:
            return []
        now = datetime.now(timezone.utc)
        described = describe(athlete, version, self.version, now)
        return [described | {"session": describe_session(athlete, now)}]

    def session_without_totals(self, athlete_id: int) -> tuple[str, UUID] | None:
        athlete = self._athletes.get(athlete_id)
        if athlete is None or athlete.totals is not None:
            return None
        return athlete.newest.session

    def add_rebuilt_totals(
        self, athlete_id: int, session: tuple[str, UUID], totals: Totals | None
    ) -> None:
        # An upload during the rebuild has brought newer ones.
        if self.session_without_totals(athlete_id) == session:
            self._athletes[athlete_id].totals = totals


def describe(athlete: Athlete, version: int, until: int, now: datetime) -> dict:
    newest = athlete.newest
    return {
        "athlete_id": newest.athlete_id,
        "name": newest.name,
        "simulated": newest.simulated,
        "heart_rate": newest.heart_rate,
        "motion_g": newest.motion_g,
        "age_s": age_s(newest.taken_at, now),
        "quality": newest.verdict.quality,
        "reason": newest.verdict.reason,
        "alert_age_s": athlete.alert and device_age_s(athlete, athlete.alert.started_at, now),
        # Only the points this viewer does not have yet.
        "trace": [
            [age_s(p.taken_at, now), p.heart_rate, p.good]
            for p in athlete.trace
            if version < p.version <= until and p.taken_at >= now - TRACE_LENGTH
        ],
    }


def describe_session(athlete: Athlete, now: datetime) -> dict:
    totals = athlete.totals
    return {
        "started_s_ago": device_age_s(athlete, totals.started_at, now),
        "low": totals.low,
        "high": totals.high,
        "below_s": round(totals.below_s),
        "zones_s": [round(seconds) for seconds in totals.zones_s],
    }


class SharedUpdates:
    """Builds each update once per tick, for all viewers that have seen the same data.

    Everybody leaves a tick at the same version, so a viewer that joined late or fell
    behind needs one update of its own and shares again from the next tick.
    """

    def __init__(self, live: LiveState):
        self._live = live
        self._tick: int | None = None
        self._version = 0
        self._messages: dict[int, str | None] = {}

    def since(self, version: int, tick: int) -> tuple[int, str | None]:
        """The version this tick ends at and the message to get there, if any."""
        if tick != self._tick:
            self._tick = tick
            self._version = self._live.version
            self._messages = {}
        if version not in self._messages:
            athletes = self._live.changed_since(version, self._version)
            self._messages[version] = to_message("changes", athletes) if athletes else None
        return self._version, self._messages[version]


def to_message(message_type: str, athletes: list[dict], **more) -> str:
    return json.dumps(
        {"type": message_type, "athletes": athletes, **more}, separators=(",", ":"), ensure_ascii=False
    )


def age_s(taken_at: datetime, now: datetime) -> float:
    # An age, not a timestamp: the browser clock may be wrong too.
    return max(0.0, round((now - taken_at).total_seconds(), 1))


def device_age_s(athlete: Athlete, recorded: float, now: datetime) -> float:
    """The age of a moment on the device clock, corrected by as much as that runs ahead."""
    clock_ahead = athlete.newest.recorded_at - athlete.newest.taken_at
    return age_s(to_datetime(recorded) - clock_ahead, now)


# Walks the primary key backwards once per session instead of reading every
# sample. Devices sample at 1 Hz, so 120 rows cover the trace and the minute
# before it, which the flat signal rule needs. A session that has been quiet for
# longer only needs its last reading.
RECENT_PER_SESSION = """
    SELECT s.athlete_id, a.name, s.simulated, s.device_id, s.session_id, s.rule_state,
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
        LIMIT CASE WHEN last.received_at > $1 THEN 120 ELSE 1 END
    ) AS recent
    ORDER BY s.device_id, s.session_id, recent.seq
"""


async def load_live_state(pool: asyncpg.Pool) -> LiveState:
    live = LiveState()
    trace_start = datetime.now(timezone.utc) - TRACE_LENGTH
    rows = await pool.fetch(RECENT_PER_SESSION, trace_start)
    for _, group in groupby(rows, key=lambda row: (row["device_id"], row["session_id"])):
        session_rows = [dict(row) for row in group]
        verdicts = advance(State(), [to_sample(row) for row in session_rows]).verdicts
        saved_state = [row.pop("rule_state") for row in session_rows][-1]
        readings = [Reading(**row, verdict=verdicts[row["seq"]]) for row in session_rows]
        state = state_from_json(saved_state) if saved_state else State(totals=None)
        live.add(readings, state.alert.active, state.totals)
    return live
