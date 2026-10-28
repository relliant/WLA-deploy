"""Real loopback inference on recorded observations, with no robot transport.

Uses the existing pump/plan window and the real hand command codec, but never
constructs a body publisher or a hand sender. The second hand overlay is a
MessagePack round-trip preview, not evidence of a command sent to hardware.
"""
from collections import deque
import math
from pathlib import Path
import sys
import threading
import time
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parent))
from md_wla_viewer import DEFAULT_ASSETS_ROOT, ViewerServer, ViewerStore


class RecordedViewerStore(ViewerStore):
    """Keep diagnostic provenance separate from the real feedback store."""

    def _build(self, fields, received_ns, revision, camera):
        snapshot = super()._build(fields, received_ns, revision, camera)
        snapshot['mode'] = 'recorded-inference'
        snapshot['provenance'] = dict(fields.get('provenance') or {})
        return snapshot


class PreviewSink:
    """Bounded in-memory token sink. Deliberately has no socket implementation."""

    def __init__(self):
        self.packets = deque(maxlen=256)
        self.count = 0
        self.closed = False

    def send(self, packet):
        if self.closed:
            raise RuntimeError('preview sink is closed')
        self.packets.append(bytes(packet))
        self.count += 1

    def close(self):
        self.closed = True


def encode_preview_targets(row, session_id, sequence):
    """Decode the actual wire envelope locally; this function sends nothing."""
    import msgpack
    from md_wla_revo2_live import command_packet, hand_targets, validate_with_pinned_contract

    targets = {side: hand_targets(row, side) for side in ('left', 'right')}
    packet = command_packet(
        'enable', session_id=session_id, controller_id='viewer-no-robot-preview',
        seq=sequence, control_frame_index=row['frame_index'],
        sender_monotonic_ns=row['now_ns'], targets=targets)
    decoded = msgpack.unpackb(msgpack.packb(packet, use_bin_type=True), raw=False)
    validate_with_pinned_contract(decoded)
    return {side: decoded['hands'][side]['target'] for side in ('left', 'right')}


def run_recorded_preview(store, request_path, bundle_path, stop):
    """Feed real predictions while preserving their original one-second window.

    Only the recorded history is time-translated, by the existing recorded-source
    helper. Responses are never reanchored or replayed after expiry. Body pose and
    camera are recorded input context, not live feedback or decoded body targets.
    """
    import numpy as numpy_module
    from md_wla.deploy.brainco.wire import decode_frames
    from md_wla_live_control import ClockMapping
    from md_wla_plan_bridge import SECOND_NS, http_call, validate_receipt
    from md_wla_stream_runtime import InferencePump, RecordedSource
    from wla_model_selection import load_selection

    selection = load_selection(bundle_path)
    if selection.contract.state_field != 'raw_state41':
        raise ValueError('recorded viewer requires the Revo2 raw_state41 contract')
    validate_receipt(http_call('/receipt'), selection)
    source = RecordedSource(request_path, selection=selection)
    state = source.base[selection.contract.state_field][-1]
    context_positions = list(state[:29])
    provenance = {
        'body_source': 'recorded_input_not_robot_feedback',
        'camera_source': 'recorded_input',
        'model_source': 'real_model_service_recorded_input',
        'command_source': 'msgpack_roundtrip_preview_not_sent',
        'robot_command_sockets': 0, 'robot_commands_sent': 0,
        'bundle_id': selection.bundle_id, 'request_path': str(request_path),
    }
    # The recorded image is encoded once, not on the inference/control loop.
    import cv2
    frames = numpy_module.asarray(decode_frames(source.base['frames_rgb']))
    encoded, buffer = cv2.imencode('.jpg', cv2.cvtColor(frames[-1], cv2.COLOR_RGB2BGR))
    if encoded:
        store.set_camera(buffer.tobytes(), frame_number=0)

    started_ns = time.monotonic_ns()
    identity = 'VIEWER-RECORDED-NOT-A-ROBOT'
    mapping = ClockMapping(started_ns - 2 * SECOND_NS,
                           started_ns + 58 * SECOND_NS, 0, 0, identity)
    session_id = uuid.uuid4().hex
    sink = PreviewSink()
    pump = InferencePump(session_id, mapping, sink, selection=selection,
                         robot_boot_id=identity, continuous=True)
    last_model = last_model_ns = None
    next_request_ns = next_snapshot_ns = 0
    sequence = 0
    error_message = None
    try:
        while not stop.is_set():
            # This clock is local diagnostic time, never a measured robot map.
            # Renew only its bounded local interval; plan anchors stay unchanged.
            clock_now_ns = time.monotonic_ns()
            if clock_now_ns >= pump.stream.clock.local_end_ns - 5 * SECOND_NS:
                pump.stream.clock = ClockMapping(
                    clock_now_ns - 2 * SECOND_NS, clock_now_ns + 58 * SECOND_NS,
                    0, 0, identity)
            row = pump.step()
            now_ns = time.monotonic_ns()
            if row is not None:
                last_model = {side: row[side + '_radians'] for side in ('left', 'right')}
                last_model_ns = row['now_ns']
            if pump.future is None and now_ns >= next_request_ns:
                pump.request_next(source.prepare)
                next_request_ns = now_ns + 400_000_000
            if now_ns >= next_snapshot_ns:
                targets = None
                # The command preview is only available for a current plan row;
                # no fake enable/arm sequence or hardware publisher is involved.
                selected = pump.session.select(now_ns)
                token = None
                if selected is not None:
                    preview_row = dict(
                        frame_index=sequence, now_ns=now_ns,
                        left_radians=list(selected.left_radians),
                        right_radians=list(selected.right_radians))
                    targets = encode_preview_targets(preview_row, session_id, sequence)
                    last_model = {side: preview_row[side + '_radians']
                                  for side in ('left', 'right')}
                    last_model_ns = now_ns
                    token = list(selected.motion)
                    sequence += 1
                model_age_ms = ((now_ns - last_model_ns) / 1e6
                                if last_model_ns is not None else None)
                store.update(
                    body_q=context_positions, hand_model=last_model,
                    hand_published=targets, hand_mode='preview_not_sent',
                    hand_target_source='local_codec_only', plan_age_ms=model_age_ms,
                    published_age_ms=0.0 if targets is not None else None,
                    token_frame_index=sequence if token is not None else None,
                    token_norm=math.sqrt(sum(value * value for value in token))
                    if token is not None else None,
                    token_head=token[:8] if token is not None else None,
                    timing=pump.timing(), provenance=provenance)
                next_snapshot_ns = now_ns + 50_000_000
            stop.wait(0.002)
    except Exception as error:
        error_message = f'{type(error).__name__}: {error}'
        print('recorded inference viewer failed: ' + error_message, flush=True)
    finally:
        pump.stop('recorded viewer ended')
        # Revoke the local command preview on failure/stop; do not leave it
        # looking live. Preserve the last model prediction as aged information.
        store.update(body_q=context_positions, hand_model=last_model,
                     timing=pump.timing(), provenance={**provenance, 'error': error_message,
                                                       'preview_stopped': True})


def main(argv=None):
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--request', type=Path, required=True)
    parser.add_argument('--bundle', type=Path, required=True)
    parser.add_argument('--assets', type=Path, default=DEFAULT_ASSETS_ROOT)
    parser.add_argument('--bind', default='0.0.0.0')
    parser.add_argument('--port', type=int, default=19078)
    parser.add_argument('--duration-s', type=float, default=600.0,
                        help='bounded test duration; default ten minutes')
    args = parser.parse_args(argv)
    if not math.isfinite(args.duration_s) or not 1 <= args.duration_s <= 3600:
        parser.error('--duration-s must be between 1 and 3600 seconds')
    store = RecordedViewerStore()
    stop = threading.Event()
    server = ViewerServer(store, port=args.port, bind=args.bind,
                          assets_root=args.assets).start()

    def feed():
        try:
            run_recorded_preview(store, args.request, args.bundle, stop)
        except Exception as error:
            message = f'{type(error).__name__}: {error}'
            store.update(provenance={'error': message, 'preview_stopped': True})
            print('recorded preview failed: ' + message, flush=True)

    worker = threading.Thread(target=feed, name='recorded-viewer', daemon=True)
    worker.start()
    print('RECORDED INPUT / REAL INFERENCE / COMMAND PREVIEW NOT SENT ' + server.url,
          flush=True)
    try:
        stop.wait(args.duration_s)
    except KeyboardInterrupt:
        pass
    finally:
        stop.set()
        worker.join(timeout=6.0)
        server.close()
    return 1 if store.snapshot()['provenance'].get('error') else 0


if __name__ == '__main__':
    raise SystemExit(main())
