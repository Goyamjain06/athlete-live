# athlete-live

A coach watches the live heart rate of many athletes on one screen and sees at once who
needs attention and whose sensor cannot be trusted.

**[Open the demo](https://goyamjain06.github.io/athlete-live/)**. It is a replay: 10 minutes of
recorded simulated data, played in a loop in your browser. No server runs behind it.

All results and screenshots here use simulated devices. A real Bluetooth watch also works,
see below. This is not a medical device.

- 5 minutes offline plus `kill -9`: 387 of 387 samples stored, 0 duplicates
- 1,000 simulated athletes at 1 Hz on one laptop: p95 upload 20.8 ms, 0 errors

![The board with twelve simulated athletes, one of them in an alert](docs/screenshots/board-laptop.png)

<img src="docs/screenshots/athlete-phone-alert.png" width="300" alt="The page of one athlete on a phone, during an alert">

## Run it

You need Docker with Compose 2.24 or newer. The first start builds the images, which
takes a few minutes.

```
docker compose --profile demo up --build
```

Then open http://127.0.0.1:8000. Click a row for the last 10 minutes and a link to that
athlete's own page. Athlete 11 has a real alert every few minutes, and athlete 10 has a
sensor spike that must not cause one.

If port 8000 or 5432 is taken, set `SERVER_PORT` or `DB_PORT` first. Stop with Ctrl+C;
`docker compose --profile demo down -v` also deletes the data.

## Use a real watch

Tested on a Mac with one watch, a Noise ColorFit Icon 2, which has the standard Bluetooth
heart rate service. Docker on a Mac cannot use Bluetooth, so this part runs outside it. It
needs the tools listed under Tests. Set it up once, while the server is running:

```
make -C device build/device
python3 -m venv watch/.venv
watch/.venv/bin/pip install -r watch/requirements.txt
watch/add_athlete.sh
```

Then start it, and allow Bluetooth for your terminal when macOS asks:

```
watch/run.sh
```

A Python script reads the watch and pipes one line per reading to the same C++ client,
which queues and uploads it as usual. Ctrl+C stops both. For another watch, set
`WATCH_NAME` to the name it advertises.

## The replay demo

`demo/` turns the same pages into a static site for GitHub Pages. A small script answers
the pages' WebSocket and history requests from `demo/recording.json`, so the pages
themselves are not changed. The recording was judged by the server's own rules, and was
picked so that its end leads back into its start. To try it locally:

```
python3 demo/build.py
python3 -m http.server 8080 --bind 127.0.0.1 --directory demo/build
```

Then open http://127.0.0.1:8080/athlete-live/.

## How it works

```mermaid
flowchart LR
  subgraph device["Device, C++17"]
    sensor[Simulated sensor, 1 Hz] --> queue[(SQLite queue)]
    queue --> uploader[Uploader, libcurl]
  end
  subgraph server["Server, one FastAPI process"]
    ingest[POST /ingest] --> rules[Rules: signal, alerts, totals]
    live[Live state in memory]
  end
  uploader -- "batches, retried until confirmed" --> ingest
  rules -- "one transaction" --> db[(Postgres)]
  rules -- "after the commit" --> live
  live -- "WebSocket, once a second" --> pages[Board and athlete page, plain JS]
  db -- "last 10 minutes" --> pages
```

- `device/` samples, stores and uploads. `server/` checks, judges, saves and publishes.
  `web/` is plain JS, CSS and canvas, with no framework and no build step.
- `server/rules.py` holds every threshold and all rules as pure functions.

## The three hardest problems

**1. Losing nothing and counting nothing twice.** The device writes each sample to
SQLite before sending it and deletes it only after the server answers 200. The server
answers 200 only after the commit. A lost answer means the batch is sent again, so every
sample has a key of device, session and sequence number, and Postgres ignores a second
copy. The sequence number is saved with the sample, so `kill -9` cannot reuse one.

**2. Readings and alerts you can trust.** The server marks a reading as poor on a sudden
jump, high motion or a flat signal, and as lost after 5 seconds without a heart rate.
Only good readings can start or end an alert. The state of the rules is saved in the same
transaction as the samples, so a retry or a restart cannot create a second alert. Late
data replays the session, so the result does not depend on the order of arrival.

**3. A slow p95 whose cause was not the obvious one.** With 1,000 athletes, half of the
uploads took under 3 ms but the slowest 5% took over 70 ms. The first guess
was compression. Profiling showed that almost 90% of the cost per viewer was building the
same message again for each of the 20 viewers, which blocked uploads on the only thread.
Now each update is built once per second and shared. A viewer that fell behind still gets
its own.

## Results

Measured on one Apple M4 laptop with 16 GB, on battery. Docker had 10 CPUs and 7.8 GB.
Client and server share that laptop, so there is no real network in these numbers. All
athletes are simulated at 1 Hz, with 20 dashboard viewers and 5 minutes measured after 1
minute of warm-up. Each level ran once.

Limits set before the first run: no errors, no missing rows, upload p95 under 1 second,
upload to viewer p95 under 2 seconds.

| Athletes | Upload p50 | p95 | p99 | Max | Upload to viewer p95 | Rows expected / stored | Errors | Server CPU, of one core | Server memory | Result |
|---|---|---|---|---|---|---|---|---|---|---|
| 100 | 4.6 ms | 9.4 ms | 12.2 ms | 55.4 ms | 984 ms | 36,000 / 36,000 | 0 | 18% | 49 MB | pass |
| 500 | 2.4 ms | 6.0 ms | 15.7 ms | 40.9 ms | 989 ms | 180,000 / 180,000 | 0 | 34% | 65 MB | pass |
| 1,000 | 2.1 ms | 20.8 ms | 62.0 ms | 501.1 ms | 977 ms | 360,000 / 360,000 | 0 | 54% | 87 MB | pass |

Latency is measured from the time a sample was due, not from when it was sent, so slow
moments are not hidden. The time to a viewer is mostly the update interval of 1 second.

**Network drop.** The real C++ device was offline for 5 minutes and killed with `kill -9`
halfway. It created 387 samples and Postgres had 387: none missing, no duplicates. It had
caught up 15.4 seconds after reconnecting, most of which was its retry wait.

**The shared-update fix on its own** (commit `66d012a`), at 1,000 athletes with 3 minutes
measured per run, old and new code taking turns. These runs were made earlier, on mains
power, and are not comparable with the table above.

| Round | p95 before | p95 after | Server CPU before | Server CPU after |
|---|---|---|---|---|
| 1 | 71.0 ms | 8.3 ms | 63% | 47% |
| 2 | 113.3 ms | 6.0 ms | 65% | 49% |
| 3 | 74.7 ms | 5.0 ms | 65% | 48% |

Raw results are in [`loadtest/results`](loadtest/results): `final-load-*`,
`final-network-drop-*` and `compare-2026-12-24T051320Z.json`.

## Tradeoffs

- **Live state in memory, in one process.** Simple and fast, but a second server would
  need a way to share it.
- **At least once, plus a unique key**, instead of trying to deliver exactly once.
- **Late data replays the whole session.** Slow for a long session, but the rules exist
  only once. The device uploads in order, so it is rare.
- **Session totals are updated on every upload.** That costs some upload time in exchange
  for athlete pages that open without replaying the session. In three alternating runs at
  1,000 athletes, p95 went from 10.2, 17.0 and 13.8 ms to 15.5, 21.6 and 23.5 ms
  (`compare-totals-*`).
- **Updates once a second** instead of at once. That caps the work per viewer and is as
  often as a device samples.
- **Compression on.** 12.6 KB/s per viewer instead of 195 KB/s, for about 1% more CPU.
- **Plain SQL and plain JS.** Fewer parts to learn and explain, more written by hand.

## Known limits

- No authentication, so both ports are open to this machine only.
- One server process, and samples are kept forever.
- A heart rate that hovers around 180 bpm may never start an alert.
- All thresholds are demo values for simulated data, not medical limits.
- A device clock that runs behind always looks stale.
- The tested watch keeps sending believable heart rates after it is taken off.

The full list is in [KNOWN_LIMITS.md](KNOWN_LIMITS.md). What has to change before real use
is in [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md).

## Tests

You need Python 3.12 or newer, Google Chrome, a C++17 compiler and the development files
of libcurl and SQLite (macOS has both).

```
docker compose up -d --wait db
cd server
python3 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/pytest tests
cd ../device
make test
cd ../watch
python3 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/pytest tests
```

The watch tests replay recorded-style bytes, so they need no watch and no Bluetooth. The
replay demo has its own tests, which need no database:

```
cd ../demo
../server/.venv/bin/pytest tests
```

One server test stops and restarts the database for a moment. The load tests start their
own separate stack and take about 8 and 20 minutes:

```
python3 loadtest/network_drop.py
python3 loadtest/load_test.py
```

## Who wrote this

I built this project with heavy AI assistance (Claude Code), including the
server, the dashboard and most of the tests. I wrote the device's offline
queue (device/queue.cpp) myself, chose the problem and scope, and reviewed and
approved the design at each stage.

## Licence

The code is under the [MIT licence](LICENSE). The Figtree font in `web/fonts/` is not: it
has its own licence, the [SIL Open Font License 1.1](web/fonts/OFL.txt).
