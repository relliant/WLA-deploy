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
  selectedJoints: new Set(),
  windowSeconds: 30,
  invert: false,
  body: null,
  overlay: null,
  lastSnapshotAt: 0,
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

async function fetchJson(url) {
  const response = await fetch(url, { cache: 'no-store' });
  if (!response.ok) throw new Error(url + ' -> ' + response.status);
  return response.json();
}

// An empty canvas is indistinguishable from a broken one, so say which it is.
function renderViewportNotice(snapshot) {
  const notice = element('viewport-empty');
  if (!notice) return;
  if (snapshot?.has_body === true) {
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
      : 'no measured body data yet: the page is connected, but this sender has '
        + 'no body/29-joint sample. Start the robot side, or run the viewer with '
        + '--demo to check the page itself.';
  notice.hidden = false;
}

function renderMode(snapshot) {
  const badge = element('mode');
  if (!badge) return;
  const mode = snapshot?.mode;
  if (mode === 'demo') {
    badge.textContent = 'SYNTHETIC DEMO';
    badge.className = 'badge demo';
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

function renderChannels(snapshot) {
  const order = state.hands?.channels ?? [];
  const measured = snapshot?.hands?.measured ?? {};
  const model = snapshot?.hands?.model ?? {};
  const published = snapshot?.hands?.published ?? {};
  const head = ['channel', 'meas L', 'meas R', 'model L', 'model R', 'pub L', 'pub R'];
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

function renderJointTable(snapshot) {
  const names = state.robot?.joint_names ?? [];
  const values = snapshot?.body?.q;
  const table = element('joint-table');
  const head = '<thead><tr><th>joint</th><th>measured</th><th>velocity</th></tr></thead>';
  const rows = names.map((name, index) => {
    const position = Array.isArray(values) ? fixed(values[index], 3) : null;
    const velocity = Array.isArray(snapshot?.body?.dq) ? fixed(snapshot.body.dq[index], 3) : null;
    const selected = state.selectedJoints.has(index) ? ' class="selected"' : '';
    return `<tr${selected} data-joint="${index}"><td>${name}</td>`
      + `<td>${position ?? 'n/a'}</td><td>${velocity ?? 'n/a'}</td></tr>`;
  }).join('');
  table.innerHTML = head + `<tbody>${rows}</tbody>`;
}

function addChart(jointIndex) {
  if (state.charts.has(jointIndex)) return;
  const name = state.robot?.joint_names?.[jointIndex] ?? String(jointIndex);
  const card = document.createElement('div');
  card.className = 'chart-card';
  card.innerHTML = `<header><span>${name}</span><button type="button">remove</button></header>`
    + '<canvas></canvas>';
  const canvas = card.querySelector('canvas');
  const chart = new JointChart(canvas, {
    jointIndex, jointName: name, windowNs: state.windowSeconds * 1e9,
  });
  card.querySelector('button').addEventListener('click', () => {
    state.charts.delete(jointIndex);
    state.selectedJoints.delete(jointIndex);
    card.remove();
    renderJointTable(state.snapshot);
  });
  element('chart-grid').appendChild(card);
  state.charts.set(jointIndex, chart);
  requestAnimationFrame(() => chart.resize());
}

function toggleChart(jointIndex) {
  if (state.charts.has(jointIndex)) {
    const card = element('chart-grid').children[Array.from(state.charts.keys()).indexOf(jointIndex)];
    if (card) card.querySelector('button').click();
    return;
  }
  state.selectedJoints.add(jointIndex);
  addChart(jointIndex);
  renderJointTable(state.snapshot);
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
    renderChannels(snapshot);
    renderJointTable(snapshot);
    if (state.body && Array.isArray(snapshot?.body?.q)) {
      state.body.apply(snapshot.body.q);
      state.body.group.visible = element('show-body').checked;
    } else if (state.body) {
      // Hide rather than draw a guessed pose, and let the notice explain why.
      state.body.group.visible = false;
    }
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
  try {
    const history = await fetchJson('/api/history?after=0');
    for (const chart of state.charts.values()) chart.setRows(history.rows);
  } catch (error) {
    /* the snapshot badge already reports the connection state */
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
    element('camera-note').textContent = 'newest available frame';
  } catch (error) {
    element('camera-note').textContent = 'camera unavailable';
  }
}

function bindControls() {
  element('reset-view').addEventListener('click', () => {
    if (viewport) viewport.resetView(state.body ? state.body.group : null);
  });
  element('show-body').addEventListener('change', event => {
    if (state.body) state.body.group.visible = event.target.checked;
  });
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
    for (const index of Array.from(state.charts.keys())) {
      const card = element('chart-grid').children[0];
      if (card) card.querySelector('button').click();
    }
    state.charts.clear();
    state.selectedJoints.clear();
  });
  let dragged = false;
  element('joint-table').addEventListener('click', event => {
    const row = event.target.closest('tr[data-joint]');
    if (!row || dragged) return;
    toggleChart(Number(row.dataset.joint));
  });
  element('joint-table').addEventListener('mousedown', () => { dragged = false; });
  element('joint-table').addEventListener('mousemove', () => { dragged = true; });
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
    onProgress: (done, total) => setViewportDiagnostic(
      '3D loading meshes ' + done + '/' + total),
  });
  viewport.add(state.body.group);
  // The box is drawn for diagnosis only; the camera uses the reviewed home view
  // so no bounds arithmetic can blank the scene.
  const framed = viewport.bounds(state.body.group);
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
  if (state.robot) addChart(0);

  setInterval(pollSnapshot, POLL_MS);
  setInterval(pollHistory, HISTORY_MS);
  setInterval(pollCamera, CAMERA_MS);
  window.addEventListener('resize', () => {
    for (const chart of state.charts.values()) chart.resize();
  });
  pollSnapshot();
  pollHistory();
  pollCamera();
}

start().catch(error => showFatal(error.message));
