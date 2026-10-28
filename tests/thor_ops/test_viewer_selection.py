"""Curve selection must work through the real widgets, not just in principle.

The failure this guards is subtle: the joint table used to be rebuilt with
innerHTML on every 20 Hz sample, and a click handler ignored the event whenever
any mouse movement had been seen. Both made selection silently do nothing, which
is invisible to a test that only inspects the source. This file therefore drives
the actual page in a headless browser and reads back the chart grid.
"""
import shutil
from pathlib import Path
import subprocess
import sys
import threading
import time

import pytest

ROOT = Path(__file__).resolve().parents[2]
STATIC = ROOT / 'scripts/viewer_static'
CHROME = shutil.which('google-chrome') or shutil.which('chromium')

DRIVER = r'''
const wait = ms => new Promise(resolve => setTimeout(resolve, ms));
const steps = [];
const check = (name, ok, detail) => steps.push({ name, ok, detail: String(detail) });

const picker = document.getElementById('chart-picker');
const grid = document.getElementById('chart-grid');

for (let attempt = 0; attempt < 100; attempt += 1) {
  if (picker.querySelectorAll('input[data-joint]').length) break;
  await wait(100);
}

const boxes = Array.from(picker.querySelectorAll('input[data-joint]'));
check('picker lists every joint', boxes.length === 29, boxes.length);
check('a default set is plotted', grid.children.length === 5, grid.children.length);

const fire = box => box.dispatchEvent(new Event('change', { bubbles: true }));
boxes[0].checked = true;
fire(boxes[0]);
check('ticking a joint adds its curve', grid.children.length === 6, grid.children.length);

boxes[0].checked = false;
fire(boxes[0]);
check('unticking removes it', grid.children.length === 5, grid.children.length);

const legGroup = picker.querySelector('input[data-group="left leg"]');
legGroup.checked = true;
fire(legGroup);
const legCards = Array.from(grid.children).filter(card => Number(card.dataset.joint) < 6);
check('a group box plots its joints', legCards.length === 6, legCards.length);

document.getElementById('clear-charts').click();
check('clear all empties the grid', grid.children.length === 0, grid.children.length);
check('clear all unticks every box', boxes.every(box => !box.checked), '');

document.querySelector('.picker-actions button').click();
const order = Array.from(grid.children).map(card => Number(card.dataset.joint));
check('select all plots every curve', order.length === 29, order.length);
check('cards stay in joint order',
  order.every((value, index) => index === 0 || order[index - 1] < value), '');

// The value table must keep its rows across many samples: rebuilding them was
// what swallowed clicks in the first place.
const firstRow = document.querySelector('#joint-table tbody tr');
await wait(600);
const stillThere = document.querySelector('#joint-table tbody tr');
check('joint rows survive live samples', firstRow === stillThere, '');

const failures = steps.filter(step => !step.ok);
const report = document.createElement('pre');
report.id = 'selftest-result';
report.textContent = 'SELFTEST ' + (failures.length ? 'FAIL' : 'PASS') + '\n'
  + steps.map(step => (step.ok ? 'ok   ' : 'FAIL ') + step.name
      + (step.detail ? ' [' + step.detail + ']' : '')).join('\n');
document.body.append(report);
'''


def load_viewer():
    import importlib.util
    specification = importlib.util.spec_from_file_location(
        'md_wla_viewer_selection', ROOT / 'scripts/md_wla_viewer.py')
    module = importlib.util.module_from_spec(specification)
    specification.loader.exec_module(module)
    return module


@pytest.mark.skipif(CHROME is None, reason='no Chrome or Chromium available')
def test_joint_curves_can_be_selected_and_removed_in_the_real_page():
    viewer = load_viewer()
    page = STATIC / '_selftest.html'
    driver = STATIC / '_selftest.mjs'
    html = (STATIC / 'index.html').read_text()
    page.write_text(html.replace(
        '</body>', '<script type="module" src="/static/_selftest.mjs"></script>\n</body>'))
    driver.write_text(DRIVER)

    store = viewer.ViewerStore(mode='demo')
    server = viewer.ViewerServer(store, port=0, bind='127.0.0.1').start()
    threading.Thread(target=viewer.demo_feed,
                     kwargs={'store': store, 'duration_s': 60}, daemon=True).start()
    try:
        time.sleep(2)
        result = subprocess.run([
            CHROME, '--headless=new', '--no-sandbox', '--disable-dev-shm-usage',
            '--enable-unsafe-swiftshader', '--use-gl=angle', '--use-angle=swiftshader',
            '--virtual-time-budget=20000', '--dump-dom',
            f'http://127.0.0.1:{server.port}/static/_selftest.html',
        ], capture_output=True, text=True, timeout=180)
        dom = result.stdout
    finally:
        server.close()
        page.unlink(missing_ok=True)
        driver.unlink(missing_ok=True)

    start = dom.find('SELFTEST ')
    assert start >= 0, 'the page never produced a selftest report'
    report = dom[start:start + 1200]
    assert report.startswith('SELFTEST PASS'), report
    for line in report.splitlines()[1:]:
        if line.strip():
            assert line.startswith('ok'), line


def test_the_picker_and_driver_are_not_shipped_with_the_page():
    assert not (STATIC / '_selftest.html').exists()
    assert not (STATIC / '_selftest.mjs').exists()
    html = (STATIC / 'index.html').read_text()
    assert '_selftest' not in html


def test_the_interactive_table_is_never_rebuilt_from_html():
    """Refreshing the table must update cells, not replace rows."""
    app = (STATIC / 'app.mjs').read_text()
    update = app.split('function updateJointTable')[1].split('\nfunction ')[0]
    assert 'innerHTML' not in update
    assert 'textContent' in update
    # Selection must be checkbox-driven, so a press and a release need not land
    # on the same node.
    assert "addEventListener('change'" in app
    assert 'dragged' not in app


def test_the_picker_groups_cover_every_joint_once():
    """Every joint needs exactly one home in the picker, or some are unreachable."""
    import re
    app = (STATIC / 'app.mjs').read_text()
    block = app.split('const JOINT_GROUPS = [')[1].split('\n];')[0]
    covered = []
    for label, body in re.findall(r"\['([^']+)',\s*\[([^\]]*)\]\]", block):
        indices = [int(value) for value in body.replace(' ', '').split(',') if value]
        assert indices, label
        covered.extend(indices)
    assert sorted(covered) == list(range(29))
    assert len(covered) == len(set(covered))


def test_the_page_distinguishes_robot_targets_from_canonical_raw_slots():
    """Three physical poses must not be confused with raw WLA slot values."""
    page = (STATIC / 'index.html').read_text()
    assert 'id="body-stream-note"' in page
    assert 'body measured' in page
    assert 'body decoded target' in page
    assert 'body DDS commanded' in page
    assert 'hands (3 streams)' in page
    app = (STATIC / 'app.mjs').read_text()
    assert 'body-stream-note' in app
    assert 'decoded on the robot' in page
    assert 'canonical' in page
    assert 'unknown normalization' in page
