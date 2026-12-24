"""Signal quality, alert and session total rules. Pure functions: no database, network or clock."""

import json
from dataclasses import asdict, dataclass, field, replace

# Demo values, chosen for simulated data. They are not medical limits.
LOST_AFTER_S = 5
MAX_JUMP_BPM = 30
JUMP_WINDOW_S = 1.5  # one second, plus room for uneven 1 Hz timestamps
NEW_BASELINE_AFTER_S = 5
FLAT_AFTER_S = 60
MAX_MOTION_G = 3.5
ALERT_START_BPM = 180
ALERT_START_AFTER_S = 30
ALERT_END_BPM = 170
ALERT_END_AFTER_S = 15
GAP_RESET_S = 10
MAX_HEART_RATE_BPM = 190
ZONES_FROM_PERCENT = (50, 60, 70, 80, 90)
MAX_ZONE_STEP_S = 2.5


@dataclass(frozen=True)
class Sample:
    seq: int
    time: float  # recorded time in seconds
    heart_rate: int | None
    motion_g: float | None


@dataclass(frozen=True)
class Verdict:
    quality: str  # good, poor, missing or lost
    reason: str | None = None


@dataclass(frozen=True)
class Alert:
    start_seq: int
    started_at: float
    ended_at: float | None = None


@dataclass(frozen=True)
class SignalState:
    time: float | None = None
    baseline: int | None = None  # the last good heart rate
    baseline_at: float = 0
    jumping: bool = False
    value: int | None = None
    value_since: float = 0
    missing_since: float | None = None


@dataclass(frozen=True)
class AlertState:
    time: float | None = None  # of the last good reading
    high_since: float | None = None
    high_seq: int = 0
    low_since: float | None = None
    active: Alert | None = None


@dataclass(frozen=True)
class Totals:
    started_at: float | None = None
    low: int | None = None
    high: int | None = None
    below_s: float = 0  # below the first zone
    zones_s: tuple[float, ...] = (0,) * len(ZONES_FROM_PERCENT)
    # The sample before this one, if it was good.
    previous_at: float | None = None
    previous_bpm: int = 0


@dataclass(frozen=True)
class State:
    last_seq: int = -1
    signal: SignalState = field(default_factory=SignalState)
    alert: AlertState = field(default_factory=AlertState)
    # None for a state saved before totals existed. Those need a replay.
    totals: Totals | None = field(default_factory=Totals)


@dataclass(frozen=True)
class Outcome:
    state: State
    verdicts: dict[int, Verdict]  # by seq
    alerts: list[Alert]  # started or ended by these samples


def interrupted(previous: float | None, time: float) -> bool:
    """A long gap, or a device clock that was set back."""
    return previous is not None and not 0 <= time - previous <= GAP_RESET_S


def judge(state: SignalState, sample: Sample) -> tuple[SignalState, Verdict]:
    if interrupted(state.time, sample.time):
        state = SignalState()
    state = replace(state, time=sample.time)

    if sample.heart_rate is None:
        since = sample.time if state.missing_since is None else state.missing_since
        state = replace(state, missing_since=since, value=None)
        lost = sample.time - since >= LOST_AFTER_S
        return state, Verdict("lost" if lost else "missing", "No heart rate")

    since = state.value_since if sample.heart_rate == state.value else sample.time
    without_good = sample.time - state.baseline_at
    # A jump stays suspicious until the value comes back or the time runs out.
    # Then it was a real change and becomes the new baseline.
    jumping = (
        state.baseline is not None
        and abs(sample.heart_rate - state.baseline) > MAX_JUMP_BPM
        and without_good < NEW_BASELINE_AFTER_S
        and (without_good <= JUMP_WINDOW_S or state.jumping)
    )
    state = replace(
        state, value=sample.heart_rate, value_since=since, missing_since=None, jumping=jumping
    )

    if sample.motion_g is not None and sample.motion_g > MAX_MOTION_G:
        return state, Verdict("poor", "High motion")
    if jumping:
        return state, Verdict("poor", "Sudden jump")
    if sample.time - since >= FLAT_AFTER_S:
        return state, Verdict("poor", "Flat signal")
    return replace(state, baseline=sample.heart_rate, baseline_at=sample.time), Verdict("good")


def follow_alert(state: AlertState, sample: Sample) -> tuple[AlertState, Alert | None]:
    """Takes good readings only. Returns the alert if this reading started or ended it."""
    if interrupted(state.time, sample.time):
        state = AlertState(active=state.active)
    state = replace(state, time=sample.time)

    if state.active is None:
        if sample.heart_rate <= ALERT_START_BPM:
            return replace(state, high_since=None), None
        if state.high_since is None:
            return replace(state, high_since=sample.time, high_seq=sample.seq), None
        if sample.time - state.high_since < ALERT_START_AFTER_S:
            return state, None
        # Dated from the first high reading, not from the moment it was confirmed.
        alert = Alert(state.high_seq, state.high_since)
        return AlertState(time=sample.time, active=alert), alert

    if sample.heart_rate >= ALERT_END_BPM:
        return replace(state, low_since=None), None
    if state.low_since is None:
        return replace(state, low_since=sample.time), None
    if sample.time - state.low_since < ALERT_END_AFTER_S:
        return state, None
    return AlertState(time=sample.time), replace(state.active, ended_at=state.low_since)


def add_up(totals: Totals, sample: Sample, good: bool) -> Totals:
    if totals.started_at is None:
        totals = replace(totals, started_at=sample.time)
    if not good:
        return replace(totals, previous_at=None)

    below_s, zones_s = totals.below_s, totals.zones_s
    if totals.previous_at is not None and 0 <= sample.time - totals.previous_at <= MAX_ZONE_STEP_S:
        step = sample.time - totals.previous_at
        percent = 100 * totals.previous_bpm / MAX_HEART_RATE_BPM
        zone = sum(percent >= start for start in ZONES_FROM_PERCENT) - 1
        if zone < 0:
            below_s += step
        else:
            zones_s = (*zones_s[:zone], zones_s[zone] + step, *zones_s[zone + 1 :])
    return Totals(
        totals.started_at,
        sample.heart_rate if totals.low is None else min(totals.low, sample.heart_rate),
        sample.heart_rate if totals.high is None else max(totals.high, sample.heart_rate),
        below_s,
        zones_s,
        sample.time,
        sample.heart_rate,
    )


def advance(state: State, samples: list[Sample]) -> Outcome:
    """Applies samples in seq order. One long run gives the same result as many short ones."""
    signal, alert, totals = state.signal, state.alert, state.totals
    verdicts = {}
    changed = {}
    for sample in samples:
        signal, verdict = judge(signal, sample)
        verdicts[sample.seq] = verdict
        good = verdict.quality == "good"
        totals = add_up(totals, sample, good)
        if good:
            alert, change = follow_alert(alert, sample)
            if change:
                changed[change.start_seq] = change
    last_seq = samples[-1].seq if samples else state.last_seq
    return Outcome(State(last_seq, signal, alert, totals), verdicts, list(changed.values()))


def state_to_json(state: State) -> str:
    return json.dumps(asdict(state))


def state_from_json(text: str) -> State:
    saved = json.loads(text)
    active = saved["alert"].pop("active")
    totals = saved.get("totals")
    if totals:
        totals = Totals(**totals | {"zones_s": tuple(totals["zones_s"])})
    return State(
        saved["last_seq"],
        SignalState(**saved["signal"]),
        AlertState(**saved["alert"], active=Alert(**active) if active else None),
        totals,
    )
