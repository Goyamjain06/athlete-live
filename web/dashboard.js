"use strict";

const STALE_AFTER_S = 10;
// The server sends something at least every 5 seconds, so 12 means it is gone.
const SILENCE_LIMIT_MS = 12000;
const MAX_RETRY_MS = 10000;

const list = document.getElementById("athletes");
const template = document.getElementById("card");
const summary = document.getElementById("summary");
const connection = document.getElementById("connection");
const empty = document.getElementById("empty");

const athletes = new Map();
let socket = null;
let connected = false;
let failures = 0;
let lastMessageAt = 0;
let retryAt = 0;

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

  if (message.type === "snapshot") {
    athletes.clear();
    list.replaceChildren();
  }
  for (const reading of message.athletes) {
    const card = athletes.get(reading.athlete_id)?.card ?? addCard(reading.athlete_id);
    const takenAt = performance.now() - reading.age_s * 1000;
    athletes.set(reading.athlete_id, { card, reading, takenAt });
  }
  render();
}

function addCard(athleteId) {
  const card = template.content.firstElementChild.cloneNode(true);
  // Keeps every athlete in the same place, whoever uploads first.
  card.style.order = athleteId;
  list.append(card);
  return card;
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

function describeAge(seconds) {
  if (seconds < 60) return `${Math.floor(seconds)} s ago`;
  if (seconds < 3600) return `${Math.floor(seconds / 60)} min ago`;
  return `${Math.floor(seconds / 3600)} h ago`;
}

function render() {
  const now = performance.now();
  let staleCount = 0;

  for (const { card, reading, takenAt } of athletes.values()) {
    const age = (now - takenAt) / 1000;
    const stale = age > STALE_AFTER_S;
    const missing = reading.heart_rate === null;
    if (stale) staleCount += 1;

    let label = "Live";
    if (missing) label = "No reading";
    if (!connected) label = "Not live";
    if (stale) label = "Stale";

    card.classList.toggle("stale", stale);
    card.classList.toggle("no-reading", missing);
    // textContent, never innerHTML: a name containing HTML must stay plain text.
    card.querySelector(".name").textContent = reading.name;
    card.querySelector(".bpm").textContent = missing ? "--" : reading.heart_rate;
    card.querySelector(".status").textContent = `${label}, ${describeAge(age)}`;
    card.querySelector(".motion").textContent =
      reading.motion_g === null ? "Motion: no reading" : `Motion: ${reading.motion_g.toFixed(1)} g`;
    card.querySelector(".simulated").hidden = !reading.simulated;
  }

  document.body.classList.toggle("disconnected", !connected);
  empty.hidden = !connected || athletes.size > 0;
  summary.textContent = `${athletes.size} athletes, ${staleCount} stale`;
  connection.textContent = connectionText(now);
}

function connectionText(now) {
  if (connected) return "Connected";
  if (socket) return "Disconnected. Connecting…";
  return `Disconnected. Retrying in ${Math.ceil((retryAt - now) / 1000)} s`;
}

setInterval(() => {
  if (socket && performance.now() - lastMessageAt > SILENCE_LIMIT_MS) disconnect();
  else render();
}, 1000);

connect();
render();
