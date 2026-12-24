from datetime import datetime, timedelta, timezone
from itertools import groupby

import asyncpg

from alerts import to_sample
from live import LiveState, age_s
from rules import State, advance

# At 1 Hz, 600 rows are 10 minutes. The 60 before them give the rules a running
# start. The limit keeps this fast for a session that has been going for hours.
RECENT_SAMPLES = """
    SELECT s.device_id, s.session_id, recent.*
    FROM sessions s
    CROSS JOIN LATERAL (
        SELECT seq, recorded_at, least(recorded_at, received_at) AS taken_at,
               heart_rate, motion_g
        FROM samples
        WHERE device_id = s.device_id AND session_id = s.session_id
        ORDER BY seq DESC
        LIMIT 660
    ) AS recent
    WHERE s.athlete_id = $1 AND recent.taken_at > $2
    ORDER BY s.device_id, s.session_id, recent.seq
"""

LATEST_ALERTS = """
    SELECT device_id, session_id, start_seq, started_at, ended_at
    FROM alerts JOIN sessions USING (device_id, session_id)
    WHERE athlete_id = $1
    ORDER BY started_at DESC
    LIMIT 10
"""


async def load_history(pool: asyncpg.Pool, live: LiveState, athlete_id: int) -> dict | None:
    """The last 10 minutes and 10 alerts of one athlete, or None if unknown."""
    now = datetime.now(timezone.utc)
    async with pool.acquire() as conn:
        if not await conn.fetchval("SELECT 1 FROM athletes WHERE athlete_id = $1", athlete_id):
            return None
        rows = await conn.fetch(RECENT_SAMPLES, athlete_id, now - timedelta(minutes=11))
        alerts = await conn.fetch(LATEST_ALERTS, athlete_id)

    points = []
    for _, group in groupby(rows, key=lambda row: (row["device_id"], row["session_id"])):
        session_rows = list(group)
        verdicts = advance(State(), [to_sample(row) for row in session_rows]).verdicts
        points += [
            (row["taken_at"], row["heart_rate"], verdicts[row["seq"]].quality == "good")
            for row in session_rows
            if row["taken_at"] > now - timedelta(minutes=10)
        ]
    points.sort(key=lambda point: point[0])

    # A spike must not become the maximum.
    trusted = [heart_rate for _, heart_rate, good in points if good]
    open_alert = live.open_alert(athlete_id)
    return {
        "points": [[age_s(taken_at, now), *rest] for taken_at, *rest in points],
        "min": min(trusted, default=None),
        "max": max(trusted, default=None),
        "average": round(sum(trusted) / len(trusted)) if trusted else None,
        "alerts": [
            {
                "started_s_ago": age_s(alert["started_at"], now),
                "lasted_s": duration_s(alert),
                # An alert can stay open because its device never came back.
                "current": open_alert
                == (alert["device_id"], alert["session_id"], alert["start_seq"]),
            }
            for alert in alerts
        ],
    }


def duration_s(alert: asyncpg.Record) -> float | None:
    if alert["ended_at"] is None:
        return None
    return round((alert["ended_at"] - alert["started_at"]).total_seconds())
