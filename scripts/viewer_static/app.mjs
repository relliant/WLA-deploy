// Page wiring. Everything here is read-only: it polls two JSON endpoints and one
// JPEG endpoint, and no control request exists anywhere in this file.
import { buildModel, createViewport } from './scene.mjs';
import { HandOverlay } from './hands.mjs';
import { JointChart } from './chart.mjs';

const POLL_MS = 50;
const CAMERA_MS = 200;
const HISTORY_MS = 200;
const STALE_MS = 400;

const state = {
  snapshot: null,
  robot: null,
  hands: null,
  charts: new Map(),
  windowSeconds: 30,
  invert: false,
  body: null,
  bodyModel: null,
  bodyCommanded: null,
  historyRows: [],
  historyCursor: 0,
  historyPending: false,
  canonicalRows: [],
  overlay: null,
  lastSnapshotAt: 0,
  // Stable DOM handles, so a 20 Hz refresh never rebuilds an interactive node.
  jointRows: [],
  pickerGroups: [],
  tablesBuilt: false,
  // Inference latency history for the sparkline.
  inferHistory: [],
};

const element = id => document.getElementById(id);

// A viewer that fails to load must say so. Without this, a missing mesh, an
// unreachable three.js bundle or a browser without WebGL all look identical: the
// page shell appears with every panel empty and no explanation.
function showFatal(message) {
  const banner = element('fatal');
  if (banner) {
    banner.textContent = message;
    banner.hidden = false;
  }
  const badge = element('connection');
  if (badge) {
    badge.textContent = 'viewer failed';
    badge.className = 'badge bad';
  }
  console.error('viewer:', message);
}

function setViewportDiagnostic(message, isBad = false) {
  const diagnostic = element('viewport-diagnostic');
  if (!diagnostic) return;
  diagnostic.textContent = message;
  diagnostic.classList.toggle('bad', isBad);
}

window.addEventListener('error', event => {
  showFatal('load error: ' + (event.message || 'unknown'));
});
window.addEventListener('unhandledrejection', event => {
  const reason = event.reason;
  showFatal('unhandled rejection: ' + (reason?.message ?? String(reason)));
});

function text(value, fallback = 'unavailable') {
  return value === null || value === undefined ? fallback : String(value);
}

function fixed(value, digits = 2) {
  return typeof value === 'number' && Number.isFinite(value)
    ? value.toFixed(digits)
    : null;
}

function ageClass(milliseconds) {
  if (milliseconds === null || milliseconds === undefined) return 'unavailable';
  if (milliseconds < STALE_MS) return '';
  return 'unavailable';
}

const BODY_VIEWS = [
  { key: 'measured', field: 'q', age: 'age_ms', control: 'show-body', model: 'body' },
  { key: 'model', field: 'model_q', age: 'model_age_ms', control: 'show-body-model', model: 'bodyModel' },
  { key: 'commanded', field: 'commanded_q', age: 'commanded_age_ms', control: 'show-body-commanded', model: 'bodyCommanded' },
];

function hasBodyValues(values) {
  return Array.isArray(values) && values.length === 29 && values.some(Number.isFinite);
}

function renderBodyStreams(snapshot) {
  const body = snapshot?.body ?? {};
  for (const stream of BODY_VIEWS) {
    const values = body[stream.field];
    const available = hasBodyValues(values);
    const model = state[stream.model];
    if (model) {
      // Only absolute hardware-order radians enter FK. Missing joints remain
      // null so their branch is hidden, never replaced with a zero pose.
      if (available) model.apply(values.map(value => Number.isFinite(value) ? value : null));
      model.group.visible = available && element(stream.control).checked;
    }
    const availability = element('body-' + stream.key + '-availability');
    availability.textContent = available
      ? 'available (' + values.filter(Number.isFinite).length + '/29)'
      : 'unavailable';
    availability.className = available ? stream.key : 'unavailable';
    const milliseconds = fixed(body[stream.age], 0);
    const age = element('body-' + stream.key + '-age');
    age.textContent = milliseconds === null ? 'unavailable' : milliseconds + ' ms';
    age.className = ageClass(body[stream.age]);
    const source = stream.key === 'measured'
      ? snapshot?.mode === 'demo' ? 'synthetic demo'
        : ['replay', 'recorded-inference'].includes(snapshot?.mode) ? 'recorded observation'
          : snapshot?.mode === 'live' ? 'robot feedback' : 'unavailable'
      : text(stream.key === 'commanded' ? body.commanded_source : body.target_source);
    element('body-' + stream.key + '-source').textContent = source;
  }
  element('body-command-status').textContent = 'DDS command status: '
    + (hasBodyValues(body.commanded_q) ? text(body.command_acknowledgement) : 'unavailable')
    + '. Amber is a successful write, not a preview or acknowledgement of motion.'
    + (snapshot?.status?.operator_paused === true
      ? ' PAUSED: amber arms hold the captured measured pose; blue is the local standing decoder output before the arm hold.'
      : ' Streams have independent sample times; compare the joint charts for tracking lag.');
}

function syncBodyControls() {
  renderBodyStreams(state.snapshot);
  for (const chart of state.charts.values()) {
    for (const stream of BODY_VIEWS) chart.setEnabled(stream.key, element(stream.control).checked);
  }
}

function buildCanonicalTable() {
  const table = element('canonical-body-rows');
  for (let index = 0; index < 29; index += 1) {
    const row = document.createElement('tr');
    const cells = Array.from({ length: 5 }, () => document.createElement('td'));
    cells[0].textContent = String(78 + index);
    cells[1].textContent = String(index);
    cells[2].textContent = 'unavailable';
    cells[3].textContent = 'unavailable';
    cells[4].textContent = 'unknown';
    row.append(...cells);
    table.append(row);
    state.canonicalRows.push({ row, nameCell: cells[2], valueCell: cells[3], activeCell: cells[4] });
  }
}

function renderCanonicalBody(snapshot) {
  const canonical = snapshot?.canonical_body;
  const supported = canonical?.representation === 'raw_canonical_model_output_before_decode'
    && canonical?.source === 'model_output' && canonical?.start === 78 && canonical?.stop === 107;
  const available = supported && canonical.status === 'available'
    && Array.isArray(canonical.values) && canonical.values.length === 29;
  const status = !canonical ? 'unsupported by this service (canonical_body absent; old service)'
    : !supported ? 'unsupported canonical body schema'
      : available ? 'available' : 'unavailable';
  element('canonical-body-status').textContent = status
    + (canonical?.reason ? ': ' + canonical.reason : '');
  element('canonical-body-metadata').textContent = 'source: ' + text(canonical?.source)
    + ' | representation: ' + text(canonical?.representation)
    + ' | normalization: ' + text(canonical?.normalization, 'unknown')
    + ' | unit: ' + text(canonical?.unit, 'unknown')
    + ' | plan row index: ' + text(canonical?.frame_index)
    + ' | time valid: ' + text(canonical?.time_valid)
    + ' | age: ' + (fixed(canonical?.age_ms, 0) === null ? 'unavailable' : fixed(canonical.age_ms, 0) + ' ms');
  const names = supported && Array.isArray(canonical.joint_names) && canonical.joint_names.length === 29
    ? canonical.joint_names : null;
  const mask = supported && Array.isArray(canonical.active_mask) && canonical.active_mask.length === 29
    ? canonical.active_mask : null;
  for (const [index, entry] of state.canonicalRows.entries()) {
    entry.nameCell.textContent = typeof names?.[index] === 'string' ? names[index] : 'unavailable';
    entry.valueCell.textContent = available ? fixed(canonical.values[index], 5) ?? 'unavailable' : 'unavailable';
    const active = mask?.[index];
    entry.activeCell.textContent = active === true ? 'active (raw, not pose)'
      : active === false ? 'inactive / untrained - not pose' : 'unknown';
    entry.row.classList.toggle('inactive', active === false);
  }
}

async function fetchJson(url) {
  const response = await fetch(url, { cache: 'no-store' });
  if (!response.ok) throw new Error(url + ' -> ' + response.status);
  return response.json();
}

// An empty canvas is indistinguishable from a broken one, so say which it is.
function renderViewportNotice(snapshot) {
  const notice = element('viewport-empty');
  if (!notice) return;
  if (BODY_VIEWS.some(stream => hasBodyValues(snapshot?.body?.[stream.field]))) {
    notice.hidden = true;
    notice.textContent = '';
    return;
  }
  // Always rewrite the text: leaving the initial placeholder would claim the
  // page is still waiting even when it knows exactly why nothing is drawn.
  notice.textContent = snapshot === null
    ? 'waiting for the first sample'
    : snapshot?.mode === 'demo'
      ? 'demo is running but has not published a sample yet'
      : 'no body data yet: the page is connected, but this sender has '
        + 'no measured, decoded or commanded 29-joint sample. Start the robot side, or run the viewer with '
        + '--demo to check the page itself.';
  notice.hidden = false;
}

function renderMode(snapshot) {
  const badge = element('mode');
  if (!badge) return;
  const mode = snapshot?.mode;
  element('provenance-note').hidden = true;
  element('published-label').textContent = 'published hand';
  element('infer-note').textContent = 'infer ms · last 120 samples';
  document.querySelector('.joint-table-head').textContent = 'body joints, measured / decoded target / DDS commanded (rad)';
  element('body-stream-note').textContent = 'Green: measured body. Blue: robot-decoded '
    + 'absolute target. Amber: final command successfully written to DDS. All use '
    + 'hardware joint order in radians; unavailable streams stay hidden. The robot '
    + 'decoder is distinct from WLA canonical raw output below, which is never a pose.';
  if (mode === 'demo') {
    badge.textContent = 'SYNTHETIC DEMO';
    badge.className = 'badge demo';
    element('body-stream-note').textContent += ' DEMO: provided samples are synthetic, '
      + 'not robot feedback or evidence of a real DDS write.';
  } else if (mode === 'recorded-inference') {
    badge.textContent = 'REAL INFERENCE / RECORDED INPUT / NOT SENT';
    badge.className = 'badge demo';
    const note = element('provenance-note');
    note.hidden = false;
    note.textContent = 'Body and camera: recorded input, not robot feedback. '
      + 'Hand blue: real model target. Hand amber: local command codec preview, NOT sent. '
      + 'No robot command sockets. Body streams appear only when explicitly supplied.';
    element('published-label').textContent = 'command preview (NOT SENT)';
    element('infer-note').textContent = 'HTTP model-service round trip (not pure GPU time)';
    document.querySelector('.joint-table-head').textContent = 'body joints, recorded input / available streams (rad)';
    element('body-stream-note').textContent += ' Recorded input is not live feedback. '
      + 'Hand command preview is NOT a DDS-written body command.';
    if (!state.recordedPreviewConfigured && state.overlay) {
      state.recordedPreviewConfigured = true;
      element('stream-measured').checked = false;
      element('stream-published').checked = true;
      state.overlay.setEnabled('measured', false);
      state.overlay.setEnabled('published', true);
    }
    if (snapshot.provenance?.error) showFatal(snapshot.provenance.error);
  } else if (mode === 'replay') {
    badge.textContent = 'ROBOT LOG REPLAY';
    badge.className = 'badge demo';
    const note = element('provenance-note');
    note.hidden = false;
    const replay = snapshot.replay ?? {};
    const progress = replay.tick === null || replay.tick === undefined
      ? 'starting'
      : 'tick ' + replay.tick + ' of ' + replay.ticks;
    note.textContent = 'Recorded logs from the robot controller. Old action.csv contains '
      + 'raw decoder action, not an absolute pose. A blue decoded body target appears '
      + 'only when log metadata declares body_model_representation='
      + 'absolute_joint_radians_hardware_order; old logs may show measured body only. '
      + 'No robot is connected. ' + progress
      + (replay.duration_s ? ' · ' + replay.duration_s + ' s' : '') + '.';
    element('body-stream-note').textContent += ' REPLAY: these are recorded streams, '
      + 'not current robot commands.';
  } else if (mode === 'live') {
    badge.textContent = 'live';
    badge.className = 'badge';
  } else {
    badge.textContent = 'mode unknown';
    badge.className = 'badge';
  }
}

function renderStatus(snapshot) {
  const status = snapshot?.status ?? {};
  const rows = [
    ['body heartbeat', text(status.body_state)],
    ['operator pause', status.operator_paused === true ? 'PAUSED: arms / fingers held'
      : status.operator_paused === false ? 'off' : 'unavailable'],
    ['hand agent mode', text(status.hand_agent_mode)],
    ['hand agent fault', status.hand_agent_fault ? text(status.hand_agent_fault) : 'none'],
    ['hand command mode', text(snapshot?.hands?.published?.mode)],
    ['hand target source', text(snapshot?.hands?.published?.target_source)],
    ['body packets', text(status.published_body_packets)],
    ['hand commands', text(status.hand_commands_sent)],
    ['expired rows', text(status.discarded_expired_rows)],
  ];
  element('status-table').innerHTML = rows
    .map(([key, value]) => `<tr><td>${key}</td><td>${value}</td></tr>`)
    .join('');
}

function renderAges(snapshot) {
  const body = fixed(snapshot?.body?.age_ms, 0);
  const hands = fixed(snapshot?.hands?.measured?.age_ms, 0);
  const camera = fixed(snapshot?.camera?.age_ms, 0);
  const token = fixed(snapshot?.token?.age_ms, 0);
  element('ages').innerHTML = [
    ['body', body], ['hands', hands], ['camera', camera], ['token', token],
  ].map(([label, value]) => `<span>${label} ${
    value === null ? 'unavailable' : value + ' ms'}</span>`).join('');
}

function renderToken(snapshot) {
  const token = snapshot?.token ?? {};
  const rows = [
    ['frame index', text(token.frame_index)],
    ['L2 norm', fixed(token.norm, 3) ?? 'unavailable'],
    ['head', Array.isArray(token.head)
      ? token.head.map(value => value.toFixed(2)).join(' ')
      : 'unavailable'],
  ];
  element('token-table').innerHTML = rows
    .map(([key, value]) => `<tr><td>${key}</td><td>${value}</td></tr>`)
    .join('');
}

// Rolling window of inference latencies, drawn as a sparkline. The panel is the
// only place an operator can see whether the model service is keeping up, so it
// shows both the current value and the recent trend.
const INFER_HISTORY_LIMIT = 120;

function renderInference(snapshot) {
  const timing = snapshot?.timing ?? null;
  const rows = [];
  if (timing === null) {
    rows.push(['status', 'no model in this mode']);
  } else {
    rows.push(['phase', text(timing.phase)]);
    rows.push(['infer', timing.infer_ms === null ? 'unavailable'
      : timing.infer_ms.toFixed(1) + ' ms']);
    rows.push(['infer avg', timing.infer_ms_avg === null ? 'unavailable'
      : timing.infer_ms_avg.toFixed(1) + ' ms']);
    rows.push(['prepare', timing.prepare_ms === null ? 'unavailable'
      : timing.prepare_ms.toFixed(1) + ' ms']);
    rows.push(['plan rate', timing.plan_hz === null ? 'unavailable'
      : timing.plan_hz.toFixed(1) + ' Hz']);
    rows.push(['plans', text(timing.plans_accepted)]);
    if (timing.plans_late) rows.push(['late', text(timing.plans_late)]);
  }
  const publish = snapshot?.status?.publish_hz;
  const hand = snapshot?.status?.hand_hz;
  rows.push(['publish rate', publish === null || publish === undefined
    ? 'unavailable' : publish.toFixed(1) + ' Hz']);
  if (hand !== null && hand !== undefined) {
    rows.push(['hand rate', hand.toFixed(1) + ' Hz']);
  }
  element('infer-table').innerHTML = rows
    .map(([key, value]) => `<tr><td>${key}</td><td>${value}</td></tr>`)
    .join('');

  const series = state.inferHistory;
  const current = timing?.infer_ms;
  if (typeof current === 'number' && Number.isFinite(current)) {
    if (series.length === 0 || series[series.length - 1].v !== current) {
      series.push({ v: current });
      if (series.length > INFER_HISTORY_LIMIT) series.shift();
    }
  }
  drawSpark(element('infer-spark'), series.map(point => point.v));
}

// A minimal unlit sparkline: no axes, no labels, just the shape. Numbers are in
// the table above, so the canvas only has to show the trend.
function drawSpark(canvas, values) {
  if (!canvas) return;
  const ratio = Math.min(window.devicePixelRatio || 1, 2);
  const width = canvas.clientWidth || 260;
  const height = canvas.clientHeight || 46;
  if (canvas.width !== Math.round(width * ratio)) {
    canvas.width = Math.round(width * ratio);
    canvas.height = Math.round(height * ratio);
  }
  const context = canvas.getContext('2d');
  context.setTransform(ratio, 0, 0, ratio, 0, 0);
  context.clearRect(0, 0, width, height);
  context.fillStyle = '#111417';
  context.fillRect(0, 0, width, height);
  if (values.length < 2) {
    context.fillStyle = '#5b656f';
    context.font = '10px ui-monospace, monospace';
    context.fillText('no samples yet', 8, height - 8);
    return;
  }
  const low = Math.min(...values);
  const high = Math.max(...values);
  const span = high - low || Math.abs(high) || 1;
  const toX = index => (index / (values.length - 1)) * (width - 4) + 2;
  const toY = value => height - 4 - ((value - low) / span) * (height - 10);

  context.strokeStyle = '#6b9ef5';
  context.lineWidth = 1.4;
  context.beginPath();
  values.forEach((value, index) => {
    const x = toX(index);
    const y = toY(value);
    if (index === 0) context.moveTo(x, y);
    else context.lineTo(x, y);
  });
  context.stroke();

  context.fillStyle = '#8b95a1';
  context.font = '9px ui-monospace, monospace';
  context.fillText(high.toFixed(1), 4, 10);
  context.fillText(low.toFixed(1), 4, height - 2);
}

function renderChannels(snapshot) {
  const order = state.hands?.channels ?? [];
  const measured = snapshot?.hands?.measured ?? {};
  const model = snapshot?.hands?.model ?? {};
  const published = snapshot?.hands?.published ?? {};
  const isPreview = snapshot?.mode === 'recorded-inference';
  const head = ['channel', 'meas L', 'meas R', 'model L', 'model R',
    isPreview ? 'preview L' : 'pub L', isPreview ? 'preview R' : 'pub R'];
  const body = order.map((channel, index) => {
    const cell = (sample, side) => {
      const values = sample?.[side];
      return Array.isArray(values) && Number.isFinite(values[index])
        ? values[index].toFixed(2)
        : 'n/a';
    };
    return `<tr><td>${channel}</td>` + ['left', 'right'].flatMap(side => [
      `<td>${cell(measured, side)}</td>`,
    ]).join('') + ['left', 'right'].flatMap(side => [
      `<td>${cell(model, side)}</td>`,
    ]).join('') + ['left', 'right'].flatMap(side => [
      `<td>${cell(published, side)}</td>`,
    ]).join('') + '</tr>';
  }).join('');
  element('channel-table').innerHTML = '<thead><tr>'
    + head.map(name => `<th>${name}</th>`).join('') + '</tr></thead><tbody>'
    + body + '</tbody>';
}

// Update values in place. Rebuilding this table on every sample destroyed the
// row nodes that a click depends on.
function updateJointTable(snapshot) {
  if (!state.tablesBuilt) return;
  const values = snapshot?.body?.q;
  const velocities = snapshot?.body?.dq;
  const decoded = snapshot?.body?.model_q;
  const commanded = snapshot?.body?.commanded_q;
  for (const [index, entry] of state.jointRows.entries()) {
    entry.positionCell.textContent = Array.isArray(values)
      ? fixed(values[index], 3) ?? 'n/a' : 'n/a';
    entry.velocityCell.textContent = Array.isArray(velocities)
      ? fixed(velocities[index], 3) ?? 'n/a' : 'n/a';
    entry.modelCell.textContent = Array.isArray(decoded)
      ? fixed(decoded[index], 3) ?? 'n/a' : 'n/a';
    entry.commandedCell.textContent = Array.isArray(commanded)
      ? fixed(commanded[index], 3) ?? 'n/a' : 'n/a';
  }
}

// Groups follow BodyJointNames(): 6 left leg, 6 right leg, 3 waist/head,
// 7 left arm, 7 right arm. The order is fixed by the native contract, which the
// asset tests already assert, so indices are safe to name here.
const JOINT_GROUPS = [
  ['left leg', [0, 1, 2, 3, 4, 5]],
  ['right leg', [6, 7, 8, 9, 10, 11]],
  ['waist / head', [12, 13, 14]],
  ['left arm', [15, 16, 17, 18, 19, 20, 21]],
  ['right arm', [22, 23, 24, 25, 26, 27, 28]],
];

function jointName(index) {
  return state.robot?.joint_names?.[index] ?? 'joint ' + index;
}

// Rebuild the picker and the value table once. Afterwards only text and checked
// state change, because replacing these nodes every 50 ms used to swallow clicks:
// a press whose target is swapped out before release never produces a click.
function buildJointTables() {
  const names = state.robot?.joint_names ?? [];
  if (!names.length) return;

  const picker = element('chart-picker');
  picker.replaceChildren();
  state.pickerGroups = [];

  const actionRow = document.createElement('div');
  actionRow.className = 'picker-actions';
  const selectAll = document.createElement('button');
  selectAll.type = 'button';
  selectAll.textContent = 'select all';
  selectAll.addEventListener('click', () => setCharts(names.map((_, i) => i), true));
  const selectNone = document.createElement('button');
  selectNone.type = 'button';
  selectNone.textContent = 'select none';
  selectNone.addEventListener('click', () => setCharts(Array.from(state.charts.keys()), false));
  actionRow.append(selectAll, selectNone);
  picker.append(actionRow);

  for (const [label, indices] of JOINT_GROUPS) {
    const group = document.createElement('div');
    group.className = 'picker-group';

    const head = document.createElement('label');
    head.className = 'picker-group-head';
    const groupBox = document.createElement('input');
    groupBox.type = 'checkbox';
    groupBox.dataset.group = label;
    head.append(groupBox, document.createTextNode(label));
    group.append(head);

    const list = document.createElement('div');
    list.className = 'picker-joints';
    for (const index of indices) {
      if (index >= names.length) continue;
      const item = document.createElement('label');
      const box = document.createElement('input');
      box.type = 'checkbox';
      box.dataset.joint = String(index);
      item.append(box, document.createTextNode(names[index]));
      list.append(item);
    }
    group.append(list);
    picker.append(group);
    state.pickerGroups.push({ label, indices, box: groupBox });
  }

  // Value table: one row per joint, created once.
  const table = element('joint-table');
  table.replaceChildren();
  const thead = document.createElement('thead');
  const headRow = document.createElement('tr');
  for (const title of ['curve', 'joint', 'measured', 'decoded target', 'DDS commanded', 'velocity']) {
    const th = document.createElement('th');
    th.textContent = title;
    headRow.append(th);
  }
  thead.append(headRow);
  const tbody = document.createElement('tbody');
  state.jointRows = [];
  names.forEach((name, index) => {
    const row = document.createElement('tr');
    const pickCell = document.createElement('td');
    pickCell.className = 'pick';
    const box = document.createElement('input');
    box.type = 'checkbox';
    box.dataset.joint = String(index);
    box.setAttribute('aria-label', 'plot ' + name);
    pickCell.append(box);
    const nameCell = document.createElement('td');
    nameCell.textContent = name;
    const positionCell = document.createElement('td');
    positionCell.textContent = 'n/a';
    const velocityCell = document.createElement('td');
    velocityCell.textContent = 'n/a';
    positionCell.className = 'measured';
    const modelCell = document.createElement('td');
    modelCell.className = 'model';
    modelCell.textContent = 'n/a';
    const commandedCell = document.createElement('td');
    commandedCell.className = 'commanded';
    commandedCell.textContent = 'n/a';
    row.append(pickCell, nameCell, positionCell, modelCell, commandedCell, velocityCell);
    tbody.append(row);
    state.jointRows.push({ row, box, positionCell, modelCell, commandedCell, velocityCell });
  });
  table.append(thead, tbody);

  state.tablesBuilt = true;
  syncSelectionUi();
}

// One place that keeps every widget in sync with state.charts.
function syncSelectionUi() {
  const selected = state.charts;
  for (const [index, entry] of state.jointRows.entries()) {
    entry.box.checked = selected.has(index);
    entry.row.classList.toggle('selected', selected.has(index));
  }
  for (const group of state.pickerGroups) {
    const boxes = group.indices
      .map(index => state.jointRows[index])
      .filter(Boolean);
    if (!boxes.length) continue;
    const picked = boxes.filter(entry => entry.box.checked).length;
    group.box.checked = picked === boxes.length;
    group.box.indeterminate = picked > 0 && picked < boxes.length;
  }
  for (const box of document.querySelectorAll('#chart-picker input[data-joint]')) {
    box.checked = selected.has(Number(box.dataset.joint));
  }
  const count = selected.size;
  const label = element('chart-count');
  if (label) {
    label.textContent = count ? count + ' of ' + state.jointRows.length + ' curves'
                              : 'no curves';
  }
}

function removeChart(jointIndex) {
  const chart = state.charts.get(jointIndex);
  if (!chart) return;
  chart.dispose?.();
  chart.canvas?.closest('.chart-card')?.remove();
  state.charts.delete(jointIndex);
  syncSelectionUi();
}

function addChart(jointIndex) {
  if (state.charts.has(jointIndex)) return;
  const name = jointName(jointIndex);
  const card = document.createElement('article');
  card.className = 'chart-card';
  card.dataset.joint = String(jointIndex);
  const header = document.createElement('header');
  const title = document.createElement('span');
  title.textContent = name;
  const remove = document.createElement('button');
  remove.type = 'button';
  remove.textContent = 'remove';
  remove.setAttribute('aria-label', 'remove ' + name + ' curve');
  remove.addEventListener('click', () => setCharts([jointIndex], false));
  header.append(title, remove);
  const canvas = document.createElement('canvas');
  card.append(header, canvas);

  const chart = new JointChart(canvas, {
    jointIndex, jointName: name, windowNs: state.windowSeconds * 1e9,
  });
  chart.card = card;
  chart.canvas = canvas;
  for (const stream of BODY_VIEWS) chart.setEnabled(stream.key, element(stream.control).checked);
  chart.setRows(state.historyRows);

  // Keep the cards in joint order regardless of the order they were picked, so
  // the same selection always looks the same.
  const grid = element('chart-grid');
  const next = Array.from(state.charts.keys()).filter(index => index > jointIndex).sort((a, b) => a - b)[0];
  const before = next === undefined ? null : grid.querySelector(`[data-joint="${next}"]`);
  grid.insertBefore(card, before);
  state.charts.set(jointIndex, chart);
  requestAnimationFrame(() => chart.resize());
}

// Add or remove several curves at once; used by the picker, the group boxes and
// the table.
function setCharts(indices, enabled) {
  for (const index of indices) {
    if (enabled) addChart(index);
    else removeChart(index);
  }
  syncSelectionUi();
  if (state.snapshot) updateJointTable(state.snapshot);
}

async function pollSnapshot() {
  try {
    const snapshot = await fetchJson('/api/snapshot');
    // Ignore an out-of-order response. Polling starts a new request every 50 ms,
    // so a slow reply can land after a newer one; applying it would move the
    // robot backwards for one frame, which reads as shaking.
    if (snapshot.revision <= (state.appliedRevision ?? -1)) return;
    state.appliedRevision = snapshot.revision;
    state.snapshot = snapshot;
    state.lastSnapshotAt = performance.now();
    renderMode(snapshot);
    renderViewportNotice(snapshot);
    renderStatus(snapshot);
    renderAges(snapshot);
    renderToken(snapshot);
    renderInference(snapshot);
    renderChannels(snapshot);
    updateJointTable(snapshot);
    renderBodyStreams(snapshot);
    renderCanonicalBody(snapshot);
    if (state.overlay) {
      state.overlay.update(snapshot, { invertDirection: state.invert });
    }
    const badge = element('connection');
    badge.textContent = 'live';
    badge.className = 'badge ok';
  } catch (error) {
    const badge = element('connection');
    badge.textContent = 'disconnected';
    badge.className = 'badge bad';
  }
}

async function pollHistory() {
  if (state.historyPending) return;
  state.historyPending = true;
  try {
    const history = await fetchJson(`/api/history?after=${state.historyCursor}`);
    if (!Array.isArray(history.rows) || !Number.isSafeInteger(history.cursor)) return;
    if (history.reset || history.cursor < state.historyCursor) state.historyRows = [];
    state.historyRows = state.historyRows.concat(history.rows).slice(-3000);
    state.historyCursor = history.cursor;
    for (const chart of state.charts.values()) chart.setRows(state.historyRows);
  } catch (error) {
    /* the snapshot badge already reports the connection state */
  } finally {
    state.historyPending = false;
  }
}

async function pollCamera() {
  try {
    const response = await fetch('/api/camera', { cache: 'no-store' });
    if (!response.ok) {
      element('camera-note').textContent = 'no frame yet';
      return;
    }
    const blob = await response.blob();
    const image = element('camera');
    const previous = image.dataset.url;
    const url = URL.createObjectURL(blob);
    image.src = url;
    image.style.display = 'block';
    image.dataset.url = url;
    if (previous) URL.revokeObjectURL(previous);
    element('camera-note').textContent = state.snapshot?.mode === 'recorded-inference'
      ? 'recorded input frame (not live)' : 'newest available frame';
  } catch (error) {
    element('camera-note').textContent = 'camera unavailable';
  }
}

function bindControls() {
  element('reset-view').addEventListener('click', () => {
    if (viewport) viewport.resetView(state.body ? state.body.group : null);
  });
  for (const stream of BODY_VIEWS) element(stream.control).addEventListener('change', syncBodyControls);
  element('show-hands').addEventListener('change', event => {
    if (state.overlay) state.overlay.setVisible(event.target.checked);
  });
  for (const key of ['measured', 'model', 'published']) {
    element('stream-' + key).addEventListener('change', event => {
      if (state.overlay) state.overlay.setEnabled(key, event.target.checked);
    });
  }
  element('invert-fingers').addEventListener('change', event => {
    state.invert = event.target.checked;
    if (state.overlay && state.snapshot) {
      state.overlay.update(state.snapshot, { invertDirection: state.invert });
    }
  });
  element('chart-window').addEventListener('change', event => {
    state.windowSeconds = Number(event.target.value);
    for (const chart of state.charts.values()) chart.setWindow(state.windowSeconds);
  });
  element('clear-charts').addEventListener('click', () => {
    setCharts(Array.from(state.charts.keys()), false);
  });

  // One delegated listener per widget, bound once. Checkbox change events do not
  // depend on the press and release landing on the same node, so a refresh
  // between them cannot swallow the interaction.
  element('chart-picker').addEventListener('change', event => {
    const box = event.target;
    if (!(box instanceof HTMLInputElement) || box.type !== 'checkbox') return;
    if (box.dataset.joint !== undefined) {
      setCharts([Number(box.dataset.joint)], box.checked);
      return;
    }
    const group = state.pickerGroups.find(entry => entry.label === box.dataset.group);
    if (group) setCharts(group.indices, box.checked);
  });

  element('joint-table').addEventListener('change', event => {
    const box = event.target;
    if (!(box instanceof HTMLInputElement) || box.dataset.joint === undefined) return;
    setCharts([Number(box.dataset.joint)], box.checked);
  });

  // Clicking the name is a shortcut for the checkbox beside it.
  element('joint-table').addEventListener('click', event => {
    const row = event.target.closest('tr');
    if (!row || event.target instanceof HTMLInputElement) return;
    const box = row.querySelector('input[data-joint]');
    if (!box) return;
    box.checked = !box.checked;
    setCharts([Number(box.dataset.joint)], box.checked);
  });
}

let viewport = null;

async function requireAsset(url) {
  const response = await fetch(url, { cache: 'no-store' });
  if (!response.ok) {
    throw new Error(url + ' -> HTTP ' + response.status
      + ' (copy assets/viewer and tools/viewer_static to the host)');
  }
  return response;
}

async function startThreeDimensional() {
  await requireAsset('/assets/vendor/three.bundle.js');
  const [robot, hands] = await Promise.all([
    fetchJson('/assets/robot.json'),
    fetchJson('/assets/hands.json'),
  ]);
  state.robot = robot;
  state.hands = hands;
  state.body = await buildModel(robot, {
    color: [0.36, 0.83, 0.61],
    onProgress: (done, total) => setViewportDiagnostic(
      '3D loading meshes ' + done + '/' + total),
  });
  state.body.group.visible = false;
  viewport.add(state.body.group);
  // Both overlays share parsed geometry; only absolute radian streams are
  // applied, independent of mode and of the availability of measured feedback.
  state.bodyModel = await buildModel(robot, {
    geometries: state.body.geometries, color: [0.42, 0.62, 0.95], opacity: 0.45,
  });
  state.bodyModel.group.visible = false;
  viewport.add(state.bodyModel.group);
  state.bodyCommanded = await buildModel(robot, {
    geometries: state.body.geometries, color: [0.95, 0.71, 0.32], opacity: 0.30,
    wireframe: true,
  });
  state.bodyCommanded.group.visible = false;
  viewport.add(state.bodyCommanded.group);
  // The box is drawn for diagnosis only; the camera uses the reviewed home view
  // so no bounds arithmetic can blank the scene.
  // Expose the reference geometry only during synchronous bounds calculation;
  // the animation loop must never display a zero-initialized stand-in sample.
  state.body.group.visible = true;
  const framed = viewport.bounds(state.body.group);
  state.body.group.visible = false;
  viewport.home();
  state.overlay = await new HandOverlay(viewport, hands, robot, state.body.nodes).build();
  const loadedMeshes = state.body.meshCount;
  const size = state.body.size;
  setViewportDiagnostic(
    '3D meshes=' + loadedMeshes + '/' + state.body.nodes.length
      + ' size=' + [size.x, size.y, size.z].map(value => value.toFixed(2)).join('x'),
    loadedMeshes === 0);
  console.info('viewer: meshes=' + loadedMeshes + ' bodies=' + state.body.nodes.length
    + ' extent=' + size.x.toFixed(2) + 'x' + size.y.toFixed(2) + 'x'
    + size.z.toFixed(2) + ' m');
  console.info('viewer: frame=' + (framed ? 'ok' : 'empty')
    + ' camera=' + viewport.camera.position.toArray().map(value => value.toFixed(2)).join(',')
    + ' target=' + viewport.controls.target.toArray().map(value => value.toFixed(2)).join(','));
  // Inspect one real mesh so an invisible-but-loaded model can be diagnosed
  // without browser developer tools.
  let probe = 'no mesh';
  for (const node of state.body.nodes) {
    const child = node.children[0];
    if (child) {
      const attributes = child.geometry?.attributes ?? {};
      probe = 'v=' + (attributes.position?.count ?? 0)
        + ' n=' + (attributes.normal?.count ?? 0)
        + ' mat=' + (child.material?.type ?? '?')
        + ' op=' + (child.material?.opacity ?? '?')
        + ' vis=' + child.visible + '/' + node.visible + '/' + state.body.group.visible;
      break;
    }
  }
  if (framed) {
    setViewportDiagnostic('3D meshes=' + loadedMeshes + ' size='
      + [size.x, size.y, size.z].map(value => value.toFixed(2)).join('x')
      + ' cam=' + viewport.camera.position.toArray()
        .map(value => value.toFixed(1)).join(',') + ' | ' + probe, loadedMeshes === 0);
  }
  if (loadedMeshes === 0) {
    showFatal('no body mesh loaded: /assets/meshes/**/*.STL.gz is missing on the host');
  } else if (!framed) {
    setViewportDiagnostic('3D meshes=' + loadedMeshes + ' but frame bounds are empty', true);
    showFatal('body meshes loaded, but their world bounds are empty; check mesh transforms');
  } else if (size.y < 0.2) {
    // A real G1 is about 1.3 m tall on its vertical axis. A tiny vertical
    // extent means the up axis or the mesh scale is wrong, which would have
    // looked like an empty scene.
    showFatal('the 3D model is only ' + size.y.toFixed(2)
      + ' m tall on its vertical axis, so it cannot be framed correctly');
  }
  return true;
}

async function start() {
  buildCanonicalTable();
  renderCanonicalBody(null);
  renderBodyStreams(null);
  bindControls();

  // The tables, camera and curves are plain DOM and must survive a 3D failure.
  try {
    viewport = createViewport(element('viewport'));
    await startThreeDimensional();
  } catch (error) {
    const notice = element('viewport-empty');
    if (notice) {
      notice.hidden = false;
      notice.textContent = '3D unavailable: ' + error.message
        + ' - the camera and curves below still work.';
    }
    showFatal('3D unavailable: ' + error.message);
    // The joint table needs only the joint names; fetch them even without three.js.
    if (!state.robot) {
      try {
        state.robot = await fetchJson('/assets/robot.json');
      } catch (assetError) {
        showFatal('robot.json could not be read: ' + assetError.message);
      }
    }
  }
  if (state.robot) {
    buildJointTables();
    // A small default set: one joint per limb reads at a glance without filling
    // the page. Everything else is one click away.
    setCharts([3, 9, 12, 18, 25], true);
  }

  setInterval(pollSnapshot, POLL_MS);
  setInterval(pollHistory, HISTORY_MS);
  setInterval(pollCamera, CAMERA_MS);
  window.addEventListener('resize', () => {
    for (const chart of state.charts.values()) chart.resize();
    drawSpark(element('infer-spark'), state.inferHistory.map(point => point.v));
  });
  pollSnapshot();
  pollHistory();
  pollCamera();
}

start().catch(error => showFatal(error.message));
