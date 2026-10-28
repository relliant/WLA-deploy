"""Recorded inference preview must not masquerade as hardware publication."""
from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'scripts'))

from md_wla_viewer_recorded import RecordedViewerStore, PreviewSink, encode_preview_targets


def test_preview_sink_is_bounded_and_has_no_transport():
    sink = PreviewSink()
    for index in range(300):
        sink.send(str(index).encode())
    assert len(sink.packets) == 256
    assert sink.count == 300
    assert sink.packets[-1] == b'299'
    assert not hasattr(sink, 'socket')
    sink.close()
    with pytest.raises(RuntimeError):
        sink.send(b'after stop')


def test_recorded_snapshot_has_no_fake_feedback_or_wire_counters():
    store = RecordedViewerStore()
    store.update(body_q=[0.1] * 29, hand_model={'left': [0.3] * 6},
                 hand_published={'left': [0.3] * 6},
                 provenance={'command_source': 'preview_not_sent',
                             'robot_commands_sent': 0})
    snapshot = store.snapshot()
    assert snapshot['mode'] == 'recorded-inference'
    assert snapshot['hands']['measured']['left'] is None
    assert snapshot['status']['hand_commands_sent'] is None
    assert snapshot['status']['published_body_packets'] is None
    assert snapshot['provenance']['robot_commands_sent'] == 0


def test_command_preview_uses_wire_roundtrip_without_constructing_a_sender(monkeypatch):
    pytest.importorskip('msgpack')
    import md_wla_revo2_live as hands

    checked = []
    monkeypatch.setattr(hands, 'validate_with_pinned_contract', checked.append)
    row = dict(frame_index=3, now_ns=1_000_000_000,
               left_radians=[0.1] * 6, right_radians=[0.9] * 6)
    targets = encode_preview_targets(row, 'a' * 32, 2)
    assert targets == {'left': [0.1] * 6, 'right': [0.9] * 6}
    assert checked[0]['schema'] == 'revo2.command.v3'
    assert checked[0]['seq'] == 2
    assert checked[0]['hands']['left']['valid'] is True


def test_explicitly_marked_preview_does_not_claim_actual_publication():
    page = (ROOT / 'scripts/viewer_static/app.mjs').read_text()
    assert 'command preview (NOT SENT)' in page
    assert 'recorded input frame (not live)' in page
    assert 'REAL INFERENCE / RECORDED INPUT / NOT SENT' in page


def test_preview_runs_the_real_pump_and_codec_with_socket_creation_forbidden(monkeypatch):
    """Exercise the whole preview feed, substituting only service and input I/O."""
    import socket
    import threading
    import time
    from types import SimpleNamespace

    import numpy
    import md_wla_plan_bridge as bridge
    import md_wla_stream_runtime as runtime
    import md_wla_revo2_live as hand_codec
    import wla_model_selection as selection_module
    from md_wla_viewer_recorded import run_recorded_preview

    class Selection:
        bundle_id = 'preview-test'
        contract = SimpleNamespace(state_field='raw_state41',
                                   request_schema='test.request',
                                   response_schema='test.response')

        def validate_receipt(self, receipt):
            assert receipt == {'bundle_id': self.bundle_id}

    class RecordedSource:
        def __init__(self, path, *, selection):
            self.base = {'raw_state41': [[0.1] * 41], 'frames_rgb': {}}

        def prepare(self, session_id, sequence):
            anchor_ns = time.monotonic_ns()
            return dict(schema='test.request', bundle_id='preview-test',
                        session_id=session_id, request_id='request-' + str(sequence),
                        seq=sequence, reset=sequence == 0, anchor_ns=anchor_ns,
                        history_times_ns=[anchor_ns - 3_000_000,
                                          anchor_ns - 2_000_000,
                                          anchor_ns - 1_000_000, anchor_ns],
                        history_valid=[True] * 4, history_id='a' * 64)

    def fake_service(path, request=None):
        receipt = {'bundle_id': 'preview-test'}
        if path == '/receipt':
            return receipt
        return dict(schema='test.response', status='ok', bundle_id='preview-test',
                    session_id=request['session_id'], plan_id=request['request_id'],
                    history_id=request['history_id'], anchor_ns=request['anchor_ns'],
                    valid_until_ns=request['anchor_ns'] + 1_000_000_000,
                    receipt=receipt, motion=[[0.1] * 64 for _ in range(30)],
                    left_radians=[[0.2] * 6 for _ in range(30)],
                    right_radians=[[0.8] * 6 for _ in range(30)])

    def forbid_socket(*args, **kwargs):
        raise AssertionError('preview must not create a transport socket')

    monkeypatch.setattr(selection_module, 'load_selection', lambda path: Selection())
    monkeypatch.setattr(runtime, 'RecordedSource', RecordedSource)
    monkeypatch.setattr(runtime, 'http_call', fake_service)
    monkeypatch.setattr(bridge, 'http_call', fake_service)
    monkeypatch.setattr(hand_codec, 'validate_with_pinned_contract', lambda packet: packet)
    monkeypatch.setattr(socket, 'socket', forbid_socket)
    monkeypatch.setitem(sys.modules, 'md_wla.deploy.brainco.wire', SimpleNamespace(
        decode_frames=lambda value: numpy.zeros((1, 2, 2, 3), dtype=numpy.uint8)))
    monkeypatch.setitem(sys.modules, 'cv2', SimpleNamespace(
        COLOR_RGB2BGR=0, cvtColor=lambda frame, code: frame,
        imencode=lambda suffix, image: (True, numpy.array([1, 2], dtype=numpy.uint8))))

    store = RecordedViewerStore()
    stop = threading.Event()
    worker = threading.Thread(target=run_recorded_preview,
                              args=(store, Path('input'), Path('bundle'), stop))
    worker.start()
    snapshot = None
    try:
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            snapshot = store.snapshot()
            if snapshot['hands']['published']['left'] is not None:
                break
            stop.wait(0.01)
        assert snapshot['hands']['model']['left'] == pytest.approx([0.2] * 6), snapshot
        assert snapshot['hands']['published']['right'] == pytest.approx([0.8] * 6)
        assert snapshot['hands']['measured']['left'] is None
        assert snapshot['provenance']['robot_command_sockets'] == 0
        assert snapshot['timing']['infer_ms'] is not None
    finally:
        stop.set()
        worker.join(timeout=2.0)
    assert not worker.is_alive()
    assert store.snapshot()['hands']['published']['left'] is None
