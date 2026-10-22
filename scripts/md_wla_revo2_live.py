#!/usr/bin/env python3
"""Revo2 contract glue for the Thor live path: raw_state41 and revo2.command.v3.

Two differences from the BrainCo contract are handled here, and only here:

* Measured state. Both contracts read the same robot wires and use the same six
  SDK-normalized hand channels in the identical order, so the twelve measured
  hand values are the same numbers. BrainCo stages them in its own 43-slot
  layout; Revo2 consumes 41 slots. ``states_from_staged_layout`` converts the
  staging layout into the Revo2 layout and refuses anything else, instead of
  letting a BrainCo-shaped observation reach the Revo2 contract.
* Hand commands. The Revo2 hand agent accepts ``revo2.command.v3`` packets with
  a 200 ms lease, so the sender here owns the mode interlock (disarm/arm/enable/
  hold/stop), the monotonic sequence and the per-row targets. It never converts
  the model's normalized hand values: for this contract the model output is
  already the SDK target.

Nothing in this module opens a socket, reads a clock or starts a process until a
caller explicitly constructs and starts the sender with an explicit permission.
"""
from __future__ import annotations

from pathlib import Path
import sys
import time

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
from md_wla_plan_bridge import BridgeError, integer
from md_wla_live_control import session_identity
from md_wla_addresses import HAND_COMMAND_PORT, THOR_ADDRESS, WIRE_PORTS, endpoint, with_port

RAW_STATE41_WIDTH = 41
STAGED_STATE_WIDTH = 43
BODY_WIDTH = 29
HANDS_PER_SIDE = 6
# Staging slots written by the BrainCo assembly: body, gap, left, gap, right.
STAGED_HAND_SLICES = ((30, 36), (37, 43))
STAGED_GAP_SLOTS = (29, 36)

COMMAND_SCHEMA = 'revo2.command.v3'
COMMAND_LEASE_MS = 200
COMMAND_MODES = ('disarm', 'arm', 'enable', 'hold', 'stop')
# The agent holds these modes with a continuous lease: an expired command lease
# or an expired body-control lease latches it back to disarmed.
CONTINUOUS_MODES = ('arm', 'enable', 'hold')
HEARTBEAT_NS = 50_000_000
# How long an emitted plan row may still be used as an enable target.
# After that the sender holds the last published target instead of
# presenting a stale prediction as a fresh command.
ROW_TARGET_VALID_NS = 300_000_000
# Thor's own data-path address, exactly like the body token stream. The address is
# configuration (a wired link changes it); an explicit IPv4, never a name, stays
# the rule, and this sender may not take a port any other wire already owns.
COMMAND_ENDPOINT = with_port(THOR_ADDRESS, HAND_COMMAND_PORT)
RESERVED_PORTS = tuple(port for port in WIRE_PORTS if port != HAND_COMMAND_PORT)


def states_from_staged_layout(states):
    """Convert staged 43-slot rows into the Revo2 41-slot measured state.

    The caller must already have established that the hand values are the
    confirmed SDK-normalized identity (no calibrated joint conversion): this
    function only moves the identical twelve numbers and never rescales them.
    """
    value = np.asarray(states)
    if (value.ndim != 2 or value.shape[1] != STAGED_STATE_WIDTH
            or value.dtype != np.float32 or not np.isfinite(value).all()):
        raise BridgeError('staged live state must be finite float32 [N,43]')
    if np.any(value[:, list(STAGED_GAP_SLOTS)] != 0):
        raise BridgeError('staged live state has unexpected hand-block gap values')
    body = value[:, :BODY_WIDTH]
    left, right = (value[:, start:stop] for start, stop in STAGED_HAND_SLICES)
    result = np.ascontiguousarray(np.concatenate((body, left, right), axis=1), dtype=np.float32)
    if result.shape != (value.shape[0], RAW_STATE41_WIDTH):
        raise BridgeError('Revo2 measured state must have 41 columns')
    return result


def hand_targets(row, side):
    """Return the six normalized Revo2 targets of one plan row.

    ``left_radians``/``right_radians`` are historical field names: for this
    contract they already carry SDK-normalized ``[0, 1]`` hand values, which are
    the command targets without any conversion.
    """
    values = np.asarray(row[f'{side}_radians'], dtype=np.float64)
    if values.shape != (HANDS_PER_SIDE,) or not np.isfinite(values).all():
        raise BridgeError(side + ' hand row must contain six finite normalized values')
    if np.any(values < 0.0) or np.any(values > 1.0):
        raise BridgeError(side + ' hand row must stay inside the normalized SDK range')
    return [float(v) for v in values]


def command_packet(mode, *, session_id, controller_id, seq, control_frame_index,
                   sender_monotonic_ns, targets=None):
    """Build one exact ``revo2.command.v3`` envelope; never invents a target.

    Modes other than ``enable`` must not carry a motor target, so their hands are
    present but explicitly invalid, matching the receiver's own mode packet.
    """
    session_identity(session_id)
    if not isinstance(controller_id, str) or not controller_id:
        raise BridgeError('hand controller_id must be an explicit nonempty string')
    if mode not in COMMAND_MODES:
        raise BridgeError('hand command mode must be one of ' + ', '.join(COMMAND_MODES))
    for name, value in (('seq', seq), ('control_frame_index', control_frame_index),
                        ('sender_monotonic_ns', sender_monotonic_ns)):
        integer(value, name)
    if mode == 'enable':
        if not isinstance(targets, dict) or set(targets) != {'left', 'right'}:
            raise BridgeError('enable requires one target per hand')
        hands = {side: {'target': list(targets[side]), 'valid': True,
                        'source_frame_index': control_frame_index} for side in ('left', 'right')}
    else:
        if targets is not None:
            # A target passed for a non-enable mode must never be published under
            # a valid flag or silently dropped.
            raise BridgeError(mode + ' must not carry a hand target')
        hands = {side: {'target': [0.0] * HANDS_PER_SIDE, 'valid': False,
                        'source_frame_index': control_frame_index} for side in ('left', 'right')}
    return {'schema': COMMAND_SCHEMA, 'session_id': session_id, 'controller_id': controller_id,
            'seq': seq, 'control_frame_index': control_frame_index,
            'sender_monotonic_ns': sender_monotonic_ns, 'lease_ms': COMMAND_LEASE_MS,
            'source': 'policy', 'mode': mode, 'actuated_sides': ['left', 'right'],
            'hands': hands}


def validate_with_pinned_contract(packet):
    """Evaluate the packet with the deployed agent's own contract module.

    The robot re-validates independently; this only proves the sender and the
    receiver agree on the wire form before a packet is published to hardware.
    """
    from revo2_control.sonic_contract import validate_command

    checked = validate_command(packet)
    if checked.schema != COMMAND_SCHEMA:
        raise BridgeError('pinned contract accepted an unexpected hand command schema')
    return checked


class Revo2HandCommandSender:
    """Explicit-owner publisher of Revo2 hand commands.

    One sender owns one pinned session, one command sequence and one explicit
    bind. It starts silent: nothing is published until the operator requests a
    mode. arm/enable/hold keep publishing on a bounded heartbeat so the 200 ms
    receiver lease never expires; losing the sender therefore latches the agent
    back to disarmed instead of leaving a stale target in force.
    """
    def __init__(self, endpoint_value=COMMAND_ENDPOINT, *, controller_id, session_id,
                 permit_actuation=False, zmq_module=None, validator=validate_with_pinned_contract,
                 permit_measured_hold=False):
        if permit_actuation is not True:
            raise BridgeError('hand command publishing requires --permit-hand-actuation')
        try:
            host, port = endpoint(endpoint_value, 'hand command bind')
        except ValueError as error:
            raise BridgeError(str(error)) from error
        if port in RESERVED_PORTS:
            raise BridgeError('hand command bind conflicts with a pinned sensor/model port')
        session_identity(session_id)
        if not isinstance(controller_id, str) or not controller_id:
            raise BridgeError('hand controller_id must be an explicit nonempty string')
        if zmq_module is None:
            import zmq as zmq_module
        self.zmq = zmq_module
        self.endpoint, self.controller_id, self.session_id = with_port(host, port), controller_id, session_id
        self.validate = validator
        self.msgpack = None
        self.context = self.socket = None
        self.closed = False
        self.mode = None
        self.seq = 0
        self.frame = 0
        self.last_send_ns = -1
        self.last_row = None
        self.sent_packets = 0
        self.sent_by_mode = {}
        self.dropped_packets = 0
        self.last_send_error = None
        # An enable normally follows a current plan row. On this deployment the
        # operator may also test the hands while the body simply stands, so an
        # explicit opt-in allows the measured hand positions to be the target.
        self.permit_measured_hold = permit_measured_hold is True
        self.measured_hold = None
        self.held_targets = None
        self.target_source = None
        self.row_deadline_ns = None

    def start(self):
        import msgpack

        try:
            self.context = self.zmq.Context()
            self.socket = self.context.socket(self.zmq.XPUB)
            self.socket.setsockopt(self.zmq.LINGER, 0)
            self.socket.setsockopt(self.zmq.SNDHWM, 2)
            self.socket.setsockopt(self.zmq.RCVHWM, 2)
            self.socket.setsockopt(self.zmq.SNDTIMEO, 0)
            self.socket.setsockopt(self.zmq.XPUB_NODROP, 1)
            self.socket.bind(self.endpoint)  # a duplicate owner fails; never steal it
        except BaseException:
            self.close()
            raise
        self.msgpack = msgpack
        return self

    def _publish(self, mode, *, targets, now_ns):
        packet = command_packet(mode, session_id=self.session_id, controller_id=self.controller_id,
                                seq=self.seq, control_frame_index=self.frame,
                                sender_monotonic_ns=now_ns, targets=targets)
        self.validate(packet)
        # Drain bounded subscription events; never block or authorize on them.
        for _ in range(8):
            try:
                self.socket.recv(flags=self.zmq.DONTWAIT)
            except self.zmq.Again:
                break
        try:
            self.socket.send(self.msgpack.packb(packet, use_bin_type=True), flags=self.zmq.DONTWAIT)
        except self.zmq.Again:
            # A saturated queue drops this packet instead of delaying a newer
            # target: the receiver's lease is the safety net, never a Python retry.
            # The attempt still paces the next heartbeat, so a stalled subscriber
            # cannot turn the sender into a busy retry loop.
            self.dropped_packets += 1
            self.last_send_error = 'publish queue saturated'
            self.last_send_ns = now_ns
            return False
        self.sent_packets += 1
        self.sent_by_mode[mode] = self.sent_by_mode.get(mode, 0) + 1
        self.last_send_ns = now_ns
        self.seq += 1
        return True

    def request_mode(self, mode, *, now_ns=time.monotonic_ns):
        if self.closed or self.socket is None:
            raise BridgeError('hand command sender is not open')
        if mode not in COMMAND_MODES:
            raise BridgeError('hand command mode must be one of ' + ', '.join(COMMAND_MODES))
        now = integer(now_ns(), 'now_ns')
        targets = None
        if mode == 'enable':
            targets, self.target_source = self._enable_targets(now)
            if targets is None:
                raise BridgeError(
                    'enable requires a current plan row with hand targets, or '
                    '--enable-at-measured-hold plus a measured hand sample')
            self.held_targets = {side: list(values) for side, values in targets.items()}
        self.mode = mode
        return self._publish(mode, targets=targets, now_ns=now)

    def can_enable(self, now_ns):
        """True when an enable would have a legitimate target right now.

        Auto-start calls this before request_mode('enable') because that call
        raises when no target is available. Without the pre-check a token gap
        would abort the whole transmitter instead of simply retrying later.
        """
        targets, _source = self._enable_targets(now_ns)
        return targets is not None

    def _row_current(self, now_ns):
        return (self.last_row is not None and self.row_deadline_ns is not None
                and now_ns < self.row_deadline_ns)

    def _enable_targets(self, now_ns):
        """Targets for an enable, and where they came from.

        A current plan row is the normal source. When the body is standing with
        no Thor action, the measured hand positions may be used instead, but
        only under the explicit opt-in: that path publishes no model intent.
        """
        if self._row_current(now_ns):
            return self._targets(), 'plan_row'
        if self.permit_measured_hold and self.measured_hold is not None:
            return {side: list(values) for side, values in self.measured_hold.items()}, 'measured_hold'
        return None, None

    def set_measured_hold_target(self, targets, *, now_ns=time.monotonic_ns):
        """Record the measured SDK-normalized hand positions for an in-place enable.

        Fails closed: without the explicit opt-in, or with values outside the
        normalized range, nothing is stored and the caller must supply a plan row.
        """
        if not self.permit_measured_hold:
            raise BridgeError('measured-hold enable requires --enable-at-measured-hold')
        if not isinstance(targets, dict) or set(targets) != {'left', 'right'}:
            raise BridgeError('measured hold requires one target per hand')
        checked = {}
        for side in ('left', 'right'):
            values = np.asarray(targets[side], dtype=np.float64)
            if values.shape != (HANDS_PER_SIDE,) or not np.isfinite(values).all():
                raise BridgeError('measured ' + side + ' hand target must be six finite values')
            if np.any(values < 0.0) or np.any(values > 1.0):
                raise BridgeError('measured ' + side + ' hand target must stay in [0, 1]')
            checked[side] = [float(v) for v in values]
        integer(now_ns(), 'now_ns')
        self.measured_hold = checked
        return checked

    def _targets(self):
        if self.last_row is None:
            return None
        return {side: hand_targets(self.last_row, side) for side in ('left', 'right')}

    def offer_row(self, row, *, now_ns=None, valid_for_ns=None):
        """Take the newest emitted plan row; only enable mode publishes it.

        In arm/hold the row is retained for a later enable and is never sent, so
        a hand target cannot reach the hardware before the operator enables.
        ``valid_for_ns`` bounds how long that retained row may still be used: an
        expired row is never republished as a fresh command.
        """
        if self.closed or self.socket is None:
            raise BridgeError('hand command sender is closed; start a new run to re-arm')
        if not isinstance(row, dict) or 'index' not in row or 'frame_index' not in row:
            raise BridgeError('a hand command row must be one emitted plan tick')
        integer(row['index'], 'plan row index')
        integer(row['frame_index'], 'plan row frame_index')
        self.last_row, self.frame = row, row['index']
        # The emitter stamps its own tick with now_ns. A caller that supplies a
        # clock explicitly is believed over the row, and a bare row without a
        # stamp starts its validity now instead of being treated as timeless.
        emitted = row.get('now_ns')
        if now_ns is not None:
            emitted = now_ns()
        if emitted is None:
            emitted = time.monotonic_ns()
        valid_for = ROW_TARGET_VALID_NS if valid_for_ns is None else valid_for_ns
        integer(valid_for, 'row target validity')
        if valid_for <= 0:
            raise BridgeError('row target validity must be positive')
        self.row_deadline_ns = integer(emitted, 'row emitted time') + valid_for
        if self.mode == 'enable':
            if not self._row_current(time.monotonic_ns()):
                return None  # never publish an already-expired row
            self.held_targets = {side: list(values) for side, values in self._targets().items()}
            self.target_source = 'plan_row'
            return self._publish('enable', targets=self.held_targets, now_ns=time.monotonic_ns())
        return None

    def tick(self, *, now_ns=time.monotonic_ns):
        """Renew the current mode lease without inventing a new target.

        While the plan row is current, its targets are renewed. After it expires
        the last published target is held instead, so a missing Thor action stops
        the hands where they were rather than letting a stale prediction keep
        running. Nothing is renewed when no hold target exists.
        """
        if self.closed or self.socket is None or self.mode not in CONTINUOUS_MODES:
            return None
        now = integer(now_ns(), 'now_ns')
        if self.last_send_ns >= 0 and now - self.last_send_ns < HEARTBEAT_NS:
            return None
        targets = None
        if self.mode == 'enable':
            if self._row_current(now):
                targets = self._targets()
                self.held_targets = {side: list(values) for side, values in targets.items()}
                self.target_source = 'plan_row'
            elif self.held_targets is not None:
                targets = {side: list(values) for side, values in self.held_targets.items()}
                self.target_source = 'hold_last_target'
            elif self.permit_measured_hold and self.measured_hold is not None:
                targets = {side: list(values) for side, values in self.measured_hold.items()}
                self.target_source = 'measured_hold'
            else:
                return None
            if targets is None:
                return None
        self._publish(self.mode, targets=targets, now_ns=now)
        return now

    def is_alive(self):
        return self.socket is not None and not self.closed

    def close(self, *, now_ns=time.monotonic_ns):
        if self.closed:
            return
        if self.socket is not None and self.mode is not None:
            try:
                # Best effort only: the receiver's own lease is the stop of record.
                self._publish('disarm', targets=None, now_ns=integer(now_ns(), 'now_ns'))
            except BaseException:
                pass
        self.closed = True
        try:
            if self.socket is not None:
                self.socket.close(linger=0)
        finally:
            self.socket = None
            if self.context is not None:
                self.context.term()
                self.context = None
