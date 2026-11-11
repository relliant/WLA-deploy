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
from md_wla_thor.md_wla_plan_bridge import BridgeError, integer
from md_wla_thor.md_wla_live_control import session_identity
from md_wla_common.md_wla_addresses import HAND_COMMAND_PORT, THOR_ADDRESS, WIRE_PORTS, endpoint, with_port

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
# Rows are commands, not leases manufactured by this sender.  A new row is sent
# once; when its freshness bound expires tick() emits one explicit stop.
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
    SDK-normalized identity contract (no calibrated joint conversion): this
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


def normalized_target(values, label):
    """Validate one exact six-channel normalized hand target."""
    if not isinstance(values, (list, tuple, np.ndarray)) or len(values) != HANDS_PER_SIDE:
        raise BridgeError(label + ' must contain exactly six normalized values')
    if any(isinstance(value, (bool, np.bool_)) for value in values):
        raise BridgeError(label + ' must contain numbers, not booleans')
    try:
        checked = np.asarray(values, dtype=np.float64)
    except (TypeError, ValueError) as error:
        raise BridgeError(label + ' must contain six finite normalized values') from error
    if checked.shape != (HANDS_PER_SIDE,) or not np.isfinite(checked).all():
        raise BridgeError(label + ' must contain six finite normalized values')
    if np.any(checked < 0.0) or np.any(checked > 1.0):
        raise BridgeError(label + ' must stay inside [0, 1]')
    return [float(value) for value in checked]


NATIVE_OBSERVATION_SCHEMA = 'md_wla.revo2.native_observation.v1'


def native_observation_contract():
    """Describe native coordinates, not a physical calibration or approval."""
    return dict(schema=NATIVE_OBSERVATION_SCHEMA, contract='revo2',
                sides=['left', 'right'],
                channels=['thumb_flex', 'thumb_opposition', 'index', 'middle', 'ring', 'pinky'],
                units='normalized_0_1', state_field='raw_state41')


class NativeRevo2IdentityMapping:
    observation_ready = True
    hand_commands_supported = False
    status = 'sdk_normalized_identity'

    def __init__(self, document):
        if document != native_observation_contract():
            raise BridgeError('native Revo2 observation contract mismatch')

    def map_feedback(self, side, position_norm):
        if side not in ('left', 'right'):
            raise BridgeError('invalid hand side')
        values = normalized_target(position_norm, side + ' measured hand')
        result = np.asarray(values, dtype=np.float32)
        result.flags.writeable = False
        return result

    def map_action(self, *_):
        raise BridgeError('native observation mapping does not own hand commands')


def hand_targets(row, side):
    """Return the six normalized Revo2 targets of one plan row."""
    try:
        values = row[f'{side}_radians']
    except (KeyError, TypeError) as error:
        raise BridgeError(side + ' hand row is missing') from error
    return normalized_target(values, side + ' hand row')


def command_packet(mode, *, session_id, seq, control_frame_index,
                   sender_monotonic_ns, targets=None):
    """Build one exact ``revo2.command.v3`` envelope; never invents a target.

    Modes other than ``enable`` must not carry a motor target, so their hands are
    present but explicitly invalid, matching the receiver's own mode packet.
    """
    session_identity(session_id)
    if mode not in COMMAND_MODES:
        raise BridgeError('hand command mode must be one of ' + ', '.join(COMMAND_MODES))
    for name, value in (('seq', seq), ('control_frame_index', control_frame_index),
                        ('sender_monotonic_ns', sender_monotonic_ns)):
        integer(value, name)
    if mode == 'enable':
        if not isinstance(targets, dict) or set(targets) != {'left', 'right'}:
            raise BridgeError('enable requires one target per hand')
        checked = {side: normalized_target(targets[side], side + ' hand target')
                   for side in ('left', 'right')}
        hands = {side: {'target': checked[side], 'valid': True,
                        'source_frame_index': control_frame_index} for side in ('left', 'right')}
    else:
        if targets is not None:
            # A target passed for a non-enable mode must never be published under
            # a valid flag or silently dropped.
            raise BridgeError(mode + ' must not carry a hand target')
        hands = {side: {'target': [0.0] * HANDS_PER_SIDE, 'valid': False,
                        'source_frame_index': control_frame_index} for side in ('left', 'right')}
    return {'schema': COMMAND_SCHEMA, 'session_id': session_id,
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
    def __init__(self, endpoint_value=COMMAND_ENDPOINT, *, session_id,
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
        if zmq_module is None:
            import zmq as zmq_module
        self.zmq = zmq_module
        self.endpoint, self.session_id = with_port(host, port), session_id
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
        self.row_expiry_stopped = False
        self.last_row_identity = None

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
        packet = command_packet(mode, session_id=self.session_id,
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

    def _clear_targets(self):
        self.last_row = None
        self.row_deadline_ns = None
        self.held_targets = None
        self.measured_hold = None
        self.target_source = None
        self.row_expiry_stopped = False

    def request_mode(self, mode, *, now_ns=time.monotonic_ns):
        """Publish a compatibility mode; modes never authorize model targets."""
        if self.closed or self.socket is None:
            raise BridgeError('hand command sender is not open')
        if mode not in COMMAND_MODES:
            raise BridgeError('hand command mode must be one of ' + ', '.join(COMMAND_MODES))
        now = integer(now_ns(), 'now_ns')
        targets = None
        if mode == 'enable':
            targets, self.target_source = self._enable_targets(now)
            if targets is None:
                raise BridgeError('enable requires an explicit measured-hold target')
            self.held_targets = {side: list(values) for side, values in targets.items()}
        elif mode in ('hold', 'stop', 'disarm'):
            self._clear_targets()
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
        """Return only an explicitly opted-in manual measured-hold target."""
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
        checked = {side: normalized_target(targets[side], 'measured ' + side + ' hand target')
                   for side in ('left', 'right')}
        integer(now_ns(), 'now_ns')
        self.measured_hold = checked
        return checked

    def _targets(self):
        if self.last_row is None:
            return None
        return {side: hand_targets(self.last_row, side) for side in ('left', 'right')}

    def offer_row(self, row, *, now_ns=time.monotonic_ns, valid_for_ns=None):
        """Validate and publish one fresh model row exactly once."""
        if self.closed or self.socket is None:
            raise BridgeError('hand command sender is closed; start a new run')
        if not isinstance(row, dict) or 'index' not in row or 'frame_index' not in row:
            raise BridgeError('a hand command row must be one emitted plan tick')
        integer(row['index'], 'plan row index')
        integer(row['frame_index'], 'plan row frame_index')
        targets = {side: hand_targets(row, side) for side in ('left', 'right')}
        identity = (row.get('plan_id'), row['index'], row['frame_index'], row.get('now_ns'))
        if identity == self.last_row_identity:
            return None
        now = integer(now_ns(), 'now_ns')
        emitted = integer(row.get('now_ns', now), 'row emitted time')
        valid_for = ROW_TARGET_VALID_NS if valid_for_ns is None else valid_for_ns
        integer(valid_for, 'row target validity')
        if valid_for <= 0:
            raise BridgeError('row target validity must be positive')
        deadline = emitted + valid_for
        if now >= deadline:
            return None
        self.last_row, self.frame = row, row['index']
        self.last_row_identity = identity
        self.row_deadline_ns = deadline
        self.held_targets = {side: list(values) for side, values in targets.items()}
        self.target_source = 'plan_row'
        self.row_expiry_stopped = False
        self.mode = 'enable'
        return self._publish('enable', targets=targets, now_ns=now)

    def tick(self, *, now_ns=time.monotonic_ns):
        """Stop one expired model row; never renew a target as fresh intent."""
        if self.closed or self.socket is None:
            return None
        now = integer(now_ns(), 'now_ns')
        if (self.target_source == 'plan_row' and self.row_deadline_ns is not None
                and now >= self.row_deadline_ns and not self.row_expiry_stopped):
            self.row_expiry_stopped = True
            self._publish('stop', targets=None, now_ns=now)
            self.mode = 'stop'
            self._clear_targets()
            return now
        if self.mode == 'hold' and self.last_send_ns >= 0 and now - self.last_send_ns >= HEARTBEAT_NS:
            self._publish('hold', targets=None, now_ns=now)
            return now
        return None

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
