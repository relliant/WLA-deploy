#!/usr/bin/env python3
"""Read-only HTTP viewer for the G1 body and Revo2 hands.

The viewer is a monitoring surface, not a control surface. It serves a static
page plus four read-only endpoints and contains no code path that publishes a
token, a hand command or a mode request:

    GET /                     page
    GET /static/<file>        page assets served from scripts/viewer_static
    GET /assets/<file>        robot.json, hands.json and the gzipped STL meshes
    GET /api/snapshot         newest coherent sample of every stream
    GET /api/history?after=N  bounded joint history for the charts
    GET /api/camera           newest camera frame as JPEG

Everything runs inside the Thor sender process, which already subscribes to the
camera, the body observation feed and the hand feedback, and already holds the
model plan. Mounting here therefore adds no socket and no robot-side traffic.

Missing data is reported as null. A metric that has not arrived is never
replaced by zero, because zero is a valid joint angle and a valid hand channel.
"""
from __future__ import annotations

import argparse
from collections import deque
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import math
import mimetypes
from pathlib import Path
import struct
import threading
import time
import zlib
from urllib.parse import parse_qs, urlsplit

ROOT = Path(__file__).resolve().parents[1]
STATIC_ROOT = Path(__file__).resolve().parent / 'viewer_static'
DEFAULT_ASSETS_ROOT = ROOT / 'assets/viewer'
DEFAULT_PORT_OFFSET = 1000
MAX_HISTORY_ROWS = 3000
MAX_BODY_JOINTS = 29
HAND_CHANNELS = 6
# Rates need a span long enough to average out the 2 ms control jitter, but short
# enough to react while an operator watches.
RATE_WINDOW_NS = 700_000_000
CONTENT_SECURITY_POLICY = (
    "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' blob:; "
    "connect-src 'self'; object-src 'none'; base-uri 'none'; "
    "frame-ancestors 'none'; form-action 'none'")


def finite(value):
    return type(value) is float and value == value and abs(value) != float('inf')


def optional_float(value):
    """Return a finite float, or None. Never coerces None into 0."""
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if finite(number) else None


def optional_vector(value, width):
    if not isinstance(value, (list, tuple)) or len(value) != width:
        return None
    numbers = [optional_float(item) for item in value]
    return None if any(item is None for item in numbers) else numbers


def optional_timing(value):
    """Normalise the pump's timing report. Absent numbers stay null."""
    if not isinstance(value, dict):
        return None
    phase = value.get('phase')
    samples = value.get('samples')
    return {
        'phase': phase if isinstance(phase, str) else None,
        'phase_ms': optional_float(value.get('phase_ms')),
        'prepare_ms': optional_float(value.get('prepare_ms')),
        'prepare_ms_avg': optional_float(value.get('prepare_ms_avg')),
        'infer_ms': optional_float(value.get('infer_ms')),
        'infer_ms_avg': optional_float(value.get('infer_ms_avg')),
        'plan_hz': optional_float(value.get('plan_hz')),
        'samples': (samples if isinstance(samples, int)
                    and not isinstance(samples, bool) else None),
        'plans_accepted': optional_float(value.get('plans_accepted')),
        'plans_late': optional_float(value.get('plans_late')),
    }


class ViewerStore:
    """Bounded, lock-protected newest-value cache plus a joint history ring.

    Written only by the sender's control thread; read only by the HTTP threads.
    """

    def __init__(self, *, history_rows=MAX_HISTORY_ROWS, clock=time.monotonic_ns,
                 mode='live'):
        if mode not in ('live', 'demo'):
            raise ValueError("mode must be 'live' or 'demo'")
        self.mode = mode
        self._lock = threading.Lock()
        self._clock = clock
        self._revision = 0
        # Rates are derived here rather than in the sender: the store already
        # sees every sample, so one place owns the counters and their window.
        self._rates = {'publish_hz': None, 'hand_hz': None}
        self._rate_samples = {}
        self._snapshot = self._build({}, 0, 0, None)
        self._camera = None
        self._history = deque(maxlen=history_rows)
        self._history_seq = 0

    def _track_rate(self, name, counter, received_ns):
        """Derive a rate from a monotonic counter over a fixed window.

        A counter that went backwards means the sender restarted, so the previous
        sample is dropped instead of producing a nonsense negative rate.
        """
        if not isinstance(counter, int) or isinstance(counter, bool):
            return
        previous = self._rate_samples.get(name)
        if previous is None:
            self._rate_samples[name] = (counter, received_ns)
            return
        previous_counter, previous_ns = previous
        span = received_ns - previous_ns
        if counter < previous_counter:
            self._rate_samples[name] = (counter, received_ns)
            self._rates[name] = None
            return
        if span < RATE_WINDOW_NS:
            # Keep the old reference until the window has actually elapsed.
            # Replacing it on every sample would keep the span pinned at one
            # control period and the rate would never be published.
            return
        self._rates[name] = (counter - previous_counter) / (span / 1e9)
        self._rate_samples[name] = (counter, received_ns)

    def _build(self, fields, received_ns, revision, camera):
        """Assemble one snapshot. Every absent stream stays null, never zero."""
        body_q = optional_vector(fields.get('body_q'), MAX_BODY_JOINTS)
        body_dq = optional_vector(fields.get('body_dq'), MAX_BODY_JOINTS)
        ages = dict(fields.get('ages') or {})
        return {
            'revision': revision,
            'received_ns': received_ns,
            'mode': self.mode,
            'has_body': body_q is not None,
                'read_only': True,
                'body': {
                    'q': body_q,
                    'dq': body_dq,
                    'age_ms': optional_float(ages.get('body_ms')),
                },
                'hands': {
                    'measured': self._hand(fields.get('hand_measured'), ages.get('hands_ms')),
                    'model': self._hand(fields.get('hand_model'), fields.get('plan_age_ms')),
                    'published': self._hand(fields.get('hand_published'),
                                            fields.get('published_age_ms'),
                                            extra={
                                                'mode': fields.get('hand_mode'),
                                                'target_source': fields.get('hand_target_source'),
                                            }),
                },
                'token': {
                    'frame_index': fields.get('token_frame_index'),
                    'norm': optional_float(fields.get('token_norm')),
                    'head': optional_vector(fields.get('token_head'), 8),
                    'age_ms': optional_float(fields.get('token_age_ms')),
                },
            'status': {
                'body_state': fields.get('body_state'),
                'hand_agent_mode': fields.get('hand_agent_mode'),
                'hand_agent_fault': fields.get('hand_agent_fault'),
                'discarded_expired_rows': fields.get('discarded_expired_rows'),
                'published_body_packets': fields.get('published_body_packets'),
                'hand_commands_sent': fields.get('hand_commands_sent'),
                'publish_hz': self._rates.get('publish_hz'),
                'hand_hz': self._rates.get('hand_hz'),
            },
            'timing': optional_timing(fields.get('timing')),
            'camera': {
                    'available': camera is not None,
                    'age_ms': optional_float(ages.get('camera_ms')),
                    'frame_number': fields.get('camera_frame_number'),
                },
        }

    def update(self, **fields):
        """Publish one coherent sample. Unknown or invalid fields become null."""
        received_ns = self._clock()
        with self._lock:
            self._track_rate('publish_hz', fields.get('published_body_packets'), received_ns)
            self._track_rate('hand_hz', fields.get('hand_commands_sent'), received_ns)
            self._revision += 1
            self._snapshot = self._build(fields, received_ns, self._revision, self._camera)
            body_q = self._snapshot['body']['q']
            if body_q is not None:
                self._history_seq += 1
                self._history.append({'seq': self._history_seq, 't': received_ns,
                                      'q': body_q})
            return json.loads(json.dumps(self._snapshot, allow_nan=False))

    @staticmethod
    def _hand(value, age_ms, *, extra=None):
        """Normalise one six-channel hand sample per side."""
        payload = {'left': None, 'right': None,
                   'age_ms': optional_float(age_ms)}
        if isinstance(value, dict):
            for side in ('left', 'right'):
                payload[side] = optional_vector(value.get(side), HAND_CHANNELS)
        if extra:
            payload.update(extra)
        return payload

    def set_camera(self, jpeg_bytes, *, content_type='image/jpeg', frame_number=None):
        """Replace the newest camera frame. The bytes are held, never re-encoded."""
        if not isinstance(jpeg_bytes, (bytes, bytearray)) or not jpeg_bytes:
            return
        with self._lock:
            self._camera = (bytes(jpeg_bytes), content_type, frame_number)

    def snapshot(self):
        with self._lock:
            return json.loads(json.dumps(self._snapshot, allow_nan=False))

    def history(self, after=0):
        with self._lock:
            rows = [dict(row) for row in self._history if row['seq'] > after]
            latest = self._history_seq
        return {'rows': rows, 'cursor': latest}

    def camera(self):
        with self._lock:
            return self._camera


def default_port(policy_port):
    """The viewer sits one thousand ports above the policy service."""
    try:
        port = int(policy_port) + DEFAULT_PORT_OFFSET
    except (TypeError, ValueError):
        return None
    return port if 1 <= port <= 65535 else None


class ViewerServer:
    """Independent HTTP thread; constructing it reserves the port."""

    def __init__(self, store, *, port, bind='0.0.0.0', assets_root=DEFAULT_ASSETS_ROOT,
                 static_root=STATIC_ROOT):
        self.store = store
        self.assets_root = Path(assets_root).resolve()
        self.static_root = Path(static_root).resolve()
        if not self.assets_root.is_dir():
            raise ValueError(f'viewer assets are missing: {self.assets_root} '
                             '(run src/md_wla_deploy_kit/prepare_viewer_assets.py)')
        if not (self.assets_root / 'robot.json').is_file():
            raise ValueError(f'viewer assets are incomplete: {self.assets_root}/robot.json')
        owner = self

        class Handler(BaseHTTPRequestHandler):
            server_version = 'mdWLAViewer'
            protocol_version = 'HTTP/1.1'

            def log_message(self, fmt, *args):
                pass  # a 20 Hz poll would flood the console

            def _same_origin(self):
                origin = self.headers.get('Origin')
                if origin:
                    expected = 'http://' + (self.headers.get('Host') or '')
                    if origin not in (expected, expected.replace('http://', 'https://')):
                        return False
                return self.headers.get('Sec-Fetch-Site', 'none') in ('none', 'same-origin')

            def _send(self, status, body=b'', mime='text/plain; charset=utf-8', *,
                      cache=False, headers=None):
                self.send_response(status)
                self.send_header('Content-Type', mime)
                self.send_header('Content-Length', str(len(body)))
                self.send_header('Cache-Control',
                                 'private, max-age=3600' if cache else 'no-store')
                self.send_header('Content-Security-Policy', CONTENT_SECURITY_POLICY)
                self.send_header('X-Content-Type-Options', 'nosniff')
                self.send_header('Referrer-Policy', 'no-referrer')
                self.send_header('Cross-Origin-Resource-Policy', 'same-origin')
                for name, value in (headers or {}).items():
                    self.send_header(name, value)
                self.end_headers()
                if self.command != 'HEAD':
                    self.wfile.write(body)

            def _json(self, value, *, cache=False):
                body = json.dumps(value, allow_nan=False, separators=(',', ':')).encode()
                self._send(HTTPStatus.OK, body, 'application/json; charset=utf-8',
                           cache=cache)

            def _file(self, root, relative, *, gzip_body=False, long_lived=False):
                if '\\' in relative or '\x00' in relative or relative.startswith('/'):
                    self._send(HTTPStatus.NOT_FOUND, b'Asset not found')
                    return
                target = (root / relative).resolve()
                try:
                    target.relative_to(root)
                except ValueError:
                    self._send(HTTPStatus.NOT_FOUND, b'Asset not found')
                    return
                if target.is_symlink() or not target.is_file():
                    self._send(HTTPStatus.NOT_FOUND, b'Asset not found')
                    return
                body = target.read_bytes()
                if gzip_body:
                    self._send(HTTPStatus.OK, body, 'model/stl', cache=True,
                               headers={'Content-Encoding': 'gzip'})
                    return
                mime = mimetypes.guess_type(target.name)[0] or 'application/octet-stream'
                if target.suffix in ('.mjs', '.js'):
                    mime = 'text/javascript; charset=utf-8'
                # Code and the page itself are revalidated every load: a stale
                # app.mjs after an rsync update looks exactly like a broken
                # viewer, and costs an hour of confusion. Meshes and the vendored
                # bundle are large and immutable, so they keep a long cache.
                self._send(HTTPStatus.OK, body, mime, cache=long_lived)

            def do_HEAD(self):
                self.do_GET()

            def do_GET(self):
                if not self._same_origin():
                    self._send(HTTPStatus.FORBIDDEN, b'Same-origin requests only')
                    return
                parsed = urlsplit(self.path)
                path = parsed.path
                if path == '/api/snapshot':
                    self._json(owner.store.snapshot())
                    return
                if path == '/api/history':
                    try:
                        after = int(parse_qs(parsed.query).get('after', ['0'])[0])
                    except ValueError:
                        after = 0
                    self._json(owner.store.history(max(0, after)))
                    return
                if path == '/api/camera':
                    frame = owner.store.camera()
                    if frame is None:
                        self._send(HTTPStatus.NOT_FOUND, b'No camera frame yet')
                        return
                    jpeg, content_type, _ = frame
                    self._send(HTTPStatus.OK, jpeg, content_type)
                    return
                if path.startswith('/api/'):
                    self._send(HTTPStatus.NOT_FOUND, b'Unknown read-only endpoint')
                    return
                if path.startswith('/assets/'):
                    self._file(owner.assets_root, path[len('/assets/'):],
                               gzip_body=path.endswith('.STL.gz'),
                               long_lived=path.endswith('.STL.gz'))
                    return
                if path == '/' or path == '/index.html':
                    self._file(owner.static_root, 'index.html')
                    return
                if path.startswith('/static/'):
                    self._file(owner.static_root, path[len('/static/'):])
                    return
                self._send(HTTPStatus.NOT_FOUND, b'Asset not found')

            def do_POST(self):
                self._send(HTTPStatus.METHOD_NOT_ALLOWED,
                           b'This viewer is read-only; the only accepted method is GET')

            do_PUT = do_DELETE = do_PATCH = do_POST

        class Server(ThreadingHTTPServer):
            daemon_threads = True
            allow_reuse_address = True

        self._httpd = Server((bind, port), Handler)
        self.port = self._httpd.server_address[1]
        self.bind = bind
        self._thread = threading.Thread(target=self._httpd.serve_forever,
                                        kwargs={'poll_interval': 0.2},
                                        name='md_wla-viewer', daemon=True)
        self._serving = False

    def start(self):
        self._thread.start()
        self._serving = True
        return self

    def close(self, *, timeout=5.0):
        # shutdown() waits on an event that only serve_forever() sets, so a server
        # that was constructed but never started would block forever.
        try:
            if self._serving:
                self._httpd.shutdown()
        finally:
            self._httpd.server_close()
            self._serving = False
            if self._thread.is_alive():
                self._thread.join(timeout)

    @property
    def url(self):
        host = '127.0.0.1' if self.bind in ('0.0.0.0', '::') else self.bind
        return f'http://{host}:{self.port}/'


def demo_feed(store, *, period_s=1 / 30, stop=None, duration_s=None):
    """Drive synthetic samples so the page can be checked without any robot.

    Every value is generated here, so the page must label this mode as synthetic.
    Nothing is published anywhere: this only fills the read-only store.

    The motion is deliberately a stable stance with a small upper-body sway. An
    earlier version swung every one of the 29 joints, legs included, which made a
    standing robot look like it was shaking and was mistaken for a render fault.
    """
    import math as _math
    started = time.monotonic()
    step = 0
    while stop is None or not stop.is_set():
        elapsed = time.monotonic() - started
        if duration_s is not None and elapsed > duration_s:
            return
        body = demo_stance(elapsed)
        hand = [0.5 + 0.5 * _math.sin(elapsed * 2.0 + slot * 0.5)
                for slot in range(HAND_CHANNELS)]
        store.update(
            body_q=body, body_dq=[0.0] * 29,
            hand_measured={'left': hand, 'right': hand},
            hand_model={'left': hand, 'right': hand},
            hand_published={'left': hand, 'right': hand},
            hand_mode='enable', hand_target_source='plan_row',
            hand_agent_mode='enable', hand_agent_fault=None,
            body_state='enabled',
            token_frame_index=step,
            token_norm=8.0 + _math.sin(elapsed) * 0.5,
            token_head=[_math.sin(elapsed + index) * 0.1 for index in range(8)],
            token_age_ms=5.0,
            ages={'body_ms': 8.0, 'hands_ms': 9.0, 'camera_ms': 12.0},
            camera_frame_number=step,
            # Synthetic inference numbers so the panel can be exercised without a
            # model service. They are generated here and must be read as fake. The
            # packet counter is derived from elapsed time at the real 50 Hz publish
            # rate, not from the step count: this loop is slower than its nominal
            # 30 Hz once the work is included, and a step-based counter would then
            # report a rate that reflects the demo, not the wire.
            published_body_packets=int(elapsed * 50),
            timing={
                'phase': 'infer' if step % 3 else 'prepare',
                'phase_ms': 4.0,
                'prepare_ms': 1.4 + 0.2 * _math.sin(elapsed),
                'prepare_ms_avg': 1.5,
                'infer_ms': 18.0 + 3.0 * _math.sin(elapsed * 0.9),
                'infer_ms_avg': 18.5,
                'plan_hz': 9.6,
                'samples': min(step, 32),
                'plans_accepted': step // 3,
                'plans_late': 0,
            },
        )
        if step % 3 == 0:
            store.set_camera(synthetic_png(), content_type='image/png',
                             frame_number=step)
        step += 1
        time.sleep(period_s)


# Joint order follows BodyJointNames(): 6 left leg, 6 right leg, 3 waist,
# 7 left arm, 7 right arm.
DEMO_LEFT_LEG = range(0, 6)
DEMO_RIGHT_LEG = range(6, 12)
DEMO_WAIST = range(12, 15)
DEMO_LEFT_ARM = range(15, 22)
DEMO_RIGHT_ARM = range(22, 29)


def demo_stance(elapsed):
    """A standing pose with a gentle upper-body sway.

    Legs are held at zero so the robot stands still. Only the waist, shoulders
    and elbows move, which keeps the demonstration visibly alive without the
    whole body oscillating.
    """
    import math as _math
    pose = [0.0] * 29
    sway = _math.sin(elapsed * 0.6)
    swing = _math.sin(elapsed * 1.1)
    pose[12] = 0.06 * sway                      # waist yaw
    pose[13] = 0.02 * sway                      # waist roll
    pose[15] = 0.05 * swing                     # left shoulder pitch
    pose[16] = 0.04 * swing                     # left shoulder roll
    pose[18] = -0.10 + 0.06 * swing             # left elbow
    pose[22] = 0.05 * swing                     # right shoulder pitch
    pose[23] = -0.04 * swing                    # right shoulder roll
    pose[25] = -0.10 - 0.06 * swing             # right elbow
    return pose


def synthetic_png(width=320, height=240):
    """A stand-in image for demo mode, built with the standard library only.

    The real path proxies the camera's own JPEG bytes untouched; this exists so
    the page can be exercised on a host with no camera, no numpy and no OpenCV.
    """
    rows = []
    for y in range(height):
        row = bytearray()
        for x in range(width):
            band = 40 + int(30 * math.sin((x + y) / 26.0))
            row += bytes((band // 2, band, band // 2 + 20))
        rows.append(b'\x00' + bytes(row))
    raw = b''.join(rows)
    compressed = zlib.compress(raw, 6)

    def chunk(kind, payload):
        body = kind + payload
        return (struct.pack('>I', len(payload)) + body
                + struct.pack('>I', zlib.crc32(body) & 0xFFFFFFFF))

    header = struct.pack('>IIBBBBB', width, height, 8, 2, 0, 0, 0)
    return (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', header)
            + chunk(b'IDAT', compressed) + chunk(b'IEND', b''))


def main(argv=None):
    parser = argparse.ArgumentParser(description='Read-only md_wla viewer self-check')
    parser.add_argument('--assets', type=Path, default=DEFAULT_ASSETS_ROOT)
    parser.add_argument('--bind', default='0.0.0.0')
    parser.add_argument('--port', type=int, default=0,
                        help='0 picks a free port; the sender uses policy port + 1000')
    parser.add_argument('--duration-s', type=float, default=0.0,
                        help='0 serves until interrupted; a value stops after that long')
    parser.add_argument('--demo', action='store_true',
                        help='feed synthetic samples; the page is a UI check only')
    args = parser.parse_args(argv)
    store = ViewerStore(mode='demo' if args.demo else 'live')
    try:
        server = ViewerServer(store, port=args.port, bind=args.bind,
                              assets_root=args.assets).start()
    except OSError as error:
        # A traceback here reads like a code fault; in practice it is almost
        # always another process on the port, which the operator can act on.
        if getattr(error, 'errno', None) in (98, 48, 10048):
            raise SystemExit(
                f'port {args.port} is already in use on {args.bind}.\n'
                'Find the occupant with:  ss -ltnp | grep :' + str(args.port) + '\n'
                'Then either stop it, or pass a free --port.')
        raise
    print(f'viewer (read-only): {server.url}')
    if args.demo:
        print('SYNTHETIC DEMO: synthetic samples only; no model, robot or hand is involved')
        thread = threading.Thread(
            target=demo_feed, kwargs={'store': store, 'duration_s': args.duration_s or None},
            name='md_wla-viewer-demo', daemon=True)
        thread.start()
    else:
        print('no sender is attached in this mode, so every stream reports unavailable')
    try:
        deadline = time.monotonic() + args.duration_s if args.duration_s else None
        while deadline is None or time.monotonic() < deadline:
            time.sleep(0.2)
    except KeyboardInterrupt:
        pass
    finally:
        server.close()
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
