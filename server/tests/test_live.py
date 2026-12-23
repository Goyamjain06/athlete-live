import asyncio
import json
import socket
import time
from contextlib import asynccontextmanager

import pytest
from websockets.asyncio.client import connect

from batches import ago, batch_from

pytestmark = pytest.mark.anyio


@asynccontextmanager
async def viewer(server):
    async with connect(server.url.replace("http", "ws") + "/ws", max_size=None) as ws:
        yield ws


async def receive(ws):
    return json.loads(await asyncio.wait_for(ws.recv(), 8))


async def snapshot(server):
    async with viewer(server) as ws:
        message = await receive(ws)
    assert message["type"] == "snapshot"
    return {a["athlete_id"]: a for a in message["athletes"]}


async def upload(client, *args, **kwargs):
    response = await client.post("/ingest", json=batch_from(*args, **kwargs))
    assert response.status_code == 200


async def test_snapshot_first_then_only_changes_once_per_second(empty_server, client):
    await upload(client, 1, [0], ago(0))
    await upload(client, 2, [0], ago(0))
    async with viewer(empty_server) as ws:
        first = await receive(ws)
        assert first["type"] == "snapshot"
        assert [a["athlete_id"] for a in first["athletes"]] == [1, 2]

        for seq in range(1, 21):
            await upload(client, 2, [seq], ago(0), heart_rate=100 + seq)
        started = time.monotonic()
        change = await receive(ws)
        assert change["type"] == "changes"
        assert [(a["athlete_id"], a["heart_rate"]) for a in change["athletes"]] == [(2, 120)]

        await upload(client, 2, [21], ago(0), heart_rate=99)
        assert (await receive(ws))["athletes"][0]["heart_rate"] == 99
        assert time.monotonic() - started >= 0.9


async def test_quiet_server_sends_an_empty_heartbeat(empty_server, client):
    await upload(client, 1, [0], ago(0))
    async with viewer(empty_server) as ws:
        await receive(ws)
        assert await receive(ws) == {"type": "changes", "athletes": []}


@pytest.mark.parametrize("clock_error_s", [0, -3600])
async def test_late_upload_is_saved_but_not_shown(empty_server, client, db, clock_error_s):
    await upload(client, 1, [10], ago(5 + clock_error_s), heart_rate=150)
    await upload(client, 1, [3, 4], ago(12 + clock_error_s), heart_rate=90)

    assert (await snapshot(empty_server))[1]["heart_rate"] == 150
    assert await db.fetchval("SELECT count(*) FROM samples") == 3


async def test_late_upload_from_an_older_session_is_not_shown(empty_server, client):
    await upload(client, 1, [0], ago(1), heart_rate=150, session=2)
    await upload(client, 1, [500], ago(60), heart_rate=90, session=1)

    assert (await snapshot(empty_server))[1]["heart_rate"] == 150


async def test_live_state_survives_a_server_restart(empty_server, client):
    await upload(client, 1, [500], ago(60), heart_rate=90, session=1)
    await upload(client, 1, [0, 1], ago(2), heart_rate=150, session=2)
    await upload(client, 2, [0], ago(30), heart_rate=None, simulated=False)
    before = await snapshot(empty_server)
    empty_server.kill()
    empty_server.start()
    after = await snapshot(empty_server)

    for athlete in (*before.values(), *after.values()):
        athlete["age_s"] = round(athlete["age_s"], -1)
    assert after == before
    assert after[1]["heart_rate"] == 150


async def test_old_reading_arrives_with_its_real_age(empty_server, client):
    await upload(client, 1, [0], ago(60))
    assert 60 <= (await snapshot(empty_server))[1]["age_s"] < 62


async def test_reading_from_a_fast_clock_still_ages(empty_server, client):
    await upload(client, 1, [0], ago(-3600))
    assert (await snapshot(empty_server))[1]["age_s"] < 1
    await asyncio.sleep(1.5)
    assert 1.5 <= (await snapshot(empty_server))[1]["age_s"] < 3


async def test_slow_viewer_delays_nobody_and_is_dropped(empty_server, client, db):
    # Enough athletes that one snapshot overflows the socket buffers.
    await db.execute(
        "INSERT INTO athletes SELECT n, repeat('x', 1000) FROM generate_series(1001, 6000) n"
    )
    await db.execute(
        "INSERT INTO sessions SELECT 'bulk-' || athlete_id, gen_random_uuid(), athlete_id, true "
        "FROM athletes WHERE athlete_id > 1000"
    )
    await db.execute(
        "INSERT INTO samples SELECT device_id, session_id, 0, now(), now(), 100, 1 FROM sessions"
    )
    empty_server.kill()
    empty_server.start()

    with socket.socket() as slow:
        slow.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
        slow.connect(("127.0.0.1", empty_server.port))
        slow.sendall(
            b"GET /ws HTTP/1.1\r\nHost: x\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
            b"Sec-WebSocket-Version: 13\r\nSec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\r\n\r\n"
        )
        # From here on it never reads.

        async with viewer(empty_server) as healthy:
            assert len((await receive(healthy))["athletes"]) == 5000
            for seq in range(8):
                started = time.monotonic()
                await upload(client, 1, [seq], ago(0), heart_rate=100 + seq)
                assert time.monotonic() - started < 0.5
                assert (await receive(healthy))["athletes"][0]["heart_rate"] == 100 + seq
                assert time.monotonic() - started < 2

        # Only a dropped connection ever reaches end of file.
        slow.settimeout(3)
        while await asyncio.to_thread(slow.recv, 1 << 20):
            pass
