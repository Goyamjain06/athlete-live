import { connect } from "./connection.js";
import {
  ageOf, alertText, applyReading, chartColors, describeAge, fetchHistory, isAlerting, listAlerts,
  reasonText, statusOf, toPoints,
} from "./reading.js";
import { drawHistory } from "./trace.js";

// New points arrive with the readings, so this only has to catch late uploads.
const HISTORY_REFRESH_MS = 10000;
const CHART_MS = 600000;

const byId = (id) => document.getElementById(id);
const show = (id, text) => { byId(id).textContent = text; };

const id = location.pathname.split("/").pop();
const athlete = { alertAt: null };
let zones = [];
let maximum = 0;
let history = null;
let historyFailed = false;
let chartShown = false;

function receive(message) {
  if (message.type === "snapshot") {
    show("name", message.name);
    document.title = `${message.name} - athlete-live`;
    maximum = message.max_heart_rate;
    buildZones(message.zones_from_percent);
    loadHistory();
  }
  for (const reading of message.athletes) {
    const alerted = athlete.alertAt !== null;
    applyReading(athlete, reading);
    addPoints(toPoints(reading.trace));
    if (alerted !== (athlete.alertAt !== null)) loadHistory();
  }
}

async function loadHistory() {
  const loaded = await fetchHistory(id);
  historyFailed = loaded === null;
  if (loaded) {
    const received = history?.points ?? [];
    history = loaded;
    // Readings that came while this was loading.
    addPoints(received);
  }
  render();
}

function addPoints(points) {
  if (!history) return;
  for (const point of points) {
    // Ages are rounded, so the same reading can come back a little later or earlier.
    const newest = history.points.at(-1);
    if (!newest || point.time > newest.time + 500) history.points.push(point);
  }
}

function buildZones(fromPercent) {
  const from = fromPercent.map((percent) => Math.ceil((maximum * percent) / 100));
  const items = from.map((bpm, index) => {
    const next = from[index + 1];
    return {
      from: bpm,
      name: `Zone ${index + 1}`,
      range: next ? `${bpm} to ${next - 1} bpm` : `${bpm} bpm and up`,
    };
  });
  items.unshift({ from: 0, name: "Below zone 1", range: `under ${from[0]} bpm` });
  zones = items.map((zone, index) => {
    const row = byId("zone").content.firstElementChild.cloneNode(true);
    row.querySelector(".zone-name").textContent = zone.name;
    row.querySelector(".zone-range").textContent = zone.range;
    row.classList.add(`zone-${index}`);
    return { ...zone, row };
  });
  byId("zones").replaceChildren(...zones.map((zone) => zone.row).reverse());
  byId("segments").replaceChildren(
    ...from.map((bpm, index) => {
      const segment = document.createElement("li");
      segment.className = `zone-${index + 1}`;
      segment.textContent = bpm;
      return segment;
    }),
  );
  show("zones-note",
    `Zones start at ${fromPercent.join(", ")}% of a demo maximum of ${maximum} bpm, ` +
    "not a medical limit. Only time between good readings counts.");
}

function render() {
  const now = performance.now();
  byId("athlete").hidden = connection.refused;
  byId("unknown").hidden = !connection.refused;
  document.body.classList.toggle("disconnected", !connection.connected && !connection.refused);
  show("connection", connection.connected ? "Connected" : connection.refused ? "" : "Disconnected");
  show("retry", connection.retryText());

  byId("number").hidden = chartShown;
  byId("chart").hidden = !chartShown;
  byId("chart-note").hidden = !chartShown;
  byId("show-number").setAttribute("aria-pressed", !chartShown);
  byId("show-chart").setAttribute("aria-pressed", chartShown);

  // Known, but nothing was ever uploaded.
  if (!athlete.reading) return;
  const { reading } = athlete;
  athlete.status = statusOf(athlete, now, connection.connected);
  byId("simulated").hidden = !reading.simulated;
  show("bpm", reading.heart_rate ?? "--");
  show("status", chartShown ? `${reading.heart_rate ?? "--"} bpm, ${athlete.status}` : athlete.status);
  show("age", describeAge(ageOf(athlete, now)));
  show("alert", alertText(athlete, now));
  byId("athlete").classList.toggle("live", athlete.status === "Live");
  byId("athlete").classList.toggle("untrusted", athlete.status !== "Live");
  byId("athlete").classList.toggle("alerting", isAlerting(athlete));

  const live = athlete.status === "Live";
  const zone = live ? zones.findLast(({ from }) => reading.heart_rate >= from) : null;
  show("zone-now", zone?.name ?? "");
  show("reason", reasonText(athlete));
  show("outdated", { "Stale": "No recent reading", "Not live": "Not connected" }[athlete.status] ?? "");
  renderMarker(live ? reading.heart_rate : null);
  renderSession(reading, zone, now);
  listAlerts(byId("past-alerts"), history, athlete, now);
  if (chartShown) renderChart(now);
}

function renderMarker(heartRate) {
  const marker = byId("marker");
  marker.hidden = heartRate === null;
  if (marker.hidden) return;
  const below = heartRate < zones[1].from;
  const above = heartRate > maximum;
  marker.classList.toggle("below", below);
  marker.classList.toggle("above", above);

  const segments = zones.slice(1);
  let index = segments.findLastIndex((zone) => heartRate >= zone.from);
  let share = 1;
  if (below) {
    index = 0;
    share = 0;
  } else if (!above) {
    const { from } = segments[index];
    const next = segments[index + 1]?.from ?? maximum + 1;
    // The middle of this bpm's own slice, so the first and the last bpm of a zone
    // are both inside its segment.
    share = (heartRate - from + 0.5) / (next - from);
  }
  marker.style.setProperty("--segments", index + share);
  marker.style.setProperty("--gaps", index);
}

function renderSession({ session }, current, now) {
  const age = session.started_s_ago + (now - athlete.receivedAt) / 1000;
  const started = new Date(Date.now() - age * 1000);
  show("started", `Started ${started.toLocaleString([], { weekday: "short", hour: "2-digit", minute: "2-digit" })}, ${describeAge(age)}`);
  show("low", session.low ?? "--");
  show("high", session.high ?? "--");

  const seconds = [session.below_s, ...session.zones_s];
  const total = seconds.reduce((sum, value) => sum + value, 0);
  zones.forEach((zone, index) => {
    const share = total ? Math.round((100 * seconds[index]) / total) : 0;
    zone.row.querySelector(".zone-time").textContent = describeDuration(seconds[index]);
    zone.row.querySelector(".zone-share").textContent = `${share}%`;
    zone.row.querySelector(".zone-bar span").style.width = `${share}%`;
    zone.row.classList.toggle("current", zone === current);
  });
}

function describeDuration(seconds) {
  const minutes = Math.floor(seconds / 60);
  if (minutes === 0) return `${seconds} s`;
  if (minutes < 60) return `${minutes} min`;
  return `${Math.floor(minutes / 60)} h ${minutes % 60} min`;
}

function renderChart(now) {
  const points = (history?.points ?? []).filter((point) => now - point.time <= CHART_MS);
  const boundaries = zones.slice(1).map((zone) => zone.from);
  drawHistory(byId("chart"), { points }, now, chartColors(athlete), boundaries);
  show("chart-note", chartNote(points));
}

function chartNote(points) {
  if (historyFailed) return "Could not load the latest history. Trying again.";
  if (!history) return "Loading";
  if (points.length === 0) return "No readings in the last 10 minutes.";
  return "Grey is poor signal. A gap means no reading.";
}

function choose(chart) {
  chartShown = chart;
  render();
}

byId("show-number").onclick = () => choose(false);
byId("show-chart").onclick = () => choose(true);
setInterval(() => {
  if (connection.connected) loadHistory();
}, HISTORY_REFRESH_MS);

const connection = connect(`/ws/athletes/${id}`, receive, render);
render();
