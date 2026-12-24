import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import asyncpg
import httpx
import pytest

ROOT = Path(__file__).parents[2]
# The same variable as in docker-compose.yml.
DB_PORT = os.environ.get("DB_PORT", "5432")
ADMIN_URL = f"postgresql://athlete:local-dev-only@127.0.0.1:{DB_PORT}/athlete_live"
TEST_URL = f"{ADMIN_URL}_test"


class ServerProcess:
    """A real uvicorn process, so tests can kill it the way a crash would."""

    def __init__(self):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            self.port = s.getsockname()[1]
        self.url = f"http://127.0.0.1:{self.port}"

    def start(self):
        self.process = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "app:app", "--port", str(self.port)],
            cwd=ROOT / "server",
            env={**os.environ, "DATABASE_URL": TEST_URL},
        )
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            try:
                httpx.get(self.url)
                return
            except httpx.ConnectError:
                time.sleep(0.05)
        self.kill()
        raise RuntimeError("server did not start within 10 seconds")

    def kill(self):
        self.process.kill()
        self.process.wait()


@pytest.fixture(scope="session")
def anyio_backend():
    return "asyncio"


@pytest.fixture(scope="session")
async def test_database(anyio_backend):
    admin = await asyncpg.connect(ADMIN_URL)
    await admin.execute("DROP DATABASE IF EXISTS athlete_live_test WITH (FORCE)")
    await admin.execute("CREATE DATABASE athlete_live_test")
    await admin.close()

    conn = await asyncpg.connect(TEST_URL)
    for script in sorted((ROOT / "db").glob("*.sql")):
        await conn.execute(script.read_text())
    await conn.close()


@pytest.fixture(scope="session")
def server(test_database):
    process = ServerProcess()
    process.start()
    yield process
    process.kill()


@pytest.fixture
async def db(test_database):
    conn = await asyncpg.connect(TEST_URL)
    await conn.execute("TRUNCATE sessions, samples, alerts")
    await conn.execute("DELETE FROM athletes WHERE athlete_id > 12")
    yield conn
    await conn.close()


@pytest.fixture
async def client(server, db):
    async with httpx.AsyncClient(base_url=server.url, timeout=10) as http:
        yield http


@pytest.fixture
async def empty_server(server, db):
    """Restarted after the tables were cleared, so its live state is empty too."""
    server.kill()
    server.start()
    return server
