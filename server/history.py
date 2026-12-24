from datetime import datetime, timedelta, timezone

import asyncpg

from live import age_s

# At 1 Hz, 600 rows are 10 minutes. The limit keeps this fast for a session that
# has been running for hours.
LAST_TEN_MINUTES = """
    SELECT recent.taken_at, recent.heart_rate
    FROM sessions s
    CROSS JOIN LATERAL (
        SELECT least(recorded_at, received_at) AS taken_at, heart_rate
        FROM samples
        WHERE device_id = s.device_id AND session_id = s.session_id
        ORDER BY seq DESC
        LIMIT 600
    ) AS recent
    WHERE s.athlete_id = $1 AND recent.taken_at > $2
    ORDER BY recent.taken_at
"""


async def load_history(pool: asyncpg.Pool, athlete_id: int) -> dict | None:
    """The last 10 minutes of one athlete, or None if there is no such athlete."""
    now = datetime.now(timezone.utc)
    async with pool.acquire() as conn:
        if not await conn.fetchval("SELECT 1 FROM athletes WHERE athlete_id = $1", athlete_id):
            return None
        rows = await conn.fetch(LAST_TEN_MINUTES, athlete_id, now - timedelta(minutes=10))

    measured = [row["heart_rate"] for row in rows if row["heart_rate"] is not None]
    return {
        "points": [[age_s(row["taken_at"], now), row["heart_rate"]] for row in rows],
        "min": min(measured, default=None),
        "max": max(measured, default=None),
        "average": round(sum(measured) / len(measured)) if measured else None,
    }
