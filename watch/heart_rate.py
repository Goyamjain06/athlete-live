"""Prints one line per reading of a Bluetooth heart rate watch: "<unix ms> <bpm>".

A "-" instead of the bpm means no reading. Read by the C++ client with SOURCE=stdin.
"""

import asyncio
import os
import sys
import time

from bleak import BleakClient, BleakScanner
from bleak.exc import BleakError

HEART_RATE_SERVICE = "0000180d-0000-1000-8000-00805f9b34fb"
HEART_RATE_MEASUREMENT = "00002a37-0000-1000-8000-00805f9b34fb"
# The watch really advertises a small L here, not a capital i.
WATCH_NAME = os.environ.get("WATCH_NAME", "Noise lcon 2")
SILENT_AFTER_S = 2.5
MAX_BACKOFF_S = 30


def log(message):
    print(f"watch: {message}", file=sys.stderr, flush=True)


def parse_measurement(data):
    """Returns the bpm of a 2A37 value, or None if it holds no usable reading."""
    if not data:
        return None
    flags = data[0]
    size = 2 if flags & 0x01 else 1
    contact_supported = flags & 0x04
    contact_detected = flags & 0x02
    if len(data) < 1 + size or (contact_supported and not contact_detected):
        return None
    return int.from_bytes(data[1 : 1 + size], "little") or None


def backoff(failures):
    return min(MAX_BACKOFF_S, 2 ** min(failures, 5))


async def listen(readings):
    """Queues (arrival time, bpm) until the watch disconnects."""
    watch = await BleakScanner.find_device_by_name(WATCH_NAME, timeout=10)
    if watch is None:
        raise BleakError(f"{WATCH_NAME} not found")
    disconnected = asyncio.Event()

    def received(_, data):
        readings.put_nowait((time.time(), parse_measurement(data)))

    async with BleakClient(
        watch, lambda _: disconnected.set(), services=[HEART_RATE_SERVICE]
    ) as client:
        await client.start_notify(HEART_RATE_MEASUREMENT, received)
        log("connected")
        await disconnected.wait()


async def stay_connected(readings):
    failures = 0
    while True:
        try:
            await listen(readings)
            failures = 0
            reason = "disconnected"
        except (BleakError, TimeoutError) as error:
            reason = str(error) or "timed out"
        wait = backoff(failures)
        failures += 1
        log(f"{reason}, next try in {wait} s")
        await asyncio.sleep(wait)


async def write_samples(readings):
    wait = SILENT_AFTER_S
    while True:
        try:
            arrived, bpm = await asyncio.wait_for(readings.get(), wait)
            wait = SILENT_AFTER_S
        except TimeoutError:
            arrived, bpm = time.time(), None
            wait = 1
        # Without the flush, a pipe holds back minutes of readings.
        print(int(arrived * 1000), bpm or "-", flush=True)


async def main():
    readings = asyncio.Queue()
    async with asyncio.TaskGroup() as tasks:
        tasks.create_task(stay_connected(readings))
        tasks.create_task(write_samples(readings))


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except* KeyboardInterrupt:
        log("stopped")
    except* BrokenPipeError:
        log("the device client is gone, stopping")
        # Python flushes stdout once more on exit, which would fail again.
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
