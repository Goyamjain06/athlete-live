from datetime import datetime, timezone
from uuid import UUID

import asyncpg

from rules import Alert, Outcome, Sample, State, advance, state_from_json, state_to_json


def to_sample(row: asyncpg.Record) -> Sample:
    # Recorded time, because durations are only right on the device's own clock.
    return Sample(row["seq"], row["recorded_at"].timestamp(), row["heart_rate"], row["motion_g"])


def to_datetime(seconds: float) -> datetime:
    return datetime.fromtimestamp(seconds, timezone.utc)


async def apply_rules(
    conn: asyncpg.Connection,
    device_id: str,
    session_id: UUID,
    saved_state: str | None,
    inserted: list[asyncpg.Record],
) -> Outcome:
    """Runs inside the ingest transaction, with the session row locked."""
    state = state_from_json(saved_state) if saved_state else None
    samples = sorted((to_sample(row) for row in inserted), key=lambda s: s.seq)

    if state is None or samples[0].seq <= state.last_seq:
        # Samples arrived out of order. Replaying the session is slow but rare,
        # and gives the alerts it would have had in the right order.
        await conn.execute(
            "DELETE FROM alerts WHERE device_id = $1 AND session_id = $2", device_id, session_id
        )
        rows = await conn.fetch(
            """
            SELECT seq, recorded_at, heart_rate, motion_g FROM samples
            WHERE device_id = $1 AND session_id = $2
            ORDER BY seq
            """,
            device_id, session_id,
        )
        state = State()
        samples = [to_sample(row) for row in rows]

    outcome = advance(state, samples)
    await conn.executemany(
        """
        INSERT INTO alerts (device_id, session_id, start_seq, started_at, ended_at)
        VALUES ($1, $2, $3, $4, $5)
        ON CONFLICT (device_id, session_id, start_seq) DO UPDATE SET ended_at = excluded.ended_at
        """,
        [alert_row(device_id, session_id, alert) for alert in outcome.alerts],
    )
    await conn.execute(
        "UPDATE sessions SET rule_state = $3 WHERE device_id = $1 AND session_id = $2",
        device_id, session_id, state_to_json(outcome.state),
    )
    return outcome


def alert_row(device_id: str, session_id: UUID, alert: Alert) -> tuple:
    ended_at = None if alert.ended_at is None else to_datetime(alert.ended_at)
    return device_id, session_id, alert.start_seq, to_datetime(alert.started_at), ended_at
