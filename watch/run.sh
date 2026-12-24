#!/bin/sh
# Ctrl+C stops the script. The C++ client then uploads what is left and exits.
cd "$(dirname "$0")" || exit 1
export SOURCE=stdin DEVICE_ID=noise-watch ATHLETE_ID=100
export QUEUE_PATH="${QUEUE_PATH:-queue.db}"
.venv/bin/python heart_rate.py | ../device/build/device
