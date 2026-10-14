#!/usr/bin/env python3
"""Minimal dual-hand feedback publisher for the BrainCo Revo2 6-DOF hand.

Runs ON the robot (where both hands are connected over USB serial). On connect
it calls ``set_unit_mode_normalized()`` (a config write, explicitly authorized),
then reads both hands' motor state in a loop and publishes a
``revo2.feedback.v3`` packet over ZMQ PUB to ``tcp://0.0.0.0:5561`` (msgpack).

This is deliberately NOT the full ``sonic_physical_agent``: it opens no command
SUB, no body-control SUB, no tactile WAL and never sends a move/stop command. It
only reports measurement. Command-side feedback fields are therefore filled with
safe "no command / no lease" defaults.

Reuses the deployed ``revo2_control`` package (Revo2Hand + sonic_contract) so the
raw->normalized scaling and SDK transport stay identical to the verified worker.

Exit 0 only on clean SIGINT/SIGTERM shutdown. Any connect/identity/read fault
raises and exits non-zero without a recovery loop that would write config again.
"""
from __future__ import annotations

import argparse
import asyncio
import signal
import sys
import time
import uuid
from typing import Optional

import msgpack
import zmq

from revo2_control.hand import Revo2Hand
from revo2_control.sonic_contract import (
    CANONICAL_CHANNEL_ORDER,
    raw_to_normalized,
)
from revo2_control.sonic_hand_identity import (
    device_info_snapshot,
    verify_hand_device,
)

FEEDBACK_SCHEMA_V3 = "revo2.feedback.v3"
DEFAULT_BIND = "tcp://0.0.0.0:5561"


class FeedbackPublisher:
    def __init__(self, bind: str) -> None:
        self._ctx = zmq.Context()
        self._pub = self._ctx.socket(zmq.PUB)
        self._pub.setsockopt(zmq.LINGER, 0)
        self._pub.setsockopt(zmq.SNDHWM, 8)
        self._pub.bind(bind)
        self._boot_id = uuid.uuid4().hex
        self._seq = 0
        self._started_ns = time.monotonic_ns()

    def publish(self, hands: dict) -> None:
        packet = {
            "schema": FEEDBACK_SCHEMA_V3,
            "session_id": "",
            "agent_boot_id": self._boot_id,
            "feedback_seq": self._seq,
            "agent_monotonic_ns": time.monotonic_ns() - self._started_ns,
            "accepted_mode": "disarm",
            "last_mode_seq": -1,
            "lease_valid": False,
            "lease_remaining_ms": 0,
            "mode_reject_reason": "",
            "global_fault": "",
            "actuated_sides": ["left", "right"],
            "hands": hands,
        }
        payload = msgpack.packb(packet, use_bin_type=True)
        try:
            self._pub.send(payload, flags=zmq.NOBLOCK)
        except Exception:
            # Observability only; a transient PUB/HWM error must not kill reads.
            pass
        self._seq += 1

    def close(self) -> None:
        try:
            self._pub.close(linger=0)
        except BaseException:
            pass
        try:
            self._ctx.term()
        except BaseException:
            pass


def _hand_feedback(now_ns: int, state, *, valid: bool, fault: str) -> dict:
    positions = list(state.positions)
    # The deployed worker treats SDK positions as raw ints and normalizes with
    # raw_to_normalized; preserve that exact path.
    position_norm = list(raw_to_normalized(tuple(positions)))
    return {
        "state": "disarmed",
        "last_received_seq": -1,
        "last_applied_seq": -1,
        "last_applied_control_frame_index": -1,
        "received_agent_monotonic_ns": 0,
        "applied_agent_monotonic_ns": 0,
        "requested": [0.0] * len(CANONICAL_CHANNEL_ORDER),
        "applied": [0.0] * len(CANONICAL_CHANNEL_ORDER),
        "clipped_mask": [False] * len(CANONICAL_CHANNEL_ORDER),
        "position_raw": positions,
        "position_norm": position_norm,
        "speed_raw": list(state.speeds),
        "current_raw": list(state.currents),
        "motor_state": list(state.states),
        "measured_agent_monotonic_ns": now_ns,
        "valid": valid,
        "fault": fault,
        "reject_reason": "",
    }


async def _connect_hand(
    side: str,
    port: str,
    hand_serial: str,
    hardware_type: str,
    slave_id: int,
) -> Revo2Hand:
    hand = await Revo2Hand.connect(
        port=port,
        baudrate=460800,
        slave_id=slave_id,
        strict_hardware_type=True,
    )
    try:
        info = hand.info
        if info is None:
            info = await hand.device_info()
        # Fail closed on serial / hardware-type / handedness mismatch.
        verify_hand_device(
            side,
            device_info_snapshot(info),
            expected_serial=hand_serial,
            expected_hardware_type=hardware_type,
        )
        await hand.set_unit_mode_normalized()
    except BaseException:
        await hand.close()
        raise
    return hand


async def run(args: argparse.Namespace) -> int:
    publisher = FeedbackPublisher(args.bind)
    left: Optional[Revo2Hand] = None
    right: Optional[Revo2Hand] = None
    stop = asyncio.Event()

    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop.set)
        except NotImplementedError:
            pass

    try:
        left, right = await asyncio.gather(
            _connect_hand("left", args.left_port, args.left_hand_serial,
                          args.left_hand_hardware_type, args.left_slave_id),
            _connect_hand("right", args.right_port, args.right_hand_serial,
                          args.right_hand_hardware_type, args.right_slave_id),
        )
        interval = args.interval_ms / 1000.0
        while not stop.is_set():
            loop_start = loop.time()
            try:
                lstate, rstate = await asyncio.gather(
                    left.read_state(), right.read_state()
                )
                now_ns = time.monotonic_ns()
                publisher.publish({
                    "left": _hand_feedback(now_ns, lstate, valid=True, fault=""),
                    "right": _hand_feedback(now_ns, rstate, valid=True, fault=""),
                })
            except Exception as exc:
                # Report the fault as unavailable feedback, then keep the loop
                # bounded; a read fault must not silently fake a valid packet.
                now_ns = time.monotonic_ns()
                publisher.publish({
                    "left": _hand_feedback(
                        now_ns, _empty_state(), valid=False,
                        fault=f"{type(exc).__name__}: {exc}",
                    ),
                    "right": _hand_feedback(
                        now_ns, _empty_state(), valid=False,
                        fault=f"{type(exc).__name__}: {exc}",
                    ),
                })
            elapsed = loop.time() - loop_start
            if elapsed < interval:
                await asyncio.sleep(interval - elapsed)
        return 0
    finally:
        for hand in (left, right):
            if hand is not None:
                try:
                    await hand.close()
                except BaseException:
                    pass
        publisher.close()


def _empty_state():
    class _Empty:
        positions = [0] * len(CANONICAL_CHANNEL_ORDER)
        speeds = [0] * len(CANONICAL_CHANNEL_ORDER)
        currents = [0] * len(CANONICAL_CHANNEL_ORDER)
        states = [0] * len(CANONICAL_CHANNEL_ORDER)
    return _Empty()


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--left-port", "--left-tty", required=True)
    parser.add_argument("--right-port", "--right-tty", required=True)
    parser.add_argument("--left-hand-serial", required=True)
    parser.add_argument("--right-hand-serial", required=True)
    parser.add_argument("--left-hand-hardware-type", "--left-hardware-type",
                        default="Revo2Touch")
    parser.add_argument("--right-hand-hardware-type", "--right-hardware-type",
                        default="Revo2Touch")
    parser.add_argument("--left-slave-id", type=int, default=126)
    parser.add_argument("--right-slave-id", type=int, default=127)
    parser.add_argument("--bind", default=DEFAULT_BIND)
    parser.add_argument("--interval-ms", type=int, default=20)
    args = parser.parse_args(argv)
    return asyncio.run(run(args))


if __name__ == "__main__":
    raise SystemExit(main())
