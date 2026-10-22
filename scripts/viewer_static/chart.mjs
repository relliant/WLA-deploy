// Minimal canvas time-series chart for one joint. A gap wider than GAP_NS breaks
// the line instead of interpolating across missing samples, because a stalled
// feed must not look like a smooth motion.

export const GAP_NS = 750_000_000;

export function seriesFromRows(rows, jointIndex) {
  return rows.map(row => ({
    t: row.t,
    value: Array.isArray(row.q) && Number.isFinite(row.q[jointIndex])
      ? row.q[jointIndex]
      : null,
  }));
}

export function limitsFor(series) {
  let low = null;
  let high = null;
  for (const point of series) {
    if (point.value === null) continue;
    low = low === null ? point.value : Math.min(low, point.value);
    high = high === null ? point.value : Math.max(high, point.value);
  }
  if (low === null) return null;
  if (high - low < 0.05) {
    const middle = (low + high) / 2;
    return [middle - 0.025, middle + 0.025];
  }
  const padding = (high - low) * 0.12;
  return [low - padding, high + padding];
}

export class JointChart {
  constructor(canvas, options = {}) {
    this.canvas = canvas;
    this.context = canvas.getContext('2d');
    this.jointIndex = options.jointIndex ?? 0;
    this.jointName = options.jointName ?? '';
    this.windowNs = options.windowNs ?? 30_000_000_000;
    this.onRemove = options.onRemove ?? null;
    this.rows = [];
    this.colors = options.colors ?? {};
  }

  setRows(rows) {
    this.rows = rows;
    this.draw();
  }

  setWindow(seconds) {
    this.windowNs = seconds * 1e9;
    this.draw();
  }

  // Release the card this chart lives in. Kept on the chart so a removal never
  // has to guess which DOM node belongs to it.
  dispose() {
    this.rows = [];
    if (this.card?.isConnected) this.card.remove();
  }

  resize() {
    const ratio = Math.min(window.devicePixelRatio || 1, 2);
    const width = this.canvas.clientWidth || 320;
    const height = this.canvas.clientHeight || 90;
    this.canvas.width = Math.round(width * ratio);
    this.canvas.height = Math.round(height * ratio);
    this.context.setTransform(ratio, 0, 0, ratio, 0, 0);
    this.draw();
  }

  draw() {
    const context = this.context;
    const width = this.canvas.clientWidth || 320;
    const height = this.canvas.clientHeight || 90;
    context.clearRect(0, 0, width, height);
    context.fillStyle = '#111417';
    context.fillRect(0, 0, width, height);

    const series = seriesFromRows(this.rows, this.jointIndex);
    const limits = limitsFor(series);
    const newest = series.length ? series[series.length - 1].t : 0;
    const oldest = newest - this.windowNs;

    context.strokeStyle = '#1e242b';
    context.lineWidth = 1;
    for (let step = 1; step < 4; step += 1) {
      const y = Math.round((height * step) / 4) + 0.5;
      context.beginPath();
      context.moveTo(0, y);
      context.lineTo(width, y);
      context.stroke();
    }

    if (!limits) {
      context.fillStyle = '#59626d';
      context.font = '11px ui-monospace, monospace';
      context.fillText('unavailable', 8, height - 8);
      return;
    }

    const toX = t => ((t - oldest) / this.windowNs) * width;
    const toY = value =>
      height - ((value - limits[0]) / (limits[1] - limits[0])) * (height - 12) - 6;

    context.strokeStyle = this.colors.measured ?? '#64d2a0';
    context.lineWidth = 1.4;
    context.beginPath();
    let pen = false;
    let previous = null;
    for (const point of series) {
      if (point.value === null) {
        pen = false;
        previous = null;
        continue;
      }
      if (previous !== null && point.t - previous > GAP_NS) pen = false;
      const x = toX(point.t);
      const y = toY(point.value);
      if (!pen) {
        context.moveTo(x, y);
        pen = true;
      } else {
        context.lineTo(x, y);
      }
      previous = point.t;
    }
    context.stroke();

    context.fillStyle = '#8b95a1';
    context.font = '10px ui-monospace, monospace';
    context.fillText(limits[0].toFixed(2), 4, height - 3);
    context.fillText(limits[1].toFixed(2), 4, 11);
  }
}
