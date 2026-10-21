"""Offline regression tests for the bbde633 hand-agent correlation patch.

The minimal method fixture below is copied verbatim from the clean deployed
agent, rather than the older assets snapshot. Set REVO2_CORRELATION_SOURCE to a
locally fetched full sonic_physical_agent.py to additionally verify its full blob
pin, fixture AST equivalence, and unchanged non-dispatch methods. No test needs
network, SDK imports, serial devices, subprocess workers, or real command IO.
"""
import ast
from collections import OrderedDict
import importlib.util
import json
import os
from pathlib import Path
import subprocess
from types import SimpleNamespace as NS

import pytest

SCRIPT = (Path(__file__).resolve().parents[2] / "src/md_wla_deploy_kit/"
          "revo2_agent_correlation_patch.py")
spec = importlib.util.spec_from_file_location("revo2_correlation_patch", SCRIPT)
patch = importlib.util.module_from_spec(spec)
spec.loader.exec_module(patch)

# Minimal necessary upstream source fixture, base bbde633377f4c2e1771595d34867392e449b7470.
# Full upstream file Git blob: f2f860039a71f19af79e98b2f70ec616570a01c7.
ORIGINAL = '''class PhysicalAgentRuntime:
    def _dispatch_moves(self, now_ns: int) -> None:
        plan = self.state.apply_plan(now_ns)
        positions = {
            "left": tuple(normalized_to_raw(plan.normalized[:6])),
            "right": tuple(normalized_to_raw(plan.normalized[6:])),
        }
        for side in self.config.actuated_sides:
            apply = getattr(plan, f"apply_{side}")
            seq = getattr(plan, f"{side}_seq")
            frame = getattr(plan, f"{side}_control_frame_index")
            deadline = getattr(plan, f"{side}_deadline_ns")
            if not apply:
                continue
            # Cancel generation N is followed by movement generation N+1; this
            # positively clears the worker's cancellation latch.
            generation = self.state.cancel_generation + 1
            requested_positions = positions[side]
            key = (
                generation,
                plan.session_id,
                seq,
                frame,
                deadline,
                requested_positions,
            )
            if self.last_move_key[side] == key:
                continue
            request = MoveRequest(
                generation=generation,
                session_id=plan.session_id,
                seq=seq,
                control_frame_index=frame,
                deadline_ns=deadline,
                positions_raw=requested_positions,
            )
            try:
                discarded = self.workers[side].submit_move(request)
            except BaseException as exc:
                discarded = 0
                self._abort(
                    f"{side}_motion_queue_failed:{type(exc).__name__}:{exc}",
                    now_ns,
                )
            if discarded:
                # Evicting a superseded target is the intended latest-only
                # behaviour, not lost data -- but it means the serial worker is
                # not keeping up with the glove, and that was previously
                # invisible.  Report it without changing any control decision.
                self._status_best_effort(
                    {
                        "schema": "revo2.physical_agent_status.v1",
                        "domain": "motor",
                        "state": "motion_queue_backlog",
                        "side": side,
                        "superseded_frames": int(discarded),
                    }
                )
            self.last_move_key[side] = key
            self.inflight[side][(plan.session_id, seq)] = (
                generation,
                frame,
                deadline,
                requested_positions,
            )
            self.inflight[side].move_to_end((plan.session_id, seq))
            while len(self.inflight[side]) > self._MAX_INFLIGHT_HISTORY_PER_SIDE:
                self.inflight[side].popitem(last=False)

    def _handle_applied(self, source_side: str, event: Applied, now_ns: int) -> None:
        if event.side != source_side:
            self._abort("worker_applied_side_mismatch", now_ns)
        key = (event.session_id, event.seq)
        expected = self.inflight[source_side].get(key)
        if (
            expected is None
            and event.generation <= self.last_cancel_generation
        ):
            # A shutdown can retire the in-flight ledger after the SDK accepted
            # a write but before its worker ACK reaches this process.
            return
        actual = (
            event.generation,
            event.control_frame_index,
            event.deadline_ns,
            event.requested_raw,
        )
        if expected is None or actual != expected:
            self._abort(f"{source_side}_applied_correlation_mismatch", now_ns)
        if event.applied_monotonic_ns > now_ns:
            self._abort(f"{source_side}_applied_timestamp_in_future", now_ns)
        # Preserve the actual SDK acknowledgement before handling a late ACK.
        # ``applied_monotonic_ns`` is sampled only after ``await hand.move()``
        # returns, so it proves when the SDK acknowledgement became visible,
        # not when the device accepted the write.
        self.state.mark_applied(
            source_side,
            event.seq,
            raw_to_normalized(event.applied_raw),
            event.applied_monotonic_ns,
        )
        self.inflight[source_side].pop(key, None)
        if event.applied_monotonic_ns >= event.deadline_ns:
            reason = f"{source_side}_applied_after_deadline"
            self.state.note_transport_reject(reason)
            # A late return only describes SDK latency.  The write did happen;
            # keep the active session and the other side untouched.

    def _handle_move_dropped(
        self, source_side: str, event: MoveDropped, now_ns: int
    ) -> None:
        """Retire one never-written request without faulting motor control."""
        if event.side != source_side:
            self._abort("worker_dropped_move_side_mismatch", now_ns)
        key = (event.session_id, event.seq)
        expected = self.inflight[source_side].get(key)
        if (
            expected is None
            and event.generation <= self.last_cancel_generation
        ):
            return
        actual = (
            event.generation,
            event.control_frame_index,
            event.deadline_ns,
            event.requested_raw,
        )
        if expected is None or actual != expected:
            self._abort(f"{source_side}_dropped_move_correlation_mismatch", now_ns)
        if event.dropped_monotonic_ns > now_ns:
            self._abort(f"{source_side}_dropped_move_timestamp_in_future", now_ns)
        if event.reason != "deadline_expired":
            self._abort(f"{source_side}_dropped_move_reason_invalid", now_ns)

        self.inflight[source_side].pop(key, None)
        move_key = (
            event.generation,
            event.session_id,
            event.seq,
            event.control_frame_index,
            event.deadline_ns,
            event.requested_raw,
        )
        if self.last_move_key[source_side] == move_key:
            self.last_move_key[source_side] = None

    def _submit_cancel(self, reason: str, now_ns: int) -> None:
        generation = self.state.cancel_generation
        seq = self.state.guard.last_seq
        if type(seq) is not int or seq < 0:
            seq = 0
        session_id = self.state.session_id or "none"
        request = CancelRequest(
            generation=generation,
            session_id=session_id,
            seq=seq,
            control_frame_index=0,
            deadline_ns=now_ns + COMMAND_LEASE_MS * 1_000_000,
            reason=reason or "state_cancelled",
        )
        for side in self.config.actuated_sides:
            self._submit_side_cancel(side, request, now_ns)
        self.last_cancel_generation = generation
        self.last_move_key = {
            side: None for side in self.config.actuated_sides
        }
        self.inflight = {
            side: OrderedDict() for side in self.config.actuated_sides
        }

    def _handle_transport_status(
        self,
        source_side: str,
        event: TransportStatus,
        now_ns: int,
    ) -> None:
        if event.side != source_side:
            self._abort("worker_transport_side_mismatch", now_ns)
        if event.status_monotonic_ns > now_ns:
            self._abort("worker_transport_timestamp_in_future", now_ns)
        detail = event.operation
        if event.detail:
            detail += f":{event.detail}"

        if event.state == "busy":
            # A reconnect owns the side until fresh feedback is proved.  A
            # nested SDK call must not accidentally downgrade that state.
            if self.transport_state[source_side] != "recovering":
                self.transport_state[source_side] = "busy"
                self.state.set_transport_state(
                    source_side,
                    "busy",
                    reason=detail,
                )
            return

        if event.state == "recovering":
            self.transport_state[source_side] = "recovering"
            self.recovery_epoch_ns[source_side] = event.status_monotonic_ns
            self.recovery_ready_pending[source_side] = False
            self.state.set_transport_state(
                source_side,
                "recovering",
                reason=detail,
            )
            # Anything acknowledged before this status belongs to the suspect
            # connection. Keep accepting the latest glove target in state and
            # resume only after post-reconnect motor feedback.
            self.inflight[source_side].clear()
            self.last_move_key[source_side] = None
            return

        assert event.state == "ready"
        epoch_ns = self.recovery_epoch_ns[source_side]
        if self.transport_state[source_side] == "recovering" and epoch_ns is not None:
            side_state = (
                self.state.left if source_side == "left" else self.state.right
            )
            measurement = side_state.measurement
            if (
                measurement is None
                or measurement.measured_agent_monotonic_ns < epoch_ns
                or now_ns - measurement.measured_agent_monotonic_ns
                >= self.config.measurement_max_age_ms * 1_000_000
            ):
                # READY and measurements share one FIFO, but retain a safe
                # fallback if a custom queue implementation reorders them.
                self.recovery_ready_pending[source_side] = True
                return
        self.transport_state[source_side] = "ready"
        self.recovery_epoch_ns[source_side] = None
        self.recovery_ready_pending[source_side] = False
        self.state.set_transport_state(source_side, "ready")
'''


def methods(source):
    tree = ast.parse(source)
    cls = next(node for node in tree.body
               if isinstance(node, ast.ClassDef) and node.name == "PhysicalAgentRuntime")
    return {node.name: node for node in cls.body if isinstance(node, ast.FunctionDef)}


class Fatal(RuntimeError):
    pass


def runtime(*, fixed=True, source=None):
    # When supplied, exercise actual full deployed source in every regression,
    # not just the explicit fixture-equivalence check at the end of this file.
    if source is None:
        path = os.environ.get("REVO2_CORRELATION_SOURCE")
        source = Path(path).read_text() if path else ORIGINAL
    # Compile only the five upstream methods; import no hardware-facing module.
    names = set(methods(ORIGINAL))
    tree = ast.parse(patch._replace_guard(source) if fixed else source)
    cls = next(node for node in tree.body
               if isinstance(node, ast.ClassDef) and node.name == "PhysicalAgentRuntime")
    cls.body = [node for node in cls.body if getattr(node, "name", None) in names]
    isolated = ast.Module(body=[ast.ImportFrom(module="__future__", names=[
        ast.alias(name="annotations")], level=0), cls], type_ignores=[])
    ast.fix_missing_locations(isolated)
    env = dict(normalized_to_raw=lambda values: [round(v * 1000) for v in values],
               raw_to_normalized=lambda values: [v / 1000 for v in values],
               MoveRequest=NS, CancelRequest=NS, OrderedDict=OrderedDict,
               COMMAND_LEASE_MS=200)
    exec(compile(isolated, "<pinned-revo2-methods>", "exec"), env)
    obj = env["PhysicalAgentRuntime"]()
    obj.config = NS(actuated_sides=("left", "right"), measurement_max_age_ms=100)
    obj._MAX_INFLIGHT_HISTORY_PER_SIDE = 256
    obj.last_move_key = {side: None for side in obj.config.actuated_sides}
    obj.inflight = {side: OrderedDict() for side in obj.config.actuated_sides}
    obj.last_cancel_generation = 3
    obj.requests = {side: [] for side in obj.config.actuated_sides}
    obj.statuses, obj.applied, obj.rejects, obj.cancels = [], [], [], []
    obj.transport_state = {side: "ready" for side in obj.config.actuated_sides}
    obj.recovery_epoch_ns = {side: None for side in obj.config.actuated_sides}
    obj.recovery_ready_pending = {side: False for side in obj.config.actuated_sides}
    obj.body_received = 980_000_000
    obj.command_deadline = 1_200_000_000
    obj.seq = 12
    obj.session = "offline-session"
    obj.completed = {side: -1 for side in obj.config.actuated_sides}

    def apply_plan(now):
        deadline = min(obj.command_deadline, obj.body_received + 200_000_000)
        plan = NS(normalized=(0.1,) * 12, session_id=obj.session)
        for side in obj.config.actuated_sides:
            setattr(plan, "apply_" + side, obj.transport_state[side] == "ready"
                    and now < deadline and obj.seq > obj.completed[side])
            setattr(plan, side + "_seq", obj.seq)
            setattr(plan, side + "_control_frame_index", 9)
            setattr(plan, side + "_deadline_ns", deadline)
        return plan

    def mark_applied(side, seq, values, timestamp):
        obj.applied.append((side, seq, values, timestamp))
        obj.completed[side] = seq

    def set_transport(side, state, **kwargs):
        obj.transport_state[side] = state

    obj.state = NS(cancel_generation=3, apply_plan=apply_plan,
                   mark_applied=mark_applied, note_transport_reject=obj.rejects.append,
                   set_transport_state=set_transport, session_id=obj.session,
                   guard=NS(last_seq=obj.seq), left=NS(measurement=None),
                   right=NS(measurement=None))
    for side in obj.config.actuated_sides:
        obj.workers = getattr(obj, "workers", {})
        obj.workers[side] = NS(submit_move=lambda request, side=side:
                               obj.requests[side].append(request) or 0)
    obj._status_best_effort = obj.statuses.append
    obj._submit_side_cancel = lambda side, request, now: obj.cancels.append((side, request))

    def abort(reason, now):
        raise Fatal(reason)

    obj._abort = abort
    return obj


def ack(request, side="right", **changes):
    event = NS(generation=request.generation, session_id=request.session_id,
               seq=request.seq, control_frame_index=request.control_frame_index,
               deadline_ns=request.deadline_ns, requested_raw=request.positions_raw,
               applied_raw=request.positions_raw, side=side,
               applied_monotonic_ns=1_020_000_000,
               dropped_monotonic_ns=request.deadline_ns, reason="deadline_expired")
    event.__dict__.update(changes)
    return event


def test_original_deadline_race_and_patched_immutable_ack():
    for fixed in (False, True):
        obj = runtime(fixed=fixed)
        obj._dispatch_moves(1_000_000_000)
        first = obj.requests["right"][0]
        obj.body_received = 1_010_000_000
        obj._dispatch_moves(1_010_000_000)
        assert first.deadline_ns == 1_180_000_000
        if fixed:
            assert len(obj.requests["right"]) == 1
            obj._handle_applied("right", ack(first), 1_020_000_001)
            assert obj.applied[0][:2] == ("right", 12)
            obj._dispatch_moves(1_030_000_000)
            assert len(obj.requests["right"]) == 1
        else:
            assert len(obj.requests["right"]) == 2
            assert obj.requests["right"][1].deadline_ns == 1_200_000_000
            with pytest.raises(Fatal, match="right_applied_correlation_mismatch"):
                obj._handle_applied("right", ack(first), 1_020_000_001)


@pytest.mark.parametrize("field,value", [
    ("generation", 99), ("control_frame_index", 99), ("deadline_ns", 999),
    ("requested_raw", (999,) * 6), ("session_id", "unknown"), ("seq", 999),
])
def test_wrong_ack_fields_remain_fatal(field, value):
    obj = runtime()
    obj._dispatch_moves(1_000_000_000)
    with pytest.raises(Fatal, match="right_applied_correlation_mismatch"):
        obj._handle_applied("right", ack(obj.requests["right"][0], **{field: value}),
                            1_020_000_001)
    assert obj.applied == []


def test_unknown_and_duplicate_current_generation_ack_are_fatal():
    obj = runtime()
    obj._dispatch_moves(1_000_000_000)
    event = ack(obj.requests["right"][0])
    obj._handle_applied("right", event, 1_020_000_001)
    with pytest.raises(Fatal, match="right_applied_correlation_mismatch"):
        obj._handle_applied("right", event, 1_020_000_002)
    event.seq += 1
    with pytest.raises(Fatal, match="right_applied_correlation_mismatch"):
        obj._handle_applied("right", event, 1_020_000_003)


def test_missing_ack_never_renews_or_overwrites_its_dispatch():
    obj = runtime()
    obj._dispatch_moves(1_000_000_000)
    first = obj.requests["right"][0]
    expected = obj.inflight["right"][(first.session_id, first.seq)]
    for now in (1_010_000_000, 1_190_000_000, 1_210_000_000):
        obj.body_received = now
        obj._dispatch_moves(now)
    assert len(obj.requests["right"]) == 1
    assert obj.inflight["right"][(first.session_id, first.seq)] == expected
    assert obj.applied == []


@pytest.mark.parametrize("changes,reason", [
    ({"side": "left"}, "worker_applied_side_mismatch"),
    ({"applied_monotonic_ns": 1_030_000_000}, "right_applied_timestamp_in_future"),
])
def test_wrong_side_and_future_ack_stay_fatal(changes, reason):
    obj = runtime()
    obj._dispatch_moves(1_000_000_000)
    with pytest.raises(Fatal, match=reason):
        obj._handle_applied("right", ack(obj.requests["right"][0], **changes),
                            1_020_000_001)


def test_original_deadline_is_not_extended_and_late_ack_stays_observable():
    obj = runtime()
    obj._dispatch_moves(1_000_000_000)
    first = obj.requests["right"][0]
    obj.body_received = 1_010_000_000
    obj._dispatch_moves(1_010_000_000)
    obj._handle_applied("right", ack(first, applied_monotonic_ns=1_190_000_000),
                        1_190_000_001)
    assert obj.rejects == ["right_applied_after_deadline"]
    assert len(obj.requests["right"]) == 1


def test_newer_sequence_does_not_wait_for_old_ack_or_queue_eviction():
    obj = runtime()
    obj._dispatch_moves(1_000_000_000)
    first = obj.requests["right"][0]
    obj.seq += 1
    obj.workers["right"].submit_move = lambda request: obj.requests["right"].append(request) or 1
    obj._dispatch_moves(1_010_000_000)
    assert len(obj.inflight["right"]) == 2
    assert obj.statuses[-1]["state"] == "motion_queue_backlog"
    obj._handle_applied("right", ack(first), 1_020_000_001)
    obj._handle_applied("right", ack(obj.requests["right"][1]), 1_020_000_002)
    assert [entry[1] for entry in obj.applied] == [12, 13]


def test_deadline_drop_retires_envelope_and_allows_still_valid_retry():
    obj = runtime()
    obj._dispatch_moves(1_000_000_000)
    first = obj.requests["right"][0]
    obj._handle_move_dropped("right", ack(first), first.deadline_ns)
    assert not obj.inflight["right"] and obj.last_move_key["right"] is None
    obj.body_received = 1_180_000_000
    obj._dispatch_moves(1_180_000_001)
    assert len(obj.requests["right"]) == 2
    assert obj.requests["right"][1].deadline_ns == obj.command_deadline
    obj._handle_applied("right", ack(obj.requests["right"][1]), 1_190_000_000)


def test_wrong_drop_envelope_remains_fatal():
    obj = runtime()
    obj._dispatch_moves(1_000_000_000)
    with pytest.raises(Fatal, match="right_dropped_move_correlation_mismatch"):
        obj._handle_move_dropped("right", ack(obj.requests["right"][0], deadline_ns=1),
                                 1_180_000_000)


def test_cancel_boundary_keeps_existing_late_ack_exception():
    obj = runtime()
    obj._dispatch_moves(1_000_000_000)
    first = obj.requests["right"][0]
    obj.state.cancel_generation += 1
    obj._submit_cancel("disarm", 1_010_000_000)
    assert len(obj.cancels) == 2
    assert not any(obj.inflight.values())
    obj._handle_applied("right", ack(first), 1_020_000_001)
    assert obj.applied == []


def transport_event(side, state, now):
    return NS(side=side, state=state, operation="reconnect", detail="",
              status_monotonic_ns=now)


def test_left_recovery_does_not_retire_right_and_right_recovery_can_resend():
    obj = runtime()
    obj._dispatch_moves(1_000_000_000)
    first = obj.requests["right"][0]
    obj._handle_transport_status("left", transport_event("left", "recovering", 1_010_000_000),
                                 1_010_000_001)
    assert not obj.inflight["left"] and obj.inflight["right"]
    obj._handle_applied("right", ack(first), 1_020_000_001)
    obj.seq += 1
    obj._dispatch_moves(1_030_000_000)
    obj._handle_transport_status("right", transport_event("right", "recovering", 1_040_000_000),
                                 1_040_000_001)
    obj._dispatch_moves(1_045_000_000)
    assert len(obj.requests["right"]) == 2
    ready = transport_event("right", "ready", 1_050_000_000)
    obj._handle_transport_status("right", ready, 1_050_000_001)
    assert obj.recovery_ready_pending["right"]
    obj.state.right.measurement = NS(measured_agent_monotonic_ns=1_050_000_000)
    obj._handle_transport_status("right", ready, 1_050_000_001)
    obj._dispatch_moves(1_060_000_000)
    assert len(obj.requests["right"]) == 3
    obj._handle_applied("right", ack(obj.requests["right"][-1]), 1_070_000_000)


def test_unexpected_ack_after_recovery_boundary_stays_fatal():
    # Worker FIFO/recovery contract forbids an old ACK after RECOVERING; retain
    # the original fail-closed behavior rather than globally ignoring misses.
    obj = runtime()
    obj._dispatch_moves(1_000_000_000)
    first = obj.requests["right"][0]
    obj._handle_transport_status("right", transport_event("right", "recovering", 1_010_000_000),
                                 1_010_000_001)
    with pytest.raises(Fatal, match="right_applied_correlation_mismatch"):
        obj._handle_applied("right", ack(first), 1_020_000_001)


def test_other_side_replacement_generation_cannot_overwrite_existing_request():
    obj = runtime()
    obj._dispatch_moves(1_000_000_000)
    first = obj.requests["right"][0]
    obj.state.cancel_generation += 1
    obj.last_cancel_generation = obj.state.cancel_generation
    obj._dispatch_moves(1_010_000_000)
    assert len(obj.requests["right"]) == 1
    obj._handle_applied("right", ack(first), 1_020_000_001)
    assert obj.applied


def git(root, *args):
    return subprocess.run(["git", "-C", str(root), *args], check=True, text=True,
                          capture_output=True).stdout.strip()


@pytest.fixture
def checkout(tmp_path, monkeypatch):
    root = tmp_path / "base"
    root.mkdir()
    git(root, "init")
    git(root, "config", "user.name", "Offline Test")
    git(root, "config", "user.email", "offline@example.invalid")
    source = root / patch.SOURCE_PATH
    source.parent.mkdir(parents=True)
    source.write_text(ORIGINAL)
    git(root, "add", ".")
    git(root, "commit", "-m", "offline source fixture")
    monkeypatch.setattr(patch, "BASE_COMMIT", git(root, "rev-parse", "HEAD"))
    monkeypatch.setattr(patch, "SOURCE_BLOB", patch.git_blob(source.read_bytes()))
    return root


def test_generator_independent_reproducible_output_preserves_input(checkout, tmp_path):
    original = (checkout / patch.SOURCE_PATH).read_bytes()
    receipt = patch.generate(checkout, tmp_path / "candidate-a")
    second = patch.generate(checkout, tmp_path / "candidate-b")
    assert receipt == second
    assert (checkout / patch.SOURCE_PATH).read_bytes() == original
    assert git(checkout, "status", "--porcelain") == ""
    for name in ("candidate-a", "candidate-b"):
        root = tmp_path / name
        assert (root / patch.SOURCE_PATH).read_bytes() == patch.patch_source(original)
        assert json.loads((root / patch.RECEIPT_NAME).read_text()) == receipt
        assert git(root, "rev-parse", "HEAD") == patch.BASE_COMMIT
        assert set(git(root, "status", "--porcelain").splitlines()) == {
            "M src/revo2_control/sonic_physical_agent.py", "?? " + patch.RECEIPT_NAME}
    assert (checkout / patch.SOURCE_PATH).stat().st_ino != (
        tmp_path / "candidate-a" / patch.SOURCE_PATH).stat().st_ino


def test_release_is_clean_reproducible_and_has_exact_parent_and_diff(checkout, tmp_path):
    original = (checkout / patch.SOURCE_PATH).read_bytes()
    base_head = git(checkout, "rev-parse", "HEAD")
    base_refs = git(checkout, "show-ref")
    first = patch.generate(checkout, tmp_path / "release-a", release=True)
    second = patch.generate(checkout, tmp_path / "release-b", release=True)
    assert first == second
    assert first["release_commit"] != base_head
    assert first["release_parent"] == base_head
    assert (checkout / patch.SOURCE_PATH).read_bytes() == original
    assert git(checkout, "rev-parse", "HEAD") == base_head
    assert git(checkout, "show-ref") == base_refs
    assert git(checkout, "status", "--porcelain", "--untracked-files=all") == ""
    for name in ("release-a", "release-b"):
        root = tmp_path / name
        assert git(root, "rev-parse", "HEAD") == first["release_commit"]
        assert git(root, "rev-parse", "HEAD^{tree}") == first["release_tree"]
        assert git(root, "rev-list", "--parents", "-n", "1", "HEAD").split() == [
            first["release_commit"], base_head]
        assert set(git(root, "diff", "--name-only", base_head, "HEAD").splitlines()) == {
            patch.SOURCE_PATH.as_posix(), patch.RECEIPT_NAME}
        assert git(root, "status", "--porcelain", "--untracked-files=all") == ""
        assert (root / patch.SOURCE_PATH).read_bytes() == patch.patch_source(original)
        receipt = json.loads((root / patch.RECEIPT_NAME).read_text())
        assert receipt == {key: value for key, value in first.items()
                           if not key.startswith("release_")}
        assert "release_commit" not in receipt and "release_tree" not in receipt
        assert git(root, "show", "-s", "--format=%an|%ae|%aI|%cn|%ce|%cI") == "|".join([
            patch.RELEASE_NAME, patch.RELEASE_EMAIL, patch.RELEASE_DATE,
            patch.RELEASE_NAME, patch.RELEASE_EMAIL, patch.RELEASE_DATE])
        assert git(root, "show", "-s", "--format=%B") == patch.RELEASE_MESSAGE
        assert "\ngpgsig " not in git(root, "cat-file", "-p", "HEAD")


def test_release_ignores_user_config_identity_signing_hooks_and_git_overrides(
        checkout, tmp_path, monkeypatch):
    control = patch.generate(checkout, tmp_path / "control", release=True)
    hooks = tmp_path / "hostile-hooks"
    hooks.mkdir()
    marker = tmp_path / "hook-ran"
    for name in ("pre-commit", "commit-msg", "post-checkout", "reference-transaction"):
        script = hooks / name
        script.write_text(f"#!/bin/sh\necho unexpected > '{marker}'\nexit 1\n")
        script.chmod(0o755)
    config = tmp_path / "user.gitconfig"
    config.write_text(f"[core]\n hooksPath = {hooks}\n autocrlf = true\n"
                      "[commit]\n gpgSign = true\n"
                      "[gpg]\n program = /definitely/missing/gpg\n"
                      "[user]\n name = Wrong User\n email = wrong@example.invalid\n")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(config))
    monkeypatch.setenv("GIT_AUTHOR_NAME", "Wrong Author")
    monkeypatch.setenv("GIT_COMMITTER_DATE", "2001-01-01T00:00:00+00:00")
    monkeypatch.setenv("GIT_INDEX_FILE", str(tmp_path / "wrong-index"))
    monkeypatch.setenv("GIT_DIR", str(tmp_path / "wrong-git-dir"))
    monkeypatch.setenv("GIT_WORK_TREE", str(tmp_path / "wrong-work-tree"))
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", "commit.gpgsign")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", "true")
    candidate = patch.generate(checkout, tmp_path / "isolated", release=True)
    assert candidate == control
    assert not marker.exists()
    assert not (tmp_path / "wrong-index").exists()
    assert patch._git(tmp_path / "isolated", "status", "--porcelain") == ""


def test_release_cli_prints_external_commit_and_tree(checkout, tmp_path, capsys):
    output = tmp_path / "cli-release"
    assert patch.main(["--source-root", str(checkout), "--output-root", str(output),
                       "--release"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["release_commit"] == git(output, "rev-parse", "HEAD")
    assert result["release_tree"] == git(output, "rev-parse", "HEAD^{tree}")
    assert git(checkout, "rev-parse", "HEAD") == patch.BASE_COMMIT


@pytest.mark.parametrize("release", [False, True])
@pytest.mark.parametrize("kind", ["dirty", "untracked", "wrong-head", "wrong-blob"])
def test_generator_refuses_changed_source_before_creating_output(
        checkout, tmp_path, monkeypatch, kind, release):
    if kind == "dirty":
        (checkout / patch.SOURCE_PATH).write_text(ORIGINAL + "\n")
    elif kind == "untracked":
        (checkout / "untracked").write_text("unexpected")
    elif kind == "wrong-head":
        monkeypatch.setattr(patch, "BASE_COMMIT", "0" * 40)
    else:
        monkeypatch.setattr(patch, "SOURCE_BLOB", "0" * 40)
    output = tmp_path / "candidate"
    with pytest.raises(patch.PatchError):
        patch.generate(checkout, output, release=release)
    assert not output.exists()


@pytest.mark.parametrize("release", [False, True])
@pytest.mark.parametrize("kind", ["same", "nested", "existing", "symlink"])
def test_generator_refuses_unsafe_output(checkout, tmp_path, kind, release):
    output = {"same": checkout, "nested": checkout / "candidate",
              "existing": tmp_path / "exists", "symlink": tmp_path / "link"}[kind]
    if kind == "existing":
        output.mkdir()
    elif kind == "symlink":
        output.symlink_to(tmp_path / "missing")
    with pytest.raises(patch.PatchError):
        patch.generate(checkout, output, release=release)
    assert git(checkout, "status", "--porcelain") == ""


def test_pinned_source_identity_and_guard_fail_closed():
    assert patch.BASE_COMMIT == "bbde633377f4c2e1771595d34867392e449b7470"
    assert patch.SOURCE_BLOB == "f2f860039a71f19af79e98b2f70ec616570a01c7"
    with pytest.raises(patch.PatchError, match="source blob"):
        patch.patch_source(ORIGINAL.encode())
    for value in ("", ORIGINAL + ORIGINAL, patch._replace_guard(ORIGINAL)):
        with pytest.raises(patch.PatchError, match="exactly one"):
            patch._replace_guard(value)


def test_optional_exact_full_deployed_source():
    path = os.environ.get("REVO2_CORRELATION_SOURCE")
    if not path:
        pytest.skip("set REVO2_CORRELATION_SOURCE to verify locally fetched full source")
    original = Path(path).read_bytes()
    patched = patch.patch_source(original)
    before, after = methods(original), methods(patched)
    for name, fixture in methods(ORIGINAL).items():
        assert ast.dump(before[name]) == ast.dump(fixture), name
    assert set(before) == set(after)
    changed = [name for name in before if ast.dump(before[name]) != ast.dump(after[name])]
    assert changed == ["_dispatch_moves"]
    # Also exercise the full-source-derived methods with the same fake harness.
    obj = runtime(source=original.decode())
    obj._dispatch_moves(1_000_000_000)
    obj.body_received = 1_010_000_000
    obj._dispatch_moves(1_010_000_000)
    assert len(obj.requests["right"]) == 1
    obj._handle_applied("right", ack(obj.requests["right"][0]), 1_020_000_001)
