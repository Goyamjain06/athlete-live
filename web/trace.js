// Samples arrive once a second, so a longer step means some are missing.
const GAP_MS = 2500;

// Turns points into separate lines. A missing reading ends the current line, so
// it can never be drawn as zero or joined over. Good and poor readings never share
// a line, so a spike stands alone.
export function splitAtGaps(points) {
  const lines = [];
  let line = null;
  let previousTime = 0;
  for (const point of points) {
    if (point.heartRate === null) {
      line = null;
      continue;
    }
    if (line === null || point.time - previousTime > GAP_MS || point.good !== line[0].good) {
      line = [];
      lines.push(line);
    }
    line.push(point);
    previousTime = point.time;
  }
  return lines;
}

// Returns a cleared drawing context, sharp on high-density screens.
function prepare(canvas) {
  const density = window.devicePixelRatio;
  canvas.width = Math.round(canvas.clientWidth * density);
  canvas.height = Math.round(canvas.clientHeight * density);
  const pen = canvas.getContext("2d");
  pen.scale(density, density);
  return pen;
}

function drawLines(pen, points, toX, toY, colors) {
  pen.lineWidth = 2;
  pen.lineJoin = "round";
  pen.lineCap = "round";
  for (const line of splitAtGaps(points)) {
    const color = line[0].good ? colors.good : colors.poor;
    pen.strokeStyle = color;
    pen.fillStyle = color;
    pen.beginPath();
    if (line.length === 1) {
      // A lone reading, such as a spike, has no line to show it.
      pen.arc(toX(line[0].time), toY(line[0].heartRate), 3, 0, 2 * Math.PI);
      pen.fill();
      continue;
    }
    pen.moveTo(toX(line[0].time), toY(line[0].heartRate));
    for (const point of line) pen.lineTo(toX(point.time), toY(point.heartRate));
    pen.stroke();
  }
}

// Every row uses the same scale, so heights can be compared between athletes.
export function drawTrace(canvas, points, now, colors) {
  const pen = prepare(canvas);
  const width = canvas.clientWidth;
  const height = canvas.clientHeight;
  const toX = (time) => width - 3 - ((now - time) / 60000) * width;
  const toY = (bpm) => {
    const share = (Math.min(200, Math.max(40, bpm)) - 40) / 160;
    return height - 3 - share * (height - 6);
  };
  drawLines(pen, points, toX, toY, colors);
}

export function drawHistory(canvas, history, now, colors) {
  const pen = prepare(canvas);
  if (!history.points.some((point) => point.heartRate !== null)) return;

  const left = 40;
  const right = canvas.clientWidth - 8;
  const top = 30;
  const bottom = canvas.clientHeight - 26;
  // Poor readings are drawn too, so they must fit even though min and max skip them.
  const values = history.points.map((point) => point.heartRate).filter((bpm) => bpm !== null);
  const low = Math.floor((Math.min(...values) - 5) / 20) * 20;
  const high = Math.max(low + 40, Math.ceil((Math.max(...values) + 5) / 20) * 20);
  const toX = (time) => right - ((now - time) / 600000) * (right - left);
  const toY = (bpm) => bottom - ((bpm - low) / (high - low)) * (bottom - top);

  pen.font = "14px system-ui, sans-serif";
  pen.fillStyle = colors.text;
  pen.strokeStyle = colors.grid;
  pen.textBaseline = "middle";
  pen.textAlign = "right";
  for (let bpm = low; bpm <= high; bpm += 20) {
    pen.fillText(bpm, left - 8, toY(bpm));
    pen.beginPath();
    pen.moveTo(left, toY(bpm));
    pen.lineTo(right, toY(bpm));
    pen.stroke();
  }
  pen.fillText("bpm", left - 8, 8);
  pen.fillText("now", right, bottom + 16);
  pen.textAlign = "center";
  pen.fillText("5 min ago", (left + right) / 2, bottom + 16);
  pen.textAlign = "left";
  pen.fillText("10 min ago", left, bottom + 16);

  pen.beginPath();
  pen.rect(left, 0, right - left + 2, bottom + 2);
  pen.clip();
  drawLines(pen, history.points, toX, toY, colors);
}
