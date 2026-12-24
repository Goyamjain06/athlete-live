#!/bin/sh
# Adds the athlete that run.sh uploads for. Safe to run twice.
cd "$(dirname "$0")/.." || exit 1
docker compose exec -T db psql -U athlete -d athlete_live -c \
    "INSERT INTO athletes (athlete_id, name) VALUES (100, 'Noise watch') ON CONFLICT DO NOTHING"
