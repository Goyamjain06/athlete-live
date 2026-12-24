"""The real server, with a CPU timer around each step of a viewer update."""

import asyncio.selector_events
import json
import os
import sys
import threading
import time
from types import SimpleNamespace

sys.path.insert(0, "/srv/server")

import starlette.websockets
import uvicorn
from uvicorn.protocols.websockets.websockets_sansio_impl import WebSocketsSansIOProtocol
from websockets.extensions.permessage_deflate import PerMessageDeflate
from websockets.server import ServerProtocol

from live import LiveState

cpu_s = {}
calls = {}


def timed(name, function):
    cpu_s[name] = 0.0
    calls[name] = 0

    def wrapper(*args, **kwargs):
        started = time.thread_time()
        try:
            return function(*args, **kwargs)
        finally:
            cpu_s[name] += time.thread_time() - started
            calls[name] += 1

    return wrapper


class TimedTransport:
    def __init__(self, transport):
        self._transport = transport
        self.write = timed_write(transport)

    def __getattr__(self, name):
        return getattr(self._transport, name)


def timed_write(transport):
    def write(data):
        started = time.thread_time()
        transport.write(data)
        cpu_s["send"] += time.thread_time() - started
        calls["send"] += 1

    return write


cpu_s["send"], calls["send"] = 0.0, 0
LiveState.changed_since = timed("build", LiveState.changed_since)
starlette.websockets.json = SimpleNamespace(
    dumps=timed("serialise", json.dumps), loads=json.loads
)
PerMessageDeflate.encode = timed("compress", PerMessageDeflate.encode)
# Includes compress.
ServerProtocol.send_text = timed("frame_and_compress", ServerProtocol.send_text)
# What did not fit into the socket buffer at once.
transport_class = asyncio.selector_events._SelectorSocketTransport
transport_class._write_sendmsg = timed("send_rest", transport_class._write_sendmsg)

connection_made = WebSocketsSansIOProtocol.connection_made
WebSocketsSansIOProtocol.connection_made = lambda self, transport: connection_made(
    self, TimedTransport(transport)
)


def report():
    while True:
        time.sleep(1)
        line = {"cpu_s": cpu_s, "calls": calls, "process": time.process_time(), "at": time.monotonic()}
        print("PROFILE", json.dumps(line), flush=True)


threading.Thread(target=report, daemon=True).start()
uvicorn.run(
    "app:app",
    host="0.0.0.0",
    port=8000,
    # Only uvicorn's command line reads this variable by itself.
    ws_per_message_deflate=os.environ["UVICORN_WS_PER_MESSAGE_DEFLATE"] == "true",
)
