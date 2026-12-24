"""Stands in for bleak, so the tests need neither a watch nor Bluetooth.

FAKE_WATCH is a list of steps: "0676" sends that value, a number waits that many
seconds, "drop" disconnects. After the last step the watch is never found again.
"""

import asyncio
import json
import os

from bleak.exc import BleakError

steps = json.loads(os.environ["FAKE_WATCH"])


class BleakScanner:
    @staticmethod
    async def find_device_by_name(name, timeout):
        return name if steps else None


class BleakClient:
    # No write method: a script that tried to write would fail the tests.
    def __init__(self, device, disconnected_callback, services):
        assert services == ["0000180d-0000-1000-8000-00805f9b34fb"]
        self.disconnected = disconnected_callback

    async def __aenter__(self):
        if steps[0] == "refuse":
            steps.pop(0)
            raise BleakError("refused")
        return self

    async def __aexit__(self, *error):
        pass

    async def start_notify(self, characteristic, callback):
        assert characteristic == "00002a37-0000-1000-8000-00805f9b34fb"
        self.playing = asyncio.create_task(self.play(callback))

    async def play(self, callback):
        while steps:
            step = steps.pop(0)
            if step == "drop":
                break
            if isinstance(step, str):
                callback(characteristic, bytearray.fromhex(step))
            else:
                await asyncio.sleep(step)
        self.disconnected(self)


characteristic = object()
