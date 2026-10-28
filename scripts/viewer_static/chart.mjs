// Minimal canvas time-series chart for one joint. A gap wider than GAP_NS breaks
// the line instead of interpolating across missing samples, because a stalled
// feed must not look like a smooth motion.

export const GAP_NS = 750_000_000;

export const BODY_STREAMS = [
  { key: 'measured', field: 'q', color: '#5cd39c' },
  { key: 'model', field: 'model_q', color: '#6b9ef5' },
  { key: 'commanded', field: 'commanded_q', color: '#f2b451' },
];

export function seriesFromRows(rows, jointIndex, field = 'q') {
  const points = [];
  let previousSample = null;
  for (const row of rows) {
    const value = Array.isArray(row[field]) && Number.isFinite(row[field][jointIndex])
      ? row[field][jointIndex] : null;
    const sourceTime = row[field + '_t'];
    const timestamp = value !== null && Number.isFinite(sourceTime) ? sourceTime : row.t;
    const sample = value === null ? null : String(timestamp) + ':' + String(row[field + '_index']);
    // Another stream may have advanced while this sample was merely cached.
    // Preserve the original acquisition/write time instead of drawing a hold
    // as a sequence of newly timed measurements.
    if (sample !== null && sample === previousSample) continue;
    points.push({ t: timestamp, value });
    previousSample = sample;
  }
  return points;
}

export function limitsFor(series) {
  let low = null;
  let high = null;
  for (const point of series) {
    if (!Number.isFinite(point.value)) continue;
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
    this.enabled = { measured: true, model: true, commanded: true };
  }

  setEnabled(stream, enabled) {
    this.enabled[stream] = enabled;
    this.draw();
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

    const newest = this.rows.length ? this.rows[this.rows.length - 1].t : 0;
    const oldest = newest - this.windowNs;
    const streams = BODY_STREAMS.filter(stream => this.enabled[stream.key])
      .map(stream => ({ ...stream, points: seriesFromRows(this.rows, this.jointIndex, stream.field)
        .filter(point => point.t >= oldest && point.t <= newest) }));
    // One angular range and time window for all streams; nulls remain local to
    // their own stream and can never bridge a missing sample in another one.
    const limits = limitsFor(streams.flatMap(stream => stream.points));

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

    const toX = timestamp => ((timestamp - oldest) / this.windowNs) * width;
    const toY = value =>
      height - ((value - limits[0]) / (limits[1] - limits[0])) * (height - 12) - 6;

    context.lineWidth = 1.4;
    for (const stream of streams) {
      context.strokeStyle = this.colors[stream.key] ?? stream.color;
      context.beginPath();
      let pen = false;
      let previous = null;
      for (const point of stream.points) {
        if (point.value === null) {
          pen = false;
          previous = null;
          continue;
        }
        if (previous !== null && point.t - previous > GAP_NS) pen = false;
        const horizontal = toX(point.t);
        const vertical = toY(point.value);
        if (!pen) {
          context.moveTo(horizontal, vertical);
          pen = true;
        } else {
          context.lineTo(horizontal, vertical);
        }
        previous = point.t;
      }
      context.stroke();
    }

    context.fillStyle = '#8b95a1';
    context.font = '10px ui-monospace, monospace';
    context.fillText(limits[0].toFixed(2), 4, height - 3);
    context.fillText(limits[1].toFixed(2), 4, 11);
  }
}
