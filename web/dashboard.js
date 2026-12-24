import { drawHistory, drawTrace } from "./trace.js";

const STALE_AFTER_S = 10;
const TRACE_MS = 60000;
// The server sends something at least every 5 seconds, so 12 means it is gone.
const SILENCE_LIMIT_MS = 12000;
const MAX_RETRY_MS = 10000;
// Any slower and the maximum lags visibly behind the current heart rate.
const HISTORY_REFRESH_MS = 1000;

const byId = (id) => document.getElementById(id);
const rows = byId("rows");
const problemsFirst = byId("problems-first");
const panel = byId("panel");

const styles = getComputedStyle(document.documentElement);
const accent = styles.getPropertyValue("--accent");
const muted = styles.getPropertyValue("--muted");
const gridColor = styles.getPropertyValue("--line");

const athletes = new Map();
let socket = null;
let connected = false;
let failures = 0;
let lastMessageAt = 0;
let retryAt = 0;

let selectedId = null;
let history = null;
let historyFailed = false;

// Connection

function connect() {
  const scheme = location.protocol === "https:" ? "wss" : "ws";
  socket = new WebSocket(`${scheme}://${location.host}/ws`);
  socket.onmessage = (event) => receive(JSON.parse(event.data));
  socket.onclose = disconnect;
  lastMessageAt = performance.now();
}

function receive(message) {
  connected = true;
  failures = 0;
  lastMessageAt = performance.now();
  if (message.type === "snapshot") startOver(message.athletes);
  for (const reading of message.athletes) update(reading);
  render();
}

// Rows are kept when possible, so a reconnect does not take away keyboard focus.
function startOver(readings) {
  const present = new Set(readings.map((reading) => reading.athlete_id));
  for (const [id, athlete] of athletes) {
    athlete.trace = [];
    if (!present.has(id)) {
      athlete.row.remove();
      athletes.delete(id);
    }
  }
}

function update(reading) {
  const id = reading.athlete_id;
  if (!athletes.has(id)) athletes.set(id, { id, row: addRow(id), trace: [] });

  const athlete = athletes.get(id);
  const now = performance.now();
  athlete.reading = reading;
  athlete.takenAt = now - reading.age_s * 1000;
  for (const [age, heartRate] of reading.trace) {
    athlete.trace.push({ time: now - age * 1000, heartRate });
  }
  // A late upload brings points that belong before the ones already here.
  athlete.trace.sort((a, b) => a.time - b.time);
}

function addRow(id) {
  const row = byId("row").content.firstElementChild.cloneNode(true);
  row.querySelector(".name").onclick = () => openPanel(id);
  rows.append(row);
  return row;
}

function disconnect() {
  // The old socket may still report its own close later; that must not count twice.
  socket.onmessage = null;
  socket.onclose = null;
  socket.close();
  socket = null;
  connected = false;

  const ceiling = Math.min(MAX_RETRY_MS, 1000 * 2 ** failures);
  const delay = ceiling / 2 + Math.random() * (ceiling / 2);
  failures += 1;
  retryAt = performance.now() + delay;
  setTimeout(connect, delay);
  render();
}

// Board

function ageOf(athlete, now) {
  return (now - athlete.takenAt) / 1000;
}

function statusOf(athlete, now) {
  if (ageOf(athlete, now) > STALE_AFTER_S) return "Stale";
  if (!connected) return "Not live";
  if (athlete.reading.heart_rate === null) return "No reading";
  return "Live";
}

function describeAge(seconds) {
  if (seconds < 60) return `${Math.floor(seconds)} s ago`;
  if (seconds < 3600) return `${Math.floor(seconds / 60)} min ago`;
  return `${Math.floor(seconds / 3600)} h ago`;
}

function render() {
  const now = performance.now();
  const counts = { "Live": 0, "Stale": 0, "No reading": 0, "Not live": 0 };
  for (const athlete of athletes.values()) {
    athlete.status = statusOf(athlete, now);
    counts[athlete.status] += 1;
    renderRow(athlete, now);
  }
  sortRows();

  byId("live-count").textContent = counts["Live"];
  byId("stale-count").textContent = counts["Stale"];
  byId("missing-count").textContent = counts["No reading"];
  byId("total-count").textContent = athletes.size;
  byId("total-label").textContent = athletes.size === 1 ? "athlete" : "athletes";
  byId("empty").hidden = !connected || athletes.size > 0;

  document.body.classList.toggle("disconnected", !connected);
  byId("connection").textContent = connected ? "Connected" : "Disconnected";
  byId("retry").textContent = retryText(now);
  renderPanel(now);
}

function renderRow(athlete, now) {
  const { row, reading, status } = athlete;
  // textContent, never innerHTML: a name containing HTML must stay plain text.
  const show = (name, text) => { row.querySelector(name).textContent = text; };
  show(".name", reading.name);
  show(".bpm", reading.heart_rate ?? "--");
  show(".motion", reading.motion_g === null ? "--" : `${reading.motion_g.toFixed(1)} g`);
  show(".status", status);
  show(".age", describeAge(ageOf(athlete, now)));
  row.querySelector(".simulated").hidden = !reading.simulated;
  row.classList.toggle("old", status === "Stale" || status === "Not live");
  row.classList.toggle("selected", athlete.id === selectedId);

  athlete.trace = athlete.trace.filter((point) => now - point.time <= TRACE_MS);
  drawTrace(row.querySelector(".trace"), athlete.trace, now, status === "Live" ? accent : muted);
}

function sortRows() {
  const rank = (athlete) => (problemsFirst.checked && athlete.status === "Live" ? 1 : 0);
  const wanted = [...athletes.values()]
    .sort((a, b) => rank(a) - rank(b) || a.id - b.id)
    .map((athlete) => athlete.row);
  if (wanted.every((row, index) => rows.children[index] === row)) return;

  // Moving an element drops its keyboard focus, so it is given back.
  const focused = document.activeElement;
  rows.append(...wanted);
  focused.focus({ preventScroll: true });
}

function retryText(now) {
  if (connected) return "";
  if (socket) return "Connecting";
  return `Retry in ${Math.ceil((retryAt - now) / 1000)} s`;
}

// Side panel

function openPanel(id) {
  selectedId = id;
  history = null;
  historyFailed = false;
  panel.hidden = false;
  document.body.classList.add("panel-open");
  byId("panel-close").focus();
  render();
  loadHistory();
}

function closePanel() {
  const athlete = athletes.get(selectedId);
  selectedId = null;
  panel.hidden = true;
  document.body.classList.remove("panel-open");
  render();
  athlete?.row.querySelector(".name").focus();
}

async function loadHistory() {
  const id = selectedId;
  let loaded = null;
  try {
    const response = await fetch(`/athletes/${id}/history`, { signal: AbortSignal.timeout(4000) });
    if (response.ok) loaded = await response.json();
  } catch {
    // No network or no answer in time. Shown below like any other failure.
  }
  // The coach may have picked another athlete while this was loading.
  if (id !== selectedId) return;

  historyFailed = loaded === null;
  if (loaded) {
    const now = performance.now();
    history = {
      ...loaded,
      points: loaded.points.map(([age, heartRate]) => ({ time: now - age * 1000, heartRate })),
    };
  }
  renderPanel(performance.now());
}

function renderPanel(now) {
  if (selectedId === null) return;
  const athlete = athletes.get(selectedId);
  if (!athlete) {
    closePanel();
    return;
  }
  const { reading, status } = athlete;
  byId("panel-name").textContent = reading.name;
  byId("panel-simulated").hidden = !reading.simulated;
  byId("panel-now").textContent =
    `${reading.heart_rate ?? "--"} bpm, ${status}, ${describeAge(ageOf(athlete, now))}`;
  byId("panel-min").textContent = history?.min ?? "--";
  byId("panel-average").textContent = history?.average ?? "--";
  byId("panel-max").textContent = history?.max ?? "--";
  byId("panel-note").textContent = panelNote();
  drawHistory(byId("panel-chart"), history ?? { min: null }, now, {
    line: status === "Live" ? accent : muted, text: muted, grid: gridColor,
  });
}

function panelNote() {
  if (historyFailed) return "Could not load the latest history. Trying again.";
  if (!history) return "Loading";
  if (history.min === null) return "No heart rate in the last 10 minutes.";
  return "A gap in the line means no reading.";
}

byId("panel-close").onclick = closePanel;
problemsFirst.onchange = render;
document.onkeydown = (event) => {
  if (event.key === "Escape" && selectedId !== null) closePanel();
};

setInterval(() => {
  if (socket && performance.now() - lastMessageAt > SILENCE_LIMIT_MS) disconnect();
  else render();
}, 1000);
setInterval(() => {
  if (selectedId !== null) loadHistory();
}, HISTORY_REFRESH_MS);

connect();
render();
