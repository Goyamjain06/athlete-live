import asyncio
import json
import random
from datetime import timedelta

import pytest
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed

from batches import ago, recording
from test_alerts import post, saved_alerts
from test_live import receive, snapshot

pytestmark = pytest.mark.anyio

# Every zone, a spike, a lost signal and an alert.
HEART_RATES = [90] * 10 + [105] * 10 + [118] * 20 + [140] * 20 + [165] * 10 + [230] + [165] * 9 + [None] * 10 + (
    [185] * 40 + [160] * 30
)


def athlete_viewer(server, athlete_id):
    return connect(f"{server.url.replace('http', 'ws')}/ws/athletes/{athlete_id}")


async def session_of(server, athlete_id):
    async with athlete_viewer(server, athlete_id) as ws:
        return (await receive(ws))["athletes"][0]["session"]


async def saved_state(db):
    return json.loads(await db.fetchval("SELECT rule_state FROM sessions"))


async def forget_totals(db):
    """What the server saved before totals existed."""
    await db.execute("UPDATE sessions SET rule_state = rule_state - 'totals'")


async def test_athlete_viewer_gets_only_that_athlete(empty_server, client):
    await post(client, recording(1, ago(10), [120] * 10))
    await post(client, recording(2, ago(10), [100] * 10))
    async with athlete_viewer(empty_server, 1) as ws:
        first = await receive(ws)
        assert (first["type"], first["name"]) == ("snapshot", "Demo Athlete 01")
        assert (first["max_heart_rate"], first["zones_from_percent"]) == (190, [50, 60, 70, 80, 90])
        assert [a["athlete_id"] for a in first["athletes"]] == [1]
        session = first["athletes"][0]["session"]
        assert (session["low"], session["high"]) == (120, 120)
        assert (session["below_s"], session["zones_s"]) == (0, [0, 9, 0, 0, 0])
        assert session["started_s_ago"] == pytest.approx(10, abs=1)

        await post(client, recording(2, ago(0), [101], first_seq=10))
        await post(client, recording(1, ago(0), [122], first_seq=10))
        change = (await receive(ws))["athletes"]
        assert [(a["athlete_id"], a["heart_rate"]) for a in change] == [(1, 122)]
        assert change[0]["session"]["high"] == 122

        # Only athlete 2 uploads, so this viewer gets nothing but the heartbeat.
        await post(client, recording(2, ago(0), [102], first_seq=11))
        assert await receive(ws) == {"type": "changes", "athletes": []}


async def test_board_messages_do_not_grow_by_the_totals(empty_server, client):
    await post(client, recording(1, ago(1), [120]))
    assert "session" not in (await snapshot(empty_server))[1]


async def test_known_athlete_without_data_gets_an_empty_snapshot(empty_server):
    async with athlete_viewer(empty_server, 2) as ws:
        message = await receive(ws)
    assert (message["name"], message["athletes"]) == ("Demo Athlete 02", [])


@pytest.mark.parametrize("athlete_id", ["9999", "abc", "0", str(2**31), "9" * 50])
async def test_unknown_athlete_is_a_404_page_and_a_clear_close_code(
    empty_server, client, athlete_id
):
    page = await client.get(f"/athlete/{athlete_id}")
    assert page.status_code == 404
    assert "No such athlete" in page.text
    async with athlete_viewer(empty_server, athlete_id) as ws:
        with pytest.raises(ConnectionClosed):
            await receive(ws)
        assert (ws.close_code, ws.close_reason) == (4404, "unknown athlete")


async def test_retried_batch_does_not_change_the_totals(empty_server, client, db):
    batch = recording(1, ago(160), HEART_RATES)
    await post(client, batch)
    before = await saved_state(db)
    assert before["totals"]["zones_s"][1] == 20

    await asyncio.gather(*[post(client, batch) for _ in range(5)])
    # One the device sends again together with new samples.
    overlapping = recording(1, ago(160), HEART_RATES)
    overlapping["samples"] = overlapping["samples"][-20:]
    await post(client, overlapping)
    assert await saved_state(db) == before


async def test_late_batches_give_the_same_totals_as_arrival_in_order(empty_server, client, db):
    start = ago(160)
    parts = [
        recording(1, start + timedelta(seconds=i), HEART_RATES[i : i + 16], first_seq=i)
        for i in range(0, len(HEART_RATES), 16)
    ]
    for part in parts:
        await post(client, part)
    in_order = await saved_state(db)
    shown_in_order = await session_of(empty_server, 1)
    assert min(in_order["totals"]["zones_s"]) > 0

    await db.execute("TRUNCATE sessions, samples, alerts")
    empty_server.kill()
    empty_server.start()
    random.Random(3).shuffle(parts)
    for part in parts:
        await post(client, part)
    assert await saved_state(db) == in_order

    shown = await session_of(empty_server, 1)
    for key in ("low", "high", "below_s", "zones_s"):
        assert shown[key] == shown_in_order[key]


async def test_next_upload_rebuilds_totals_missing_from_an_old_state(empty_server, client, db):
    start = ago(160)
    await post(client, recording(1, start, HEART_RATES[:100]))
    await post(client, recording(1, start + timedelta(seconds=100), HEART_RATES[100:], first_seq=100))
    expected, alerts = await saved_state(db), await saved_alerts(db)

    await db.execute("TRUNCATE sessions, samples, alerts")
    await post(client, recording(1, start, HEART_RATES[:100]))
    await forget_totals(db)
    empty_server.kill()
    empty_server.start()
    await post(client, recording(1, start + timedelta(seconds=100), HEART_RATES[100:], first_seq=100))
    assert await saved_state(db) == expected
    assert await saved_alerts(db) == alerts


async def test_opening_the_page_rebuilds_totals_missing_from_an_old_state(empty_server, client, db):
    await post(client, recording(1, ago(130), HEART_RATES[:130]))
    expected, alerts = await saved_state(db), await saved_alerts(db)
    await forget_totals(db)
    empty_server.kill()
    empty_server.start()
    # An old state still knows its alert.
    assert (await snapshot(empty_server))[1]["alert_age_s"] is not None

    sessions = await asyncio.gather(*[session_of(empty_server, 1) for _ in range(5)])
    assert {s["high"] for s in sessions} == {185}
    assert await saved_state(db) == expected
    assert await saved_alerts(db) == alerts


async def test_new_session_starts_new_totals(empty_server, client):
    await post(client, recording(1, ago(100), [160] * 50, session=1))
    await post(client, recording(1, ago(5), [120] * 5, session=2))
    # Late data of the old session must not bring its totals back.
    await post(client, recording(1, ago(50), [165] * 10, session=1, first_seq=50))
    session = await session_of(empty_server, 1)
    assert (session["low"], session["high"], session["zones_s"]) == (120, 120, [0, 4, 0, 0, 0])
    assert session["started_s_ago"] == pytest.approx(5, abs=1)
