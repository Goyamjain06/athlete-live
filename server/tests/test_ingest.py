import asyncio
import json
import subprocess
from datetime import datetime, timedelta, timezone

import pytest

pytestmark = pytest.mark.anyio

START = datetime(2026, 1, 1, 10, 0, tzinfo=timezone.utc)


def make_batch(seqs, **overrides):
    batch = {
        "device_id": "dev-1",
        "session_id": "11111111-1111-1111-1111-111111111111",
        "athlete_id": 1,
        "simulated": True,
        "samples": [
            {
                "seq": seq,
                "recorded_at": (START + timedelta(seconds=seq)).isoformat(),
                "heart_rate": 120,
                "motion_g": 1.0,
            }
            for seq in seqs
        ],
    }
    return batch | overrides


async def stored_seqs(db):
    return [r["seq"] for r in await db.fetch("SELECT seq FROM samples ORDER BY seq")]


async def test_retried_batch_is_stored_once(client, db):
    batch = make_batch(range(5))
    first = await client.post("/ingest", json=batch)
    retry = await client.post("/ingest", json=batch)

    assert first.json() == {"inserted": 5, "duplicates": 0}
    assert retry.status_code == 200
    assert retry.json() == {"inserted": 0, "duplicates": 5}
    assert await stored_seqs(db) == [0, 1, 2, 3, 4]


async def test_overlapping_batch_adds_only_new_samples(client, db):
    await client.post("/ingest", json=make_batch([0, 1, 2]))
    response = await client.post("/ingest", json=make_batch([1, 2, 3, 3]))

    assert response.json() == {"inserted": 1, "duplicates": 3}
    assert await stored_seqs(db) == [0, 1, 2, 3]


async def test_first_stored_value_wins(client, db):
    await client.post("/ingest", json=make_batch([0]))
    changed = make_batch([0])
    changed["samples"][0]["heart_rate"] = 180
    await client.post("/ingest", json=changed)

    assert await db.fetchval("SELECT heart_rate FROM samples") == 120


async def test_out_of_order_batches_are_all_kept(client, db):
    await client.post("/ingest", json=make_batch([5, 4, 3]))
    response = await client.post("/ingest", json=make_batch([0, 2, 1]))

    assert response.json() == {"inserted": 3, "duplicates": 0}
    rows = await db.fetch("SELECT seq, recorded_at FROM samples ORDER BY seq")
    assert [(r["seq"], r["recorded_at"]) for r in rows] == [
        (seq, START + timedelta(seconds=seq)) for seq in range(6)
    ]


async def test_same_seq_in_a_new_session_is_a_new_sample(client, db):
    await client.post("/ingest", json=make_batch([0]))
    other = make_batch([0], session_id="22222222-2222-2222-2222-222222222222")
    response = await client.post("/ingest", json=other)

    assert response.json() == {"inserted": 1, "duplicates": 0}
    assert await stored_seqs(db) == [0, 0]


@pytest.mark.parametrize("session_exists", [False, True])
async def test_same_batch_sent_twice_at_the_same_time(client, db, session_exists):
    if session_exists:
        await client.post("/ingest", json=make_batch([1000]))
    batch = make_batch(range(500))

    # Holding this lock stops both requests mid-transaction, which guarantees
    # they overlap instead of hoping that they do.
    async with db.transaction():
        await db.execute("LOCK TABLE samples IN SHARE MODE")
        requests = [
            asyncio.create_task(client.post("/ingest", json=batch)) for _ in range(2)
        ]
        async with asyncio.timeout(5):
            while await db.fetchval("SELECT count(*) FROM pg_locks WHERE NOT granted") < 2:
                await asyncio.sleep(0.01)
    responses = await asyncio.gather(*requests)

    assert [r.status_code for r in responses] == [200, 200]
    assert sorted(r.json()["inserted"] for r in responses) == [0, 500]
    assert await db.fetchval("SELECT count(*) FROM samples WHERE seq < 500") == 500


@pytest.mark.parametrize("field", ["heart_rate", "motion_g"])
async def test_missing_reading_is_stored_as_null(client, db, field):
    batch = make_batch([0])
    batch["samples"][0][field] = None

    assert (await client.post("/ingest", json=batch)).status_code == 200
    row = await db.fetchrow("SELECT heart_rate, motion_g FROM samples")
    assert [name for name, value in row.items() if value is None] == [field]


@pytest.mark.parametrize(
    "field, value",
    [
        ("heart_rate", 301),
        ("heart_rate", -1),
        ("motion_g", -0.1),
        ("motion_g", 1e39),
        ("motion_g", float("nan")),
        ("motion_g", float("inf")),
        ("seq", -1),
        ("seq", 2**63),
        ("recorded_at", "2026-01-01T10:00:00"),
    ],
)
async def test_invalid_sample_rejects_the_whole_batch(client, db, field, value):
    batch = make_batch([0, 1])
    batch["samples"][1][field] = value
    # json.dumps because httpx refuses to encode NaN, but a buggy device could send it.
    response = await client.post(
        "/ingest", content=json.dumps(batch), headers={"content-type": "application/json"}
    )

    assert response.status_code == 422
    assert field in response.text
    assert await stored_seqs(db) == []


async def test_unknown_athlete_is_rejected(client, db):
    response = await client.post("/ingest", json=make_batch([0], athlete_id=9999))

    assert response.status_code == 422
    assert response.json() == {"detail": "unknown athlete_id 9999"}
    assert await db.fetchval("SELECT count(*) FROM sessions") == 0


@pytest.mark.parametrize("change", [{"athlete_id": 2}, {"simulated": False}])
async def test_session_mismatch_is_rejected(client, db, change):
    await client.post("/ingest", json=make_batch([0]))
    response = await client.post("/ingest", json=make_batch([1], **change))

    assert response.status_code == 409
    assert await stored_seqs(db) == [0]


async def test_retry_after_server_crash_loses_and_duplicates_nothing(client, server, db):
    await client.post("/ingest", json=make_batch([0, 1, 2]))
    server.kill()
    server.start()
    response = await client.post("/ingest", json=make_batch([0, 1, 2, 3]))

    assert response.json() == {"inserted": 1, "duplicates": 3}
    assert await stored_seqs(db) == [0, 1, 2, 3]


async def test_database_outage_returns_503_then_recovers(client, db):
    await client.post("/ingest", json=make_batch([0]))
    batch = make_batch([1, 2])

    # The lock keeps this request inside its transaction when Postgres stops.
    await db.execute("BEGIN; LOCK TABLE samples IN SHARE MODE")
    in_flight = asyncio.create_task(client.post("/ingest", json=batch))
    async with asyncio.timeout(5):
        while not await db.fetchval("SELECT count(*) FROM pg_locks WHERE NOT granted"):
            await asyncio.sleep(0.01)

    try:
        await asyncio.to_thread(subprocess.run, ["docker", "compose", "stop", "db"], check=True)
        during_outage = await client.post("/ingest", json=batch)
    finally:
        await asyncio.to_thread(subprocess.run, ["docker", "compose", "start", "db"], check=True)

    for response in (await in_flight, during_outage):
        assert response.status_code == 503
        assert response.json() == {"detail": "database unavailable, retry later"}

    async with asyncio.timeout(20):
        while (retry := await client.post("/ingest", json=batch)).status_code == 503:
            await asyncio.sleep(0.1)
    assert retry.status_code == 200
    assert retry.json() == {"inserted": 2, "duplicates": 0}
