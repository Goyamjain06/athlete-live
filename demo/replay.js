// Stands in for the server on the static demo. The pages open their WebSocket and
// fetch the history as always, but both are answered from recording.json.
{
  const TRACE_S = 60;
  const HISTORY_S = 600;
  const HEARTBEAT_S = 5;
  // Coming back later than this starts a new replay.
  const FORGET_AFTER_S = 3600;

  const recording = fetch(new URL("recording.json", document.currentScript.src))
    .then((response) => response.json());

  // A static server adds a slash to /athlete/11, and the page takes its id from there.
  const { pathname } = location;
  if (/\/athlete\/\d+\/$/.test(pathname)) {
    history.replaceState(null, "", pathname.slice(0, -1) + location.search);
  }

  const round = (seconds) => Math.max(0, Math.round(seconds * 10) / 10);

  // Seconds since the session began. One full lap has always been played already, so
  // the graph is full. Kept in the browser, so every page and a refresh agree.
  let begin = null;
  function secondsPlayed({ lap_s, opens_at }) {
    const now = Date.now() / 1000;
    if (begin === null) {
      const longest = lap_s + opens_at + FORGET_AFTER_S;
      begin = Number(localStorage.getItem("replay-begin"));
      if (!(begin <= now && now - begin < longest)) {
        begin = now - lap_s - opens_at;
        localStorage.setItem("replay-begin", begin);
      }
    }
    return now - begin;
  }

  // Everything that arrived in (after, until], oldest first.
  function arrivals(athlete, lapS, after, until) {
    const found = [];
    // One lap earlier too, for a late upload that arrives after the restart.
    const firstLap = Math.max(0, Math.floor(after / lapS) - 1);
    for (let lap = firstLap; lap * lapS <= until; lap += 1) {
      for (const [at, delay, heartRate, motion, quality, reason, alertAt, zones] of athlete.samples) {
        const time = lap * lapS + at;
        if (time + delay <= after || time + delay > until) continue;
        found.push({
          time, heartRate, motion, quality, reason, lap, zones,
          alertAt: alertAt === null ? null : lap * lapS + alertAt,
        });
      }
    }
    return found;
  }

  function describe(id, athlete, lapS, after, now) {
    const newest = arrivals(athlete, lapS, Math.max(0, now - HISTORY_S), now).at(-1);
    const wholeLap = athlete.samples.at(-1)[7];
    const [below, ...zones] = newest.zones.map((s, i) => Math.round(s + newest.lap * wholeLap[i]));
    return {
      athlete_id: id,
      name: athlete.name,
      simulated: true,
      heart_rate: newest.heartRate,
      motion_g: newest.motion,
      age_s: round(now - newest.time),
      quality: newest.quality,
      reason: newest.reason,
      alert_age_s: newest.alertAt === null ? null : round(now - newest.alertAt),
      trace: arrivals(athlete, lapS, after, now)
        .filter(({ time }) => now - time <= TRACE_S)
        .map(({ time, heartRate, quality }) => [round(now - time), heartRate, quality === "good"]),
      session: {
        started_s_ago: round(now),
        low: athlete.low,
        high: athlete.high,
        below_s: below,
        zones_s: zones,
      },
    };
  }

  function describeHistory(athlete, lapS, now) {
    const points = arrivals(athlete, lapS, now - HISTORY_S - TRACE_S, now)
      .filter(({ time }) => now - time < HISTORY_S)
      .map(({ time, heartRate, quality }) => [round(now - time), heartRate, quality === "good"]);
    const trusted = points.filter(([, , good]) => good).map(([, heartRate]) => heartRate);
    const open = arrivals(athlete, lapS, now - HISTORY_S, now).at(-1).alertAt;
    const alerts = [];
    for (let lap = 0; lap * lapS <= now; lap += 1) {
      for (const [startedAt, endedAt] of athlete.alerts) {
        const started = lap * lapS + startedAt;
        const lasted = Math.round(endedAt - startedAt);
        const current = open !== null && Math.abs(open - started) < 1;
        // Neither confirmed nor over yet, so nobody knows about it.
        if (!current && lap * lapS + endedAt > now) continue;
        alerts.unshift({
          started_s_ago: round(now - started), lasted_s: current ? null : lasted, current,
        });
      }
    }
    return {
      points,
      min: trusted.length ? Math.min(...trusted) : null,
      max: trusted.length ? Math.max(...trusted) : null,
      average: trusted.length
        ? Math.round(trusted.reduce((sum, bpm) => sum + bpm, 0) / trusted.length) : null,
      alerts: alerts.slice(0, 10),
    };
  }

  window.WebSocket = class {
    constructor(url) {
      this.id = new URL(url).pathname.match(/\/athletes\/(\d+)$/)?.[1];
      recording.then((data) => this.start(data));
    }

    start(data) {
      if (this.closed) return;
      const athletes = Object.entries(data.athletes).filter(([id]) => !this.id || id === this.id);
      let sentAt = secondsPlayed(data);
      let messageAt = sentAt;
      const send = (type, after, now, chosen) => {
        messageAt = now;
        const message = {
          type,
          athletes: chosen.map(([id, a]) => describe(Number(id), a, data.lap_s, after, now)),
          name: athletes[0][1].name,
          max_heart_rate: data.max_heart_rate,
          zones_from_percent: data.zones_from_percent,
        };
        this.onmessage?.({ data: JSON.stringify(message) });
      };
      send("snapshot", sentAt - TRACE_S, sentAt, athletes);
      this.timer = setInterval(() => {
        const now = secondsPlayed(data);
        const changed = athletes.filter(([, a]) => arrivals(a, data.lap_s, sentAt, now).length > 0);
        if (changed.length > 0 || now - messageAt >= HEARTBEAT_S) send("changes", sentAt, now, changed);
        sentAt = now;
      }, 1000);
    }

    close() {
      this.closed = true;
      clearInterval(this.timer);
    }
  };

  const realFetch = window.fetch;
  window.fetch = async (url, options) => {
    const id = String(url).match(/^\/athletes\/(\d+)\/history$/)?.[1];
    if (!id) return realFetch(url, options);
    const data = await recording;
    return Response.json(describeHistory(data.athletes[id], data.lap_s, secondsPlayed(data)));
  };
}
