"""Viewer HTTP surface: read-only by construction, correct types, safe paths.

The most important assertions here are negative ones. The page is a monitoring
surface, so every mutating verb must be refused and no route may exist that could
publish a token or a hand command.
"""
import importlib.util
import json
from pathlib import Path
import threading
import urllib.error
import urllib.request

import pytest

ROOT = Path(__file__).resolve().parents[2]
VIEWER = ROOT / 'scripts/md_wla_viewer.py'
ASSETS = ROOT / 'assets/viewer'


def load_module():
    specification = importlib.util.spec_from_file_location('md_wla_viewer_http', VIEWER)
    module = importlib.util.module_from_spec(specification)
    specification.loader.exec_module(module)
    return module


requires_assets = pytest.mark.skipif(
    not (ASSETS / 'robot.json').is_file(),
    reason='run src/md_wla_deploy_kit/prepare_viewer_assets.py first')


@pytest.fixture()
def serving(tmp_path):
    viewer = load_module()
    static = tmp_path / 'static'
    static.mkdir()
    (static / 'index.html').write_text('<html><body>viewer</body></html>')
    (static / 'app.mjs').write_text('export const ready = true;\n')
    assets = tmp_path / 'assets'
    (assets / 'meshes').mkdir(parents=True)
    (assets / 'robot.json').write_text(json.dumps({'bodies': []}))
    (assets / 'meshes' / 'body').mkdir()
    (assets / 'meshes' / 'body' / 'pelvis.STL.gz').write_bytes(b'gzip-looking')
    store = viewer.ViewerStore()
    server = viewer.ViewerServer(store, port=0, bind='127.0.0.1',
                                 assets_root=assets, static_root=static).start()
    try:
        yield viewer, store, f'http://127.0.0.1:{server.port}'
    finally:
        server.close()


def get(url):
    return urllib.request.urlopen(url, timeout=5)


def test_the_page_is_served_at_root(serving):
    _viewer, _store, base = serving
    response = get(base + '/')
    assert response.status == 200
    assert 'viewer' in response.read().decode()
    assert response.headers['Content-Security-Policy']
    assert response.headers['X-Content-Type-Options'] == 'nosniff'


def test_modules_are_served_with_a_javascript_type(serving):
    _viewer, _store, base = serving
    response = get(base + '/static/app.mjs')
    assert response.headers['Content-Type'].startswith('text/javascript')


def test_gzip_stl_is_served_with_its_encoding_header(serving):
    _viewer, _store, base = serving
    response = get(base + '/assets/meshes/body/pelvis.STL.gz')
    assert response.headers['Content-Encoding'] == 'gzip'
    assert response.headers['Content-Type'] == 'model/stl'


def test_a_missing_asset_is_404(serving):
    _viewer, _store, base = serving
    for path in ('/assets/nope.json', '/static/nope.mjs', '/whatever'):
        with pytest.raises(urllib.error.HTTPError) as failure:
            get(base + path)
        assert failure.value.code == 404


def test_path_traversal_is_refused(serving):
    _viewer, _store, base = serving
    for path in ('/static/..%2f..%2fetc%2fpasswd', '/assets/../../etc/passwd'):
        with pytest.raises(urllib.error.HTTPError) as failure:
            get(base + path)
        assert failure.value.code in (403, 404)


def test_every_mutating_verb_is_refused(serving):
    _viewer, _store, base = serving
    for method in ('POST', 'PUT', 'DELETE', 'PATCH'):
        request = urllib.request.Request(base + '/api/snapshot', data=b'{}', method=method)
        with pytest.raises(urllib.error.HTTPError) as failure:
            urllib.request.urlopen(request, timeout=5)
        assert failure.value.code == 405
        assert b'read-only' in failure.value.read()


def test_no_control_route_exists(serving):
    _viewer, _store, base = serving
    # Names a control surface would plausibly use; all of them must be absent.
    for path in ('/api/arm', '/api/enable', '/api/stop', '/api/token', '/api/command',
                 '/api/mode', '/api/plan'):
        with pytest.raises(urllib.error.HTTPError) as failure:
            get(base + path)
        assert failure.value.code == 404


def test_snapshot_is_json_and_carries_the_read_only_flag(serving):
    _viewer, _store, base = serving
    payload = json.loads(get(base + '/api/snapshot').read())
    assert payload['read_only'] is True
    assert payload['body']['q'] is None


def test_history_reports_an_empty_ring_before_any_sample(serving):
    _viewer, store, base = serving
    payload = json.loads(get(base + '/api/history?after=0').read())
    assert payload['rows'] == []
    assert payload['cursor'] == 0
    store.update(body_q=[0.0] * 29)
    payload = json.loads(get(base + '/api/history?after=0').read())
    assert len(payload['rows']) == 1


def test_camera_is_404_until_a_frame_arrives(serving):
    _viewer, store, base = serving
    with pytest.raises(urllib.error.HTTPError) as failure:
        get(base + '/api/camera')
    assert failure.value.code == 404
    store.set_camera(b'\xff\xd8frame\xff\xd9', frame_number=2)
    response = get(base + '/api/camera')
    assert response.headers['Content-Type'] == 'image/jpeg'
    assert response.read() == b'\xff\xd8frame\xff\xd9'


def test_history_http_bounds_even_a_legacy_full_ring_request(serving):
    _viewer, store, base = serving
    for index in range(300):
        store.update(body_q=[float(index)] * 29)
    first = json.loads(get(base + '/api/history?after=0').read())
    assert len(first['rows']) == 128 and first['cursor'] == 128
    second = json.loads(get(base + '/api/history?after=128').read())
    assert len(second['rows']) == 128 and second['rows'][0]['seq'] == 129
    assert second['cursor'] == 256


def test_a_cross_origin_origin_header_is_refused(serving):
    _viewer, _store, base = serving
    request = urllib.request.Request(base + '/api/snapshot',
                                     headers={'Origin': 'http://evil.example'})
    with pytest.raises(urllib.error.HTTPError) as failure:
        urllib.request.urlopen(request, timeout=5)
    assert failure.value.code == 403


def test_the_server_refuses_to_start_without_generated_assets(tmp_path):
    viewer = load_module()
    empty = tmp_path / 'empty'
    empty.mkdir()
    with pytest.raises(ValueError, match='viewer assets'):
        viewer.ViewerServer(viewer.ViewerStore(), port=0, bind='127.0.0.1',
                            assets_root=empty, static_root=tmp_path)


@requires_assets
def test_the_real_asset_root_serves_the_generated_payload():
    viewer = load_module()
    server = viewer.ViewerServer(viewer.ViewerStore(), port=0, bind='127.0.0.1').start()
    try:
        base = f'http://127.0.0.1:{server.port}'
        robot = json.loads(get(base + '/assets/robot.json').read())
        assert len(robot['joints']) == 29
        first = robot['meshes'][robot['bodies'][0]['visuals'][0]['mesh']]['url']
        response = get(base + '/assets/' + first)
        assert response.headers['Content-Encoding'] == 'gzip'
    finally:
        server.close()


def test_a_port_bind_failure_is_reported_rather_than_silently_retried():
    viewer = load_module()
    first = viewer.ViewerServer(viewer.ViewerStore(), port=0, bind='127.0.0.1')
    try:
        with pytest.raises(OSError):
            viewer.ViewerServer(viewer.ViewerStore(), port=first.port, bind='127.0.0.1')
    finally:
        first.close()


def test_the_demo_feed_builds_a_valid_synthetic_frame():
    viewer = load_module()
    png = viewer.synthetic_png(64, 48)
    assert png.startswith(b'\x89PNG\r\n\x1a\n')
    assert len(png) > 100


def test_demo_feed_fills_the_store_without_touching_anything_else():
    viewer = load_module()
    store = viewer.ViewerStore()
    thread = threading.Thread(target=viewer.demo_feed,
                              kwargs={'store': store, 'duration_s': 0.12})
    thread.start()
    thread.join(5)
    snapshot = store.snapshot()
    assert snapshot['body']['q'] is not None
    assert snapshot['hands']['measured']['left'] is not None
    assert snapshot['token']['frame_index'] is not None


def test_a_busy_port_explains_itself_instead_of_printing_a_traceback(tmp_path, capsys):
    """An occupied port is an operational fact, so it must not look like a fault."""
    viewer = load_module()
    holder = viewer.ViewerServer(viewer.ViewerStore(), port=0, bind='127.0.0.1')
    try:
        with pytest.raises(SystemExit) as failure:
            viewer.main(['--port', str(holder.port), '--bind', '127.0.0.1',
                         '--assets', str(ASSETS)])
        message = str(failure.value)
        assert 'already in use' in message
        assert 'ss -ltnp' in message
        assert '--port' in message
    finally:
        holder.close()


def test_code_is_revalidated_so_a_stale_page_cannot_masquerade_as_broken(serving):
    """An hour-old app.mjs after an rsync update looks exactly like a broken page."""
    _viewer, _store, base = serving
    page = get(base + '/')
    module = get(base + '/static/app.mjs')
    assert 'no-store' in page.headers['Cache-Control']
    assert 'no-store' in module.headers['Cache-Control']
    # Meshes are immutable and large, so they may be cached hard.
    stl = get(base + '/assets/meshes/body/pelvis.STL.gz')
    assert 'max-age' in stl.headers['Cache-Control']


def test_the_empty_viewport_overlay_can_actually_be_hidden():
    """`hidden` is a UA display:none that any author rule beats.

    .viewport-empty sets display:grid, so without an explicit [hidden] rule the
    notice stayed visible and painted over the 3D canvas. The page then looked
    like it had no data while the snapshot was complete.
    """
    css = (ROOT / 'scripts/viewer_static/viewer.css').read_text()
    assert '.viewport-empty[hidden]' in css
    assert 'display: none' in css.split('.viewport-empty[hidden]')[1].split('}')[0]

    app = (ROOT / 'scripts/viewer_static/app.mjs').read_text()
    # A stale placeholder must never survive once the reason is known.
    notice = app.split('function renderViewportNotice')[1].split('\nfunction ')[0]
    assert "notice.textContent = ''" in notice
    assert 'waiting for the first sample' in notice


def test_the_canvas_css_owns_the_layout_size():
    """The renderer is sized with updateStyle=false, so CSS must set width/height.

    Without this the canvas lays out at its backing-store size (width times the
    device pixel ratio). On a HiDPI screen it becomes twice the container and
    `overflow: hidden` reveals only the top-left quarter of the render, which
    looks exactly like an empty scene.
    """
    css = (ROOT / 'scripts/viewer_static/viewer.css').read_text()
    rule = css.split('#viewport canvas')[1].split('}')[0]
    assert 'width: 100%' in rule
    assert 'height: 100%' in rule
    scene = (ROOT / 'scripts/viewer_static/scene.mjs').read_text()
    assert 'renderer.setSize(width, height, false)' in scene
