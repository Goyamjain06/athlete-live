import { connect } from "./connection.js";
import {
  ageOf, alertText, applyReading, chartColors, describeAge, fetchHistory, isAlerting, isOutdated,
  listAlerts, reasonText, statusOf, toPoints,
} from "./reading.js";
import { drawHistory, drawTrace } from "./trace.js";

const TRACE_MS = 60000;
// Any slower and the maximum lags visibly behind the current heart rate.
const HISTORY_REFRESH_MS = 1000;

const byId = (id) => document.getElementById(id);
const rows = byId("rows");
const problemsFirst = byId("problems-first");
const panel = byId("panel");

const athletes = new Map();
let selectedId = null;
let history = null;
let historyFailed = false;

function receive(message) {
  if (message.type === "snapshot") startOver(message.athletes);
  for (const reading of message.athletes) update(reading);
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
  applyReading(athlete, reading);
  athlete.trace.push(...toPoints(reading.trace));
  // A late upload brings points that belong before the ones already here.
  athlete.trace.sort((a, b) => a.time - b.time);
}

function addRow(id) {
  const row = byId("row").content.firstElementChild.cloneNode(true);
  row.querySelector(".name").onclick = () => openPanel(id);
  rows.append(row);
  return row;
}

// Board

function render() {
  const now = performance.now();
  const counts = { "Live": 0, "Poor": 0, "No reading": 0, "Signal lost": 0, "Stale": 0, "Not live": 0 };
  let alertCount = 0;
  for (const athlete of athletes.values()) {
    athlete.status = statusOf(athlete, now, connection.connected);
    counts[athlete.status] += 1;
    if (isAlerting(athlete)) alertCount += 1;
    renderRow(athlete, now);
  }
  sortRows();

  byId("alert-count").textContent = alertCount;
  byId("alert-label").textContent = alertCount === 1 ? "alert" : "alerts";
  byId("alerts").classList.toggle("active", alertCount > 0);
  byId("live-count").textContent = counts["Live"];
  byId("poor-count").textContent = counts["Poor"];
  byId("stale-count").textContent = counts["Stale"];
  byId("missing-count").textContent = counts["No reading"] + counts["Signal lost"];
  byId("total-count").textContent = athletes.size;
  byId("total-label").textContent = athletes.size === 1 ? "athlete" : "athletes";
  byId("empty").hidden = !connection.connected || athletes.size > 0;

  document.body.classList.toggle("disconnected", !connection.connected);
  byId("connection").textContent = connection.connected ? "Connected" : "Disconnected";
  byId("retry").textContent = connection.retryText();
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
  show(".alert", alertText(athlete, now));
  show(".reason", reasonText(athlete));
  row.classList.toggle("old", isOutdated(athlete));
  row.classList.toggle("untrusted", status !== "Live");
  row.classList.toggle("alerting", isAlerting(athlete));
  row.classList.toggle("selected", athlete.id === selectedId);

  athlete.trace = athlete.trace.filter((point) => now - point.time <= TRACE_MS);
  drawTrace(row.querySelector(".trace"), athlete.trace, now, chartColors(athlete));
}

function sortRows() {
  const rank = (athlete) => {
    if (!problemsFirst.checked) return 0;
    if (isAlerting(athlete)) return 0;
    return athlete.status === "Live" ? 2 : 1;
  };
  const wanted = [...athletes.values()]
    .sort((a, b) => rank(a) - rank(b) || a.id - b.id)
    .map((athlete) => athlete.row);
  if (wanted.every((row, index) => rows.children[index] === row)) return;

  // Moving an element drops its keyboard focus, so it is given back.
  const focused = document.activeElement;
  rows.append(...wanted);
  focused.focus({ preventScroll: true });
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
  const loaded = await fetchHistory(id);
  // The coach may have picked another athlete while this was loading.
  if (id !== selectedId) return;

  historyFailed = loaded === null;
  if (loaded) history = loaded;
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
  byId("panel-link").href = `/athlete/${athlete.id}`;
  byId("panel-simulated").hidden = !reading.simulated;
  byId("panel-now").textContent =
    `${reading.heart_rate ?? "--"} bpm, ${status}, ${describeAge(ageOf(athlete, now))}`;
  byId("panel-reason").textContent = reasonText(athlete);
  byId("panel-min").textContent = history?.min ?? "--";
  byId("panel-average").textContent = history?.average ?? "--";
  byId("panel-max").textContent = history?.max ?? "--";
  byId("panel-note").textContent = panelNote();
  drawHistory(byId("panel-chart"), history ?? { points: [] }, now, chartColors(athlete));
  listAlerts(byId("panel-alerts"), history, athlete, now);
}

function panelNote() {
  if (historyFailed) return "Could not load the latest history. Trying again.";
  if (!history) return "Loading";
  if (history.points.length === 0) return "No readings in the last 10 minutes.";
  return "Grey is poor signal and not counted above. A gap means no reading.";
}

byId("panel-close").onclick = closePanel;
problemsFirst.onchange = render;
document.onkeydown = (event) => {
  if (event.key === "Escape" && selectedId !== null) closePanel();
};

setInterval(() => {
  if (selectedId !== null) loadHistory();
}, HISTORY_REFRESH_MS);

const connection = connect("/ws", receive, render);
render();
