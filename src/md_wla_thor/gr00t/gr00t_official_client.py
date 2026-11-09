#!/usr/bin/env python3
"""State44/Revo2 adapter for SONIC's official ``run_vla_inference`` loop.

The adapter does not schedule actions.  SONIC owns inference cadence, latency
compensation, 50 Hz selection, pause behavior, and final-row saturation.  This
module only supplies observations and publishes the row SONIC selected.
"""
from __future__ import annotations

import argparse
from collections import deque
from concurrent.futures import ThreadPoolExecutor
import importlib
from pathlib import Path
import sys
import time

import numpy as np


HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from md_wla_thor.md_wla_live_control import MemorySink, encode_v4_packet  # noqa: E402


def live_state44_sample(sensors, prompt):
    """Build the current State44 sample from the existing accepted sensor caches."""
    from md_wla_thor.md_wla_continuous_control import viewer_hand_measured

    hands = viewer_hand_measured(type("Source", (), {"sensors": sensors})())
    state = sensors.latest_body_state44
    return {
        "video.ego_view": np.asarray(sensors.latest_gr00t_image),
        "state.body": state["body"],
        "state.left_revo2": np.asarray(hands["left"], dtype=np.float32),
        "state.right_revo2": np.asarray(hands["right"], dtype=np.float32),
        "state.projected_gravity": state["projected_gravity"],
        "prompt": prompt,
    }


class HandMemorySink:
    """Non-network capture with the same ``offer_row`` surface as Revo2 sender."""

    def __init__(self):
        self.rows = []
        self.closed = False

    def offer_row(self, row, **_kwargs):
        self.rows.append(row)

    def close(self):
        self.closed = True


def state44_observation(sample, prompt=None):
    """Map one recorded/live snapshot to the NEW_EMBODIMENT policy names."""
    if hasattr(sample, "to_policy_observation"):
        observation = sample.to_policy_observation()
        if prompt is not None:
            observation["language"]["annotation.human.task_description"] = [[prompt]]
        return observation
    image = np.asarray(sample["video.ego_view"])
    language = prompt if prompt is not None else sample["prompt"]
    return {
        "video": {"ego_view": image[None, None]},
        "state": {
            key: np.asarray(sample["state." + key], dtype=np.float32)[None, None]
            for key in ("body", "left_revo2", "right_revo2", "projected_gravity")
        },
        "language": {"annotation.human.task_description": [[language]]},
    }


class LiveOfficialRevo2Runtime:
    """Official-loop runtime using existing live observations and owned senders.

    The robot session constructs and owns ``body_sink`` and ``hand_sender``; this
    adapter neither opens nor closes them and therefore cannot create a duplicate
    controller or Revo2 session.
    """

    motion_action_key = "motion_token"
    left_action_key = "left_revo2"
    right_action_key = "right_revo2"
    initially_paused = True

    def __init__(self, policy, observation_supplier, body_sink, hand_sender, command_reader):
        self.policy = policy
        self.observation_supplier = observation_supplier
        self.body_sink = body_sink
        self.hand_sender = hand_sender
        self.command_reader = command_reader
        self.frame = 0

    def prepare_observation(self, prompt):
        sample = self.observation_supplier(prompt)
        return None if sample is None else state44_observation(sample, prompt)

    def read_command(self):
        return self.command_reader()

    def publish_action(self, motion, frame_index, left, right, action_index):
        frame = int(np.asarray(frame_index).reshape(-1)[0])
        self.body_sink.send(encode_v4_packet(np.asarray(motion, dtype=np.float32).tolist(), frame))
        self.hand_sender.offer_row({
            "index": int(action_index),
            "frame_index": frame,
            "now_ns": time.monotonic_ns(),
            "left_radians": np.asarray(left, dtype=np.float32).tolist(),
            "right_radians": np.asarray(right, dtype=np.float32).tolist(),
        })

    def publish_initial_pose(self):
        return None

    def toggle_control(self):
        return None

    def close(self):
        return None


class OfficialRevo2Runtime:
    """Thin transport adapter consumed by SONIC's official loop."""

    motion_action_key = "motion_token"
    left_action_key = "left_revo2"
    right_action_key = "right_revo2"
    initially_paused = False

    def __init__(
        self,
        sample,
        policy,
        *,
        body_sink=None,
        hand_sink=None,
        monotonic=time.monotonic,
        sleep=time.sleep,
    ):
        self.sample = sample
        self.policy = policy
        self.body_sink = body_sink if body_sink is not None else MemorySink()
        self.hand_sink = hand_sink if hand_sink is not None else HandMemorySink()
        self.monotonic = monotonic
        self.sleep = sleep
        self.commands = deque()
        self.published = []
        self.chunks = []

    def prepare_observation(self, prompt):
        return state44_observation(self.sample, prompt)

    def read_command(self):
        return self.commands.popleft() if self.commands else None

    def publish_action(self, motion, frame_index, left, right, action_index):
        frame = int(np.asarray(frame_index).reshape(-1)[0])
        packet = encode_v4_packet(np.asarray(motion, dtype=np.float32).tolist(), frame)
        self.body_sink.send(packet)
        row = {
            "index": int(action_index),
            "frame_index": frame,
            "now_ns": int(self.monotonic() * 1_000_000_000),
            # Existing Revo2 sender field names are historical; values stay raw SDK units.
            "left_radians": np.asarray(left, dtype=np.float32).tolist(),
            "right_radians": np.asarray(right, dtype=np.float32).tolist(),
        }
        self.hand_sink.offer_row(row)
        self.published.append(row)

    def action_chunk_received(self, delay, first_index):
        self.chunks.append({"inference_seconds": float(delay), "first_index": int(first_index)})

    def publish_initial_pose(self):
        return None

    def toggle_control(self):
        return None

    def close(self):
        # Injected sinks are caller-owned.  In particular, closing a live Revo2
        # sender here would duplicate the existing robot-session lifecycle.
        return None


def run_recorded_official_loop(
    sample,
    policy,
    *,
    publish_steps,
    body_sink=None,
    hand_sink=None,
    monotonic=time.monotonic,
    sleep=time.sleep,
    timeout_s=30.0,
):
    """Run one sample through the actual SONIC loop with memory transports.

    ``sample`` is either ``gr00t_adapter.Observation`` or a mapping containing
    ``video.ego_view``, four ``state.*`` arrays, and ``prompt``. ``policy`` is an
    official ``PolicyClient`` or compatible wrapper. No command socket is opened.
    """
    from gear_sonic.scripts.run_vla_inference import InferenceConfig, run_inference_loop

    runtime = OfficialRevo2Runtime(
        sample,
        policy,
        body_sink=body_sink,
        hand_sink=hand_sink,
        monotonic=monotonic,
        sleep=sleep,
    )
    prompt = sample.prompt if hasattr(sample, "prompt") else sample["prompt"]
    config = InferenceConfig(
        embodiment_tag="new_embodiment",
        prompt=prompt,
        action_publish_rate=50,
        action_horizon=40,
        rate=2.5,
    )
    deadline = time.monotonic() + timeout_s
    run_inference_loop(
        config,
        runtime,
        stop_requested=lambda: (
            len(runtime.published) >= publish_steps or time.monotonic() >= deadline
        ),
    )
    if len(runtime.published) < publish_steps:
        raise TimeoutError(
            f"official loop published {len(runtime.published)}/{publish_steps} rows in {timeout_s}s"
        )
    return {
        "selected_indices": [row["index"] for row in runtime.published],
        "chunks": runtime.chunks,
        "body_packets": list(runtime.body_sink.packets),
        "hand_rows": list(runtime.hand_sink.rows),
    }


def load_recorded_sample(path, prompt):
    with np.load(path, allow_pickle=False) as arrays:
        sample = {key: np.asarray(arrays[key]) for key in arrays.files}
    sample["prompt"] = prompt
    return sample



def service_live_hands(source, hands, pause_hands, command, entry_args, now):
    """Apply explicit hand modes without body or acknowledgement authorization."""
    from md_wla_thor.md_wla_body_control import request_hand_mode
    from md_wla_thor.md_wla_continuous_control import hand_body_ready

    # Body readiness and pause remain diagnostics for the shared whole-body loop;
    # neither grants authority to fresh hand rows.  The sender's explicit permit
    # and its own target deadline are authoritative for hand publication.
    body_ready = hand_body_ready(source, now)
    paused_sample = getattr(getattr(source, "sensors", None), "body_operator_paused", None)
    paused = bool(paused_sample and 0 <= now - paused_sample[1] < 500_000_000
                  and paused_sample[0])
    if command in ("disarm", "stop"):
        hands.request_mode(command)
    elif command in ("arm", "enable", "hold"):
        _accepted, detail = request_hand_mode(hands, source, command)
        print("hand " + command + ": " + detail, flush=True)
    hands.tick(now_ns=lambda: now)
    return body_ready, paused


def run_existing_session_live(
    entry_args,
    *,
    policy_host,
    policy_port,
    prompt,
    refresh_clock=None,
):
    """Run official GR00T inside the existing Thor observation/transport lifecycle.

    This function is the sole owner of the source and publishers it constructs. SONIC's
    injected runtime deliberately has no transport cleanup of its own, so shutdown order
    remains source, Revo2 sender, body sink, then PolicyClient. Controller initial-pose and
    start/stop operations remain at the robot console; ``i`` and ``k`` are therefore no-ops.
    """
    from gear_sonic.scripts.run_vla_inference import InferenceConfig, main as sonic_main
    from gr00t.policy.server_client import PolicyClient
    from md_wla_thor.md_wla_body_control import ConsoleCommands, ZmqBodySink
    from md_wla_thor.md_wla_continuous_control import publish_viewer_sample, viewer_counters
    from md_wla_thor.md_wla_live_control import load_clock
    from md_wla_thor.md_wla_plan_bridge import read_json, save_json
    from md_wla_thor.md_wla_revo2_live import Revo2HandCommandSender
    from md_wla_thor.md_wla_stream_runtime import ShadowSource

    boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    clock = load_clock(
        entry_args.clock_map,
        entry_args.clock_evidence,
        robot_boot_id=entry_args.robot_boot_id,
        thor_boot_id=boot,
        now_ns=time.monotonic_ns(),
    )
    session = __import__("uuid").uuid4().hex
    body = hands = source = policy = viewer = None
    worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="gr00t-clock-renewal")
    pending = None
    warming = None
    next_probe = clock.local_start_ns + 60_000_000_000
    started_ns = time.monotonic_ns()
    deadline_ns = (
        started_ns + int(entry_args.duration_s * 1_000_000_000)
        if entry_args.duration_s
        else None
    )
    pause_hands = None  # compatibility argument; body pause is diagnostic for hands
    cached_sample = None
    latest_viewer_row = None
    next_viewer_ns = 0
    publication_paused = True
    cleanup_errors = []
    try:
        if getattr(entry_args, "viewer", False):
            from md_wla_common.md_wla_site import ROOT
            from md_wla_thor.md_wla_viewer import ViewerServer, ViewerStore

            requested = getattr(entry_args, "viewer_port", None)
            if not requested:
                raise ValueError("--viewer requires a resolved --viewer-port")
            viewer = ViewerServer(
                ViewerStore(),
                port=requested,
                bind=getattr(entry_args, "viewer_bind", "0.0.0.0"),
                assets_root=getattr(entry_args, "viewer_assets", None) or ROOT / "assets/viewer",
            )
            viewer.start()
            print("VIEWER_READ_ONLY " + viewer.url, flush=True)
            print(
                "VIEWER_READ_ONLY note: monitoring only; no control endpoint exists. "
                "Bind is " + str(viewer.bind) + ".",
                flush=True,
            )
        body = ZmqBodySink(entry_args.body_bind, permit_actuation=True)
        if entry_args.permit_hand_actuation:
            hands = Revo2HandCommandSender(
                entry_args.hand_command_endpoint,
                session_id=session,
                permit_actuation=True,
                permit_measured_hold=getattr(entry_args, "enable_at_measured_hold", False),
            ).start()
        source = ShadowSource(
            entry_args.site,
            gr00t=True,
            observation_binding=read_json(entry_args.observation_binding),
            clock=clock,
            hand_command_session=session if hands else None,
            observation_lease_ms=entry_args.observation_lease_ms,
            hand_state_hold_ms=entry_args.hand_state_hold_ms,
        )
        console = ConsoleCommands(accepted=("p", "arm", "enable", "hold", "disarm", "done"))

        def observation(task):
            # Only the main loop owns source.poll(). The inference worker reads an
            # immutable copy prepared from accepted caches by that owner.
            sample = cached_sample
            if sample is None:
                return None
            return {**sample, "prompt": task}

        class OwnedRuntime(LiveOfficialRevo2Runtime):
            initially_paused = True

            def read_command(self):
                nonlocal cached_sample, clock, pending, warming, next_probe, source
                nonlocal next_viewer_ns, publication_paused
                # The official main loop is the sole ZMQ/cache owner. The worker
                # only consumes cached_sample through observation().
                now = time.monotonic_ns()
                source.poll()
                try:
                    cached_sample = live_state44_sample(source.sensors, prompt)
                except (AttributeError, KeyError, TypeError):
                    cached_sample = None
                command = console.poll()
                if command == "done" or (deadline_ns is not None and now >= deadline_ns):
                    raise KeyboardInterrupt
                if command == "p":
                    # SONIC toggles its scheduler state after read_command returns.
                    # Mirror that transition for the pump-less viewer sample.
                    publication_paused = not publication_paused

                if (
                    refresh_clock is not None
                    and pending is None
                    and warming is None
                    and now >= next_probe
                ):
                    pending = worker.submit(refresh_clock)
                    next_probe = now + 10_000_000_000
                if pending is not None and pending.done():
                    renewed_clock, renewed_site, renewed_binding = pending.result()
                    warming = (
                        ShadowSource(
                            renewed_site,
                            gr00t=True,
                            observation_binding=read_json(renewed_binding),
                            clock=renewed_clock,
                            hand_command_session=session if hands else None,
                            observation_lease_ms=entry_args.observation_lease_ms,
                            hand_state_hold_ms=entry_args.hand_state_hold_ms,
                        ),
                        renewed_clock,
                    )
                    pending = None
                if warming is not None:
                    replacement, renewed_clock = warming
                    replacement.poll()
                    try:
                        live_state44_sample(replacement.sensors, prompt)
                    except (AttributeError, KeyError, TypeError):
                        # The replacement shares the normal GR00T observation path;
                        # keep warming until its measured four-frame history is ready.
                        pass
                    else:
                        previous = source
                        source = replacement
                        clock = renewed_clock
                        warming = None
                        next_probe = clock.local_start_ns + 60_000_000_000
                        previous.close()

                if hands is not None:
                    service_live_hands(source, hands, pause_hands, command, entry_args, now)
                if viewer is not None and now >= next_viewer_ns:
                    publish_viewer_sample(
                        viewer,
                        source,
                        hands,
                        latest_viewer_row,
                        now,
                        viewer_counters(None, body, hands),
                        pump=None,
                        publication_paused=publication_paused,
                    )
                    next_viewer_ns = now + 50_000_000
                if hands is not None and command in ("arm", "enable", "hold", "disarm"):
                    return None
                return command

            def publish_action(self, motion, frame_index, left, right, action_index):
                nonlocal latest_viewer_row
                # Body, hands, and viewer use the same official selected row. Encode
                # the body token once; packet_hex is only its read-only representation.
                frame = int(np.asarray(frame_index).reshape(-1)[0])
                packet = encode_v4_packet(np.asarray(motion, dtype=np.float32).tolist(), frame)
                body.send(packet)
                now = time.monotonic_ns()
                latest_viewer_row = {
                    "index": int(action_index),
                    "frame_index": frame,
                    "now_ns": now,
                    "packet_hex": packet.hex(),
                    "left_radians": np.asarray(left, dtype=np.float32).tolist(),
                    "right_radians": np.asarray(right, dtype=np.float32).tolist(),
                }
                if hands is not None:
                    hands.offer_row(latest_viewer_row)

            def publish_initial_pose(self):
                print("Initial pose remains owned by the robot console; no command sent.", flush=True)

            def toggle_control(self):
                print("Controller lifecycle remains owned by the robot console; no command sent.", flush=True)

            def close(self):
                return None

        policy = PolicyClient(host=policy_host, port=policy_port)
        runtime = OwnedRuntime(policy, observation, body, hands or HandMemorySink(), lambda: None)
        sonic_main(
            InferenceConfig(
                host=policy_host,
                port=policy_port,
                embodiment_tag="new_embodiment",
                prompt=prompt,
            ),
            runtime=runtime,
        )
        return 0
    except KeyboardInterrupt:
        return 0
    finally:
        def cleanup(action):
            try:
                action()
            except Exception as error:
                cleanup_errors.append(str(error))

        if hands is not None and hands.is_alive():
            cleanup(lambda: hands.request_mode("stop"))
        if source is not None:
            cleanup(source.close)
        if warming is not None:
            cleanup(warming[0].close)
        if hands is not None:
            cleanup(hands.close)
        if body is not None:
            cleanup(body.close)
        close = getattr(policy, "close", None)
        if close is not None:
            cleanup(close)
        if viewer is not None:
            # Serialize history only after every action-producing resource stopped.
            cleanup(viewer.close)

            def save_viewer_history():
                output = Path(entry_args.output)
                output.mkdir(parents=True, exist_ok=True)
                save_json(
                    output / "viewer_history.json",
                    {
                        "schema": "md_wla.viewer_history.v1",
                        "snapshot": viewer.store.snapshot(),
                        **viewer.store.history(),
                    },
                )

            cleanup(save_viewer_history)
        worker.shutdown(wait=False, cancel_futures=True)
        if cleanup_errors:
            print("GR00T cleanup errors: " + "; ".join(cleanup_errors), flush=True)

def _load_factory(spec):
    module_name, separator, attribute = spec.partition(":")
    if not separator:
        raise ValueError("live runtime factory must be module:callable")
    return getattr(importlib.import_module(module_name), attribute)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--recorded-sample", type=Path)
    parser.add_argument("--live-runtime-factory",
                        help="module:callable returning an owned LiveOfficialRevo2Runtime")
    parser.add_argument("--prompt", required=True)
    parser.add_argument("--policy-host", default="127.0.0.1")
    parser.add_argument("--policy-port", type=int, default=5550)
    parser.add_argument("--publish-steps", type=int, default=8)
    args = parser.parse_args(argv)
    from gr00t.policy.server_client import PolicyClient

    if bool(args.recorded_sample) == bool(args.live_runtime_factory):
        parser.error("choose exactly one of --recorded-sample or --live-runtime-factory")
    policy = PolicyClient(host=args.policy_host, port=args.policy_port)
    try:
        if args.recorded_sample:
            result = run_recorded_official_loop(
                load_recorded_sample(args.recorded_sample, args.prompt),
                policy,
                publish_steps=args.publish_steps,
            )
            print({key: value for key, value in result.items() if key != "body_packets"})
        else:
            from gear_sonic.scripts.run_vla_inference import InferenceConfig, main as sonic_main

            runtime = _load_factory(args.live_runtime_factory)(policy=policy, prompt=args.prompt)
            sonic_main(InferenceConfig(host=args.policy_host, port=args.policy_port,
                                       embodiment_tag="new_embodiment", prompt=args.prompt),
                       runtime=runtime)
    finally:
        close = getattr(policy, "close", None)
        if close is not None:
            close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
