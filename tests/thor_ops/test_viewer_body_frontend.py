"""Pure Node checks for body overlays, canonical raw output and chart gaps.

No browser, backend, WebGL or deployment assets are required. A small DOM stand-in
lets the real page renderers run without starting polling or importing three.js.
"""

from pathlib import Path
import shutil
import subprocess

import pytest


ROOT = Path(__file__).resolve().parents[2]
NODE = shutil.which('node')
pytestmark = pytest.mark.skipif(NODE is None, reason='node is not installed')


def run_node(source):
    result = subprocess.run(
        [NODE, '--input-type=module', '-e', source],
        cwd=ROOT, capture_output=True, text=True, timeout=30,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_three_body_chart_streams_share_axes_but_not_gaps():
    run_node(r'''
import assert from 'node:assert/strict';
import { BODY_STREAMS, GAP_NS, JointChart, limitsFor, seriesFromRows }
  from './scripts/viewer_static/chart.mjs';

const strokes = [];
let path = [];
const context = {
  clearRect() { strokes.length = 0; },
  fillRect() {}, fillText() {}, setTransform() {},
  beginPath() { path = []; },
  moveTo(horizontal, vertical) { path.push(['move', horizontal, vertical]); },
  lineTo(horizontal, vertical) { path.push(['line', horizontal, vertical]); },
  stroke() { strokes.push({ color: this.strokeStyle, path: [...path] }); },
};
const chart = new JointChart({
  clientWidth: 320, clientHeight: 90, getContext: () => context,
});
const rows = [
  { t: 0, q: [0], model_q: [10], commanded_q: [20] },
  { t: GAP_NS / 2, q: [null], model_q: [11], commanded_q: [21] },
  { t: GAP_NS, q: [2], model_q: [12], commanded_q: null },
  { t: GAP_NS * 3, q: [3], model_q: [13], commanded_q: [23] },
];
chart.setRows(rows);
const streamPath = key => strokes.find(stroke =>
  stroke.color === BODY_STREAMS.find(stream => stream.key === key).color)?.path;
assert.deepEqual(streamPath('measured').map(point => point[0]), ['move', 'move', 'move']);
assert.deepEqual(streamPath('model').map(point => point[0]), ['move', 'line', 'line', 'move']);
assert.deepEqual(streamPath('commanded').map(point => point[0]), ['move', 'line', 'move']);

const limits = limitsFor(BODY_STREAMS.flatMap(stream => seriesFromRows(rows, 0, stream.field)));
for (const [streamIndex, stream] of BODY_STREAMS.entries()) {
  const firstPoint = streamPath(stream.key)[0];
  assert.equal(firstPoint[1], streamPath('measured')[0][1], 'shared time axis');
  const expectedVertical = 90 - ((streamIndex * 10 - limits[0]) / (limits[1] - limits[0])) * 78 - 6;
  assert.equal(firstPoint[2], expectedVertical, 'shared radian axis');
}
assert.deepEqual(seriesFromRows([
  { t: 0 }, { t: 1, q: [null] }, { t: 2, q: [NaN] }, { t: 3, q: [0] },
], 0).map(point => point.value), [null, null, null, 0]);
assert.equal(limitsFor([{ value: NaN }, { value: null }]), null);

const independentlyTimed = [
  { t: 1000, q: [1], q_t: 900, model_q: [2], model_q_t: 700 },
  { t: 1010, q: [3], q_t: 1000, model_q: [2], model_q_t: 700 },
  { t: 1020, q: [3], q_t: 1000, model_q: null, model_q_t: null },
];
assert.deepEqual(seriesFromRows(independentlyTimed, 0),
  [{ t: 900, value: 1 }, { t: 1000, value: 3 }]);
assert.deepEqual(seriesFromRows(independentlyTimed, 0, 'model_q'),
  [{ t: 700, value: 2 }, { t: 1020, value: null }]);

chart.setEnabled('model', false);
assert.equal(streamPath('model'), undefined);
assert.ok(streamPath('measured'));
assert.ok(streamPath('commanded'));
chart.setEnabled('measured', false);
chart.setEnabled('commanded', false);
assert.equal(strokes.filter(stroke => BODY_STREAMS.some(stream => stream.color === stroke.color)).length, 0);

chart.setEnabled('measured', true);
chart.setWindow(1);
chart.setRows([{ t: 0, q: [9999] }, { t: 2e9, q: [1] }, { t: 2.5e9, q: [2] }]);
assert.deepEqual(streamPath('measured').map(point => point[0]), ['move', 'line']);
assert.ok(streamPath('measured')[0][2] > 70, 'old outlier must not distort the visible range');
''')


PAGE_HARNESS = r'''
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';

class FakeElement {
  constructor() {
    this.children = [];
    this.dataset = {};
    this.textContent = '';
    this.checked = false;
    this.classes = new Set();
    this.classList = { toggle: (name, enabled) => {
      if (enabled) this.classes.add(name);
      else this.classes.delete(name);
    } };
  }
  append(...children) { this.children.push(...children); }
  replaceChildren(...children) { this.children = children; }
  setAttribute() {}
  addEventListener() {}
}

const elements = new Map();
const html = fs.readFileSync('./scripts/viewer_static/index.html', 'utf8');
for (const match of html.matchAll(/<[^>]*\bid="([^"]+)"[^>]*>/g)) {
  const element = new FakeElement();
  element.checked = /\bchecked\b/.test(match[0]);
  elements.set(match[1], element);
}
const get = identifier => {
  assert.ok(elements.has(identifier), 'page must supply #' + identifier);
  return elements.get(identifier);
};
const document = {
  getElementById: get,
  createElement: () => new FakeElement(),
  createTextNode: text => text,
  querySelectorAll: () => [],
  querySelector: () => new FakeElement(),
};
const app = fs.readFileSync('./scripts/viewer_static/app.mjs', 'utf8')
  .replace(/^import .*;\n/gm, '')
  .replace(/^start\(\)\.catch\(.*\);\s*$/m, '');
const sandbox = { document, console, window: { addEventListener() {} } };
vm.createContext(sandbox);
vm.runInContext(app + `
globalThis.viewer = {
  state, buildCanonicalTable, renderCanonicalBody, renderBodyStreams,
  renderViewportNotice, renderMode, syncBodyControls, buildJointTables, updateJointTable,
};`, sandbox);
const viewer = sandbox.viewer;
const model = () => ({ group: { visible: false }, applied: [], apply(values) { this.applied.push(values); } });
viewer.state.body = model();
viewer.state.bodyModel = model();
viewer.state.bodyCommanded = model();
'''


def test_paused_overlay_explains_why_decoder_and_held_arm_targets_differ():
    run_node(PAGE_HARNESS + r'''
const snapshot = {
  body: { q: Array(29).fill(0.1), model_q: Array(29).fill(0.3),
    commanded_q: Array(29).fill(0.1) },
  status: { operator_paused: true },
};
viewer.renderBodyStreams(snapshot);
assert.match(get('body-command-status').textContent,
  /PAUSED: amber arms hold the captured measured pose; blue is the local standing decoder output/);
snapshot.status.operator_paused = false;
viewer.renderBodyStreams(snapshot);
assert.doesNotMatch(get('body-command-status').textContent, /PAUSED/);
''')


def test_canonical_raw_rows_never_become_joint_poses_or_invent_mask_values():
    run_node(PAGE_HARNESS + r'''
viewer.buildCanonicalTable();
const rows = [...get('canonical-body-rows').children];
assert.equal(rows.length, 29);
assert.equal(rows[0].children[0].textContent, '78');
assert.equal(rows[28].children[0].textContent, '106');
viewer.renderCanonicalBody({});
assert.match(get('canonical-body-status').textContent, /unsupported.*old service/);
assert.ok(rows.every(row => row.children[3].textContent === 'unavailable'));
assert.ok(rows.every(row => row.children[4].textContent === 'unknown'));

const canonical = {
  values: Array(29).fill(0), active_mask: Array(29).fill(false), joint_names: null,
  representation: 'raw_canonical_model_output_before_decode', normalization: 'unknown',
  unit: 'unknown', start: 78, stop: 107,
  source: 'model_output', frame_index: 0, age_ms: 0, status: 'available', reason: null,
};
canonical.values[1] = null;
canonical.active_mask[2] = true;
viewer.renderCanonicalBody({ canonical_body: canonical });
assert.equal(rows[0].children[3].textContent, '0.00000', 'real zero is not missing');
assert.equal(rows[1].children[3].textContent, 'unavailable');
assert.equal(rows[0].children[2].textContent, 'unavailable', 'no invented hardware joint identity');
assert.match(rows[0].children[4].textContent, /inactive \/ untrained - not pose/);
assert.match(rows[2].children[4].textContent, /active \(raw, not pose\)/);
assert.match(get('canonical-body-metadata').textContent,
  /representation: raw_canonical_model_output_before_decode.*normalization: unknown.*unit: unknown.*plan row index: 0.*age: 0 ms/);

canonical.status = 'unavailable';
canonical.values = null;
canonical.active_mask = null;
canonical.unit = 'unknown';
canonical.age_ms = null;
canonical.reason = 'output not exported';
viewer.renderCanonicalBody({ canonical_body: canonical });
assert.match(get('canonical-body-status').textContent, /unavailable: output not exported/);
assert.match(get('canonical-body-metadata').textContent, /unit: unknown.*age: unavailable/);
assert.ok(rows.every(row => row.children[3].textContent === 'unavailable'));
assert.ok(rows.every(row => row.children[4].textContent === 'unknown'));
assert.equal(get('canonical-body-rows').children[0], rows[0], 'stable raw rows');

canonical.status = 'available';
canonical.values = Array(29).fill(999);
canonical.representation = 'absolute_radians';
viewer.renderCanonicalBody({ canonical_body: canonical });
assert.match(get('canonical-body-status').textContent, /unsupported canonical/);
assert.ok(rows.every(row => row.children[3].textContent === 'unavailable'));
for (const key of ['body', 'bodyModel', 'bodyCommanded']) {
  assert.equal(viewer.state[key].applied.length, 0, 'canonical values must never enter FK');
}
''')


def test_body_streams_remain_independent_and_joint_dom_is_stable():
    run_node(PAGE_HARNESS + r'''
const body = {
  q: null, model_q: Array(29).fill(1.25), commanded_q: Array(29).fill(1.5),
  age_ms: null, model_age_ms: 12, commanded_age_ms: null,
  target_source: 'thor_token', commanded_source: 'local_reference',
  command_acknowledgement: 'dds_write_accepted_not_actuator_ack',
};
body.commanded_q[4] = null;
const snapshot = { mode: 'live', body };
viewer.state.snapshot = snapshot;
viewer.renderBodyStreams(snapshot);
assert.equal(viewer.state.body.group.visible, false);
assert.equal(viewer.state.bodyModel.group.visible, true);
assert.equal(viewer.state.bodyCommanded.group.visible, true);
assert.equal(viewer.state.bodyCommanded.applied[0][4], null);
assert.equal(get('body-measured-availability').textContent, 'unavailable');
assert.equal(get('body-model-availability').textContent, 'available (29/29)');
assert.equal(get('body-commanded-availability').textContent, 'available (28/29)');
assert.equal(get('body-model-source').textContent, 'thor_token');
assert.equal(get('body-commanded-source').textContent, 'local_reference');
assert.match(get('body-command-status').textContent, /dds_write_accepted_not_actuator_ack/);
assert.equal(get('body-model-age').textContent, '12 ms');
assert.equal(get('body-commanded-age').textContent, 'unavailable');
viewer.renderViewportNotice(snapshot);
assert.equal(get('viewport-empty').hidden, true, 'decoded-only feed is not an empty viewport');

const enabled = new Map();
viewer.state.charts.set(0, { setEnabled: (key, value) => enabled.set(key, value) });
get('show-body-model').checked = false;
viewer.syncBodyControls();
assert.equal(viewer.state.bodyModel.group.visible, false);
assert.equal(viewer.state.bodyCommanded.group.visible, true);
assert.equal(enabled.get('model'), false);
assert.equal(enabled.get('commanded'), true);
body.commanded_q = null;
viewer.renderBodyStreams(snapshot);
assert.equal(viewer.state.bodyCommanded.group.visible, false, 'missing stream hides old pose');
assert.equal(get('body-commanded-availability').textContent, 'unavailable');
body.model_q = Array(29).fill(null);
viewer.renderBodyStreams(snapshot);
viewer.renderViewportNotice(snapshot);
assert.equal(viewer.state.bodyModel.group.visible, false);
assert.equal(get('viewport-empty').hidden, false);

viewer.state.charts.clear();
viewer.state.robot = { joint_names: Array.from({ length: 29 }, (_, index) => 'joint_' + index) };
viewer.buildJointTables();
const entry = viewer.state.jointRows[0];
const row = entry.row;
body.q = Array(29).fill(null);
body.model_q = Array(29).fill(0);
body.commanded_q = null;
for (let sample = 0; sample < 20; sample += 1) viewer.updateJointTable(snapshot);
assert.equal(viewer.state.jointRows[0].row, row);
assert.equal(entry.positionCell.textContent, 'n/a');
assert.equal(entry.modelCell.textContent, '0.000');
assert.equal(entry.commandedCell.textContent, 'n/a');
assert.equal(viewer.state.jointRows.length, 29);

viewer.renderMode({ mode: 'live' });
assert.match(get('body-stream-note').textContent, /robot-decoded/);
assert.match(get('body-stream-note').textContent, /WLA canonical raw.*never a pose/);
assert.doesNotMatch(get('body-stream-note').textContent, /cannot be shown|only mode/);
viewer.renderMode({ mode: 'replay', replay: {} });
assert.match(get('provenance-note').textContent, /Old action.csv contains raw decoder action, not an absolute pose/);
assert.match(get('provenance-note').textContent,
  /body_model_representation=absolute_joint_radians_hardware_order/);
assert.match(get('provenance-note').textContent, /old logs may show measured body only/);
''')
