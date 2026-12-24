import asyncio
import os
import re
from collections.abc import Callable
from contextlib import asynccontextmanager, contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Annotated
from uuid import UUID

import asyncpg
from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import AwareDatetime, BaseModel, Field

from alerts import apply_rules, rebuild_totals
from history import load_history
from live import LiveState, Reading, SharedUpdates, load_live_state, to_message
from rules import MAX_HEART_RATE_BPM, ZONES_FROM_PERCENT

WEB_DIR = Path(__file__).parents[1] / "web"

PUSH_INTERVAL_S = 1
# Sent even when nothing changed, so a browser can tell a quiet server from a
# dead connection.
HEARTBEAT_S = 5
SEND_TIMEOUT_S = 5

# WebSocket close codes. The page stops at the first and reconnects after the second.
UNKNOWN_ATHLETE = 4404
TRY_AGAIN_LATER = 1013


# Every limit below matches a Postgres column type or a physical bound. Without
# them a bad value would fail inside Postgres as a 500, and the device would
# retry that batch forever.
class Sample(BaseModel):
    seq: int = Field(ge=0, le=2**63 - 1)
    recorded_at: AwareDatetime
    # Required but nullable: "no reading" must be stated, not implied by a missing key.
    heart_rate: Annotated[int, Field(ge=0, le=300)] | None
    motion_g: Annotated[float, Field(ge=0, le=100, allow_inf_nan=False)] | None


# OSError covers refused connections, DNS failures and timeouts. The others are
# Postgres shutting down, starting up, or dropping a connection mid-request.
DATABASE_UNAVAILABLE = (
    OSError,
    asyncpg.PostgresConnectionError,
    asyncpg.OperatorInterventionError,
)


@contextmanager
def unavailable_as_503():
    try:
        yield
    except DATABASE_UNAVAILABLE:
        raise HTTPException(503, "database unavailable, retry later")
    except asyncpg.InterfaceError as error:
        # If the connection dies mid-transaction, the rollback fails as well and
        # hides the real cause. Any other InterfaceError is a bug in our code.
        if isinstance(error.__context__, DATABASE_UNAVAILABLE):
            raise HTTPException(503, "database unavailable, retry later")
        raise


AthleteId = Annotated[int, Field(ge=1, le=2**31 - 1)]


class Batch(BaseModel):
    device_id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")
    session_id: UUID
    athlete_id: AthleteId
    simulated: bool
    samples: list[Sample] = Field(min_length=1, max_length=500)


@asynccontextmanager
async def lifespan(app: FastAPI):
    async with asyncpg.create_pool(
        os.environ["DATABASE_URL"], timeout=5, command_timeout=10
    ) as pool:
        app.state.pool = pool
        # Before the first request is accepted, so no upload can slip in between.
        app.state.live = await load_live_state(pool)
        app.state.updates = SharedUpdates(app.state.live)
        yield


app = FastAPI(title="athlete-live", lifespan=lifespan)


# FastAPI's default handler echoes the bad input. Echoing NaN is not valid JSON,
# so the 422 would turn into a 500 and the device would retry forever.
@app.exception_handler(RequestValidationError)
async def reject_invalid_batch(request: Request, error: RequestValidationError):
    problems = [{"loc": e["loc"], "msg": e["msg"]} for e in error.errors()]
    return JSONResponse({"detail": problems}, status_code=422)


@app.post("/ingest")
async def ingest(batch: Batch, request: Request):
    with unavailable_as_503():
        async with request.app.state.pool.acquire() as conn:
            # The transaction commits when this block exits, so the 200 below is
            # only ever sent for data that is already durable.
            async with conn.transaction():
                session = await claim_session(conn, batch)
                inserted = await insert_samples(conn, batch)
                if inserted:
                    outcome = await apply_rules(
                        conn, batch.device_id, batch.session_id, session["rule_state"], inserted
                    )
    if inserted:
        readings = [
            Reading(
                athlete_id=batch.athlete_id,
                name=session["name"],
                simulated=batch.simulated,
                device_id=batch.device_id,
                session_id=batch.session_id,
                verdict=outcome.verdicts[row["seq"]],
                **row,
            )
            for row in inserted
        ]
        request.app.state.live.add(readings, outcome.state.alert.active, outcome.state.totals)
    return {"inserted": len(inserted), "duplicates": len(batch.samples) - len(inserted)}


@app.get("/athletes/{athlete_id}/history")
async def history(athlete_id: AthleteId, request: Request):
    with unavailable_as_503():
        found = await load_history(request.app.state.pool, request.app.state.live, athlete_id)
    if found is None:
        raise HTTPException(404, f"unknown athlete_id {athlete_id}")
    return found


@app.get("/athlete/{athlete_id:path}")
async def athlete_page(athlete_id: str, request: Request):
    with unavailable_as_503():
        name = await athlete_name(request.app.state.pool, athlete_id)
    if name is None:
        return FileResponse(WEB_DIR / "not-found.html", status_code=404)
    # Otherwise a browser may show its copy for an athlete that no longer exists.
    return FileResponse(WEB_DIR / "athlete.html", headers={"Cache-Control": "no-cache"})


async def athlete_name(pool: asyncpg.Pool, athlete_id: str) -> str | None:
    """Takes any text from a URL. None if it is not a known athlete."""
    if not re.fullmatch("[0-9]{1,10}", athlete_id) or int(athlete_id) >= 2**31:
        return None
    return await pool.fetchval("SELECT name FROM athletes WHERE athlete_id = $1", int(athlete_id))


@app.websocket("/ws")
async def watch(ws: WebSocket):
    live: LiveState = ws.app.state.live
    await ws.accept()
    version = live.version
    snapshot = to_message("snapshot", live.changed_since(0, version))
    await send_updates(ws, snapshot, version, ws.app.state.updates.since)


@app.websocket("/ws/athletes/{athlete_id}")
async def watch_athlete(ws: WebSocket, athlete_id: str):
    live: LiveState = ws.app.state.live
    pool: asyncpg.Pool = ws.app.state.pool
    # Accepted first, because a browser cannot see why a handshake was refused.
    await ws.accept()
    try:
        with unavailable_as_503():
            name = await athlete_name(pool, athlete_id)
            if name is None:
                await ws.close(UNKNOWN_ATHLETE, "unknown athlete")
                return
            if session := live.session_without_totals(int(athlete_id)):
                state = await rebuild_totals(pool, *session)
                live.add_rebuilt_totals(int(athlete_id), session, state.totals)
    except HTTPException as error:
        await ws.close(TRY_AGAIN_LATER, error.detail)
        return

    def since(version: int, tick: int) -> tuple[int, str | None]:
        athletes = live.athlete_since(int(athlete_id), version)
        return live.version, to_message("changes", athletes) if athletes else None

    snapshot = to_message(
        "snapshot",
        live.athlete_since(int(athlete_id), 0),
        name=name,
        max_heart_rate=MAX_HEART_RATE_BPM,
        zones_from_percent=ZONES_FROM_PERCENT,
    )
    await send_updates(ws, snapshot, live.version, since)


async def send_updates(
    ws: WebSocket, message: str | None, version: int, since: Callable[[int, int], tuple[int, str | None]]
):
    """Viewers share the ticks, but each has its own loop, so a slow one delays nobody
    else. It skips to the newest values when it catches up."""
    loop = asyncio.get_running_loop()
    last_sent = loop.time()
    try:
        while True:
            if message is None and loop.time() - last_sent >= HEARTBEAT_S:
                message = to_message("changes", [])
            if message is not None:
                await asyncio.wait_for(ws.send_text(message), SEND_TIMEOUT_S)
                last_sent = loop.time()
            # Rounding skips a tick that is less than half an interval away. It would
            # repeat almost everything this viewer was just sent.
            next_tick = round(loop.time() / PUSH_INTERVAL_S) + 1
            await asyncio.sleep(next_tick * PUSH_INTERVAL_S - loop.time())
            version, message = since(version, round(loop.time() / PUSH_INTERVAL_S))
    except (WebSocketDisconnect, TimeoutError):
        # Closed, or too slow. Returning closes the socket and the page reconnects.
        return


async def claim_session(conn: asyncpg.Connection, batch: Batch) -> asyncpg.Record:
    """Creates the session if needed and locks it until the transaction ends."""
    try:
        await conn.execute(
            """
            INSERT INTO sessions (device_id, session_id, athlete_id, simulated)
            VALUES ($1, $2, $3, $4)
            ON CONFLICT DO NOTHING
            """,
            batch.device_id, batch.session_id, batch.athlete_id, batch.simulated,
        )
    except asyncpg.ForeignKeyViolationError:
        raise HTTPException(422, f"unknown athlete_id {batch.athlete_id}")

    session = await conn.fetchrow(
        """
        SELECT athlete_id, simulated, name, rule_state
        FROM sessions JOIN athletes USING (athlete_id)
        WHERE device_id = $1 AND session_id = $2
        FOR UPDATE OF sessions
        """,
        batch.device_id, batch.session_id,
    )
    if session["athlete_id"] != batch.athlete_id:
        raise HTTPException(409, "session already belongs to a different athlete")
    if session["simulated"] != batch.simulated:
        raise HTTPException(409, "session already has a different simulated flag")
    return session


async def insert_samples(conn: asyncpg.Connection, batch: Batch) -> list[asyncpg.Record]:
    return await conn.fetch(
        """
        INSERT INTO samples
            (device_id, session_id, received_at, seq, recorded_at, heart_rate, motion_g)
        SELECT $1, $2, $7, s.seq, s.recorded_at, s.heart_rate, s.motion_g
        FROM unnest($3::bigint[], $4::timestamptz[], $5::smallint[], $6::real[])
             AS s(seq, recorded_at, heart_rate, motion_g)
        ON CONFLICT DO NOTHING
        RETURNING seq, heart_rate, motion_g, recorded_at, received_at
        """,
        batch.device_id,
        batch.session_id,
        [s.seq for s in batch.samples],
        [s.recorded_at for s in batch.samples],
        [s.heart_rate for s in batch.samples],
        [s.motion_g for s in batch.samples],
        # Ages are computed with this clock. The database clock can disagree.
        datetime.now(timezone.utc),
    )


# Last, because "/" matches every path the routes above did not.
app.mount("/", StaticFiles(directory=WEB_DIR, html=True))
