// What a reading means and how it is worded, the same on every page.

const STALE_AFTER_S = 10;

const styles = getComputedStyle(document.documentElement);
const accent = styles.getPropertyValue("--accent");
const muted = styles.getPropertyValue("--muted");
const gridColor = styles.getPropertyValue("--line");

export function applyReading(athlete, reading) {
  const now = performance.now();
  athlete.reading = reading;
  athlete.receivedAt = now;
  athlete.takenAt = now - reading.age_s * 1000;
  athlete.alertAt = reading.alert_age_s === null ? null : now - reading.alert_age_s * 1000;
}

export function toPoints(trace) {
  const now = performance.now();
  return trace.map(([age, heartRate, good]) => ({ time: now - age * 1000, heartRate, good }));
}

export function ageOf(athlete, now) {
  return (now - athlete.takenAt) / 1000;
}

export function statusOf(athlete, now, connected) {
  if (ageOf(athlete, now) > STALE_AFTER_S) return "Stale";
  if (!connected) return "Not live";
  return { good: "Live", poor: "Poor", missing: "No reading", lost: "Signal lost" }[
    athlete.reading.quality
  ];
}

// These statuses say nothing about this moment.
export function isOutdated(athlete) {
  return athlete.status === "Stale" || athlete.status === "Not live";
}

// Old news must not look like an alert that is happening now.
export function isAlerting(athlete) {
  return athlete.alertAt !== null && !isOutdated(athlete);
}

export function alertText(athlete, now) {
  if (athlete.alertAt === null) return "";
  if (!isAlerting(athlete)) return "Last known: alert";
  return `ALERT ${describeTime((now - athlete.alertAt) / 1000)}`;
}

export function reasonText(athlete) {
  return isOutdated(athlete) ? "" : athlete.reading.reason ?? "";
}

export function describeTime(seconds) {
  if (seconds < 60) return `${Math.floor(seconds)} s`;
  if (seconds < 3600) return `${Math.floor(seconds / 60)} min`;
  return `${Math.floor(seconds / 3600)} h`;
}

export function describeAge(seconds) {
  return `${describeTime(seconds)} ago`;
}

export function chartColors(athlete) {
  return { good: isOutdated(athlete) ? muted : accent, poor: muted, text: muted, grid: gridColor };
}

// The last 10 minutes and the latest alerts, or null if they could not be loaded.
export async function fetchHistory(id) {
  try {
    const response = await fetch(`/athletes/${id}/history`, { signal: AbortSignal.timeout(4000) });
    if (!response.ok) return null;
    const history = await response.json();
    return { ...history, points: toPoints(history.points), loadedAt: performance.now() };
  } catch {
    // No network or no answer in time. The caller shows it like any other failure.
    return null;
  }
}

export function listAlerts(list, history, athlete, now) {
  const texts = (history?.alerts ?? []).map((alert) => {
    const started = `Started ${describeAge(alert.started_s_ago + (now - history.loadedAt) / 1000)}`;
    if (alert.lasted_s !== null) return `${started}, lasted ${describeTime(alert.lasted_s)}`;
    if (!alert.current) return `${started}, end not recorded`;
    return `${started}, ${isAlerting(athlete) ? "active now" : "last known: alert"}`;
  });
  if (history && texts.length === 0) texts.push("None");
  list.replaceChildren(
    ...texts.map((text) => {
      const item = document.createElement("li");
      item.textContent = text;
      return item;
    }),
  );
}
