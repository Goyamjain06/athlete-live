import asyncio
import random
from datetime import timedelta

import pytest

from batches import ago, recording
from test_live import receive, snapshot, viewer

pytestmark = pytest.mark.anyio


async def post(client, batch):
    response = await client.post("/ingest", json=batch)
    assert response.status_code == 200


async def saved_alerts(db):
    """(start_seq, seconds the alert lasted or None while open)"""
    rows = await db.fetch(
        "SELECT start_seq, extract(epoch FROM ended_at - started_at)::int AS lasted "
        "FROM alerts ORDER BY start_seq"
    )
    return [tuple(row) for row in rows]


async def test_alert_is_saved_with_start_and_end(empty_server, client, db):
    start = ago(70)
    await post(client, recording(1, start, [160] * 5 + [190] * 40))
    assert await saved_alerts(db) == [(5, None)]
    shown = (await snapshot(empty_server))[1]
    assert shown["alert_age_s"] == pytest.approx(65, abs=1)

    await post(client, recording(1, start + timedelta(seconds=45), [165] * 20, first_seq=45))
    assert await saved_alerts(db) == [(5, 40)]
    assert await db.fetchval("SELECT started_at FROM alerts") == start + timedelta(seconds=5)
    assert (await snapshot(empty_server))[1]["alert_age_s"] is None


async def test_retried_batch_never_creates_a_second_alert(empty_server, client, db):
    batch = recording(1, ago(60), [190] * 40 + [160] * 20)
    await asyncio.gather(*[post(client, batch) for _ in range(5)])
    await post(client, batch)
    assert await saved_alerts(db) == [(0, 40)]


async def test_restart_during_an_alert_continues_the_same_alert(empty_server, client, db):
    start = ago(60)
    await post(client, recording(1, start, [190] * 40))
    empty_server.kill()
    empty_server.start()
    assert (await snapshot(empty_server))[1]["alert_age_s"] is not None

    await post(client, recording(1, start + timedelta(seconds=40), [160] * 20, first_seq=40))
    assert await saved_alerts(db) == [(0, 40)]


async def test_restart_keeps_the_timer_before_an_alert(empty_server, client, db):
    start = ago(40)
    await post(client, recording(1, start, [190] * 20))
    empty_server.kill()
    empty_server.start()
    await post(client, recording(1, start + timedelta(seconds=20), [190] * 11, first_seq=20))
    assert await saved_alerts(db) == [(0, None)]


async def test_late_batch_adds_a_past_alert_but_not_a_current_one(empty_server, client, db):
    start = ago(200)
    await post(client, recording(1, start + timedelta(seconds=150), [120] * 50, first_seq=150))
    assert await saved_alerts(db) == []
    await post(client, recording(1, start, [190] * 60 + [160] * 60))

    assert await saved_alerts(db) == [(0, 60)]
    assert (await snapshot(empty_server))[1]["alert_age_s"] is None
    history = (await client.get("/athletes/1/history")).json()
    assert [(a["lasted_s"], a["current"]) for a in history["alerts"]] == [(60, False)]


async def test_late_batch_that_moves_the_start_replaces_the_alert(empty_server, client, db):
    start = ago(60)
    await post(client, recording(1, start + timedelta(seconds=10), [190] * 40, first_seq=10))
    assert await saved_alerts(db) == [(10, None)]
    await post(client, recording(1, start, [190] * 10))
    assert await saved_alerts(db) == [(0, None)]


async def test_open_alert_of_an_older_session_is_not_current(empty_server, client, db):
    await post(client, recording(1, ago(5), [120] * 5, session=2))
    await post(client, recording(1, ago(300), [190] * 40, session=1))

    assert await saved_alerts(db) == [(0, None)]
    assert (await snapshot(empty_server))[1]["alert_age_s"] is None
    history = (await client.get("/athletes/1/history")).json()
    assert [(a["lasted_s"], a["current"]) for a in history["alerts"]] == [(None, False)]


async def test_arrival_order_does_not_change_the_alerts(empty_server, client, db):
    start = ago(400)
    levels = [160] * 30 + [190] * 50 + [162] * 40 + [185] * 60 + [158] * 40
    parts = [
        recording(1, start + timedelta(seconds=i), levels[i : i + 20], first_seq=i)
        for i in range(0, len(levels), 20)
    ]
    random.Random(1).shuffle(parts)
    for part in parts:
        await post(client, part)
    assert await saved_alerts(db) == [(30, 50), (120, 60)]


async def test_viewer_is_told_about_quality_and_its_reason(empty_server, client):
    await post(client, recording(1, ago(3), [120, 121, 190]))
    async with viewer(empty_server) as ws:
        athlete = (await receive(ws))["athletes"][0]
    assert (athlete["heart_rate"], athlete["quality"], athlete["reason"]) == (
        190, "poor", "Sudden jump"
    )
    assert [good for *_, good in athlete["trace"]] == [True, True, False]


async def test_history_statistics_ignore_poor_readings(empty_server, client):
    await post(client, recording(1, ago(10), [120, 122, 220, 121, None, 121]))
    history = (await client.get("/athletes/1/history")).json()
    assert (history["min"], history["max"], history["average"]) == (120, 122, 121)
    assert len(history["points"]) == 6
