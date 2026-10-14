#!/usr/bin/env python3
"""Thor r4 fixed-endpoint entry; SHADOW by default, body publishing by opt-in.

Requires an operator-supplied instruction verbatim and explicit acknowledgement
of host-observed diagnostic timestamps and a CONDITIONAL 100 ppm drift bound.
Uses an explicitly selected compatible BrainCo model; never starts a model/controller,
changes services, opens serial devices, sends hand commands or automatically arms.
The robot controller must already advertise action_session_matching=false.
Deploy md_wla_brainco_hand_mapping.json beside this script, retaining its user confirmation.
All inputs, clock evidence and reports are new files below experiments.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import time
import uuid
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import md_wla_body_control as body
import md_wla_clock_probe as probe
import md_wla_stream_runtime as runtime
from md_wla_brainco_confirmed_mapping import ConfirmedIdentityMapping
from md_wla_live_control import load_clock
from md_wla_observations import (
    FIXED_BINDING_SCHEMA, MAX_AGE_NS, body_snapshot, camera_snapshot, validate_binding,
)
from brainco_model_selection import ModelSelection, load_selection
from md_wla_plan_bridge import MODEL_URL, BridgeError, http_call, read_json, save_json, validate_receipt

ROOT = Path('/home/nvidia/lsy/md_wla_depoly/g1_brainco')
HAND_MAPPING = Path(__file__).with_name('md_wla_brainco_hand_mapping.json')
SOURCES = {'camera': ('tcp://192.168.103.74:5555', b''),
           'body': ('tcp://192.168.103.74:5557', b'g1_debug'),
           'hands': ('tcp://192.168.103.74:5561', b'')}
DIAGNOSTIC_BASIS = '''Operator explicitly accepted host_observed_diagnostic timing.
Camera time is robot frame retrieval; body time is robot DDS receipt; hand time
is the existing robot hand process's measured monotonic timestamp. These are not
independently verified sensor acquisition timestamps.
This bounded diagnostic assumes absolute relative CLOCK_MONOTONIC drift <=
100000 ppb (100 ppm), with no suspend, reboot, discontinuity or unbounded slew.
The envelope is an acknowledged engineering assumption, NOT independent
oscillator proof, NOT established by the finite probe or an empirical slope.
The causal probe must still establish a current-boot map with <=15 ms uncertainty,
including all drift allowance over the full 120-second validity. Expiry, changed
source identities, invalid measurements or unavailable feedback fail closed.
No physical-control, safe-stop, numerical-parity or task-success claim follows.
'''


def checked_hands(raw):
    from revo2_control.sonic_contract import validate_feedback, TopologyFeedbackPacket, feedback_hand
    from md_wla.deploy.brainco.hand_mapping import feedback_measurements_ready
    packet = validate_feedback(raw)
    if not isinstance(packet, TopologyFeedbackPacket) or not feedback_measurements_ready(packet):
        raise BridgeError('native v3 readiness requires both real measured hands without faults')
    for side in ('left', 'right'):
        stamp = feedback_hand(packet, side).measured_agent_monotonic_ns
        if not 0 <= packet.agent_monotonic_ns-stamp < MAX_AGE_NS:
            raise BridgeError('hand measurement is stale at its source')
    return dict(hand_session_id=packet.session_id, hand_agent_boot_id=packet.agent_boot_id)


def discover_sources():
    """Read-only bounded SUB discovery; pin source instances, never model sessions."""
    from md_wla.deploy.brainco.clients import Subscriber
    subscribers, found, received = {}, {}, {}
    deadline = time.monotonic_ns()+8_000_000_000
    try:
        for name, (endpoint, topic) in SOURCES.items():
            subscribers[name] = Subscriber(endpoint, topic=topic)
        while time.monotonic_ns() < deadline:
            for name, sub in subscribers.items():
                raw = sub.poll()
                if raw is None:
                    continue
                if name == 'camera':
                    metadata = raw.get('frame_metadata', {}).get('ego_view', {})
                    identity = dict(robot_boot_id=probe.boot_id(metadata.get('host_boot_id')),
                                    camera_stream_id=metadata.get('stream_id'))
                    if not isinstance(identity['camera_stream_id'], str) or not identity['camera_stream_id']:
                        raise BridgeError('camera stream identity is unavailable')
                    camera_snapshot(raw, identity, 'ego_view')
                elif name == 'body':
                    identity = dict(controller_boot_id=raw.get('controller_boot_id'),
                                    body_joint_names=raw.get('body_joint_names'))
                    if not isinstance(identity['controller_boot_id'], str) or not identity['controller_boot_id']:
                        raise BridgeError('body controller instance is unavailable')
                    body_snapshot(raw, dict(schema=FIXED_BINDING_SCHEMA, body_transport_mode='fixed_endpoint',
                                            controller_boot_id=identity['controller_boot_id']),
                                  identity['body_joint_names'])
                    names = identity['body_joint_names']
                    if not isinstance(names, list) or len(names) != 29 or any(not isinstance(n, str) for n in names) or len(set(names)) != 29:
                        raise BridgeError('body must identify all 29 measured joints')
                else:
                    identity = checked_hands(raw)
                if name in found and found[name] != identity:
                    raise BridgeError(name+' source restarted during discovery')
                found[name], received[name] = identity, sub.last_received_ns
            now = time.monotonic_ns()
            if len(found) == len(SOURCES) and all(0 <= now-stamp < MAX_AGE_NS for stamp in received.values()):
                return dict(**found['camera'], **found['body'], **found['hands'])
            time.sleep(0.002)
        raise BridgeError('current camera/body/dual-hand observations unavailable within discovery deadline')
    finally:
        for sub in subscribers.values():
            sub.close()


def site_profile(instruction, mapping_path, identities, clock, evidence_sha256, *, selection: ModelSelection):
    return dict(schema='brainco.g1.site.v1', mode='live_shadow', bundle=str(selection.bundle_path),
                description=instruction, calibration=str(mapping_path),
                policy=dict(url=MODEL_URL, timeout_s=5.0, argv=None, startup_timeout_s=5.0),
                observations=dict(camera_endpoint=SOURCES['camera'][0], camera_key='ego_view',
                    body_endpoint=SOURCES['body'][0], body_joint_names=identities['body_joint_names'],
                    feedback_endpoint=SOURCES['hands'][0], body_status_endpoint=None,
                    body_status_topic='sonic_body_control', clock=dict(mode='mapped_source',
                        evidence_sha256=evidence_sha256, **{key: -clock.offset_ns-clock.uncertainty_ns
                        for key in ('camera_offset_ns', 'body_offset_ns', 'hand_offset_ns')})),
                commands=dict(body_bind=None, hand_bind=None),
                roles=dict(body_argv=None, hand_argv=None), agent={})


def check_options(args):
    if not args.accept_host_observed_diagnostic:
        raise BridgeError('--accept-host-observed-diagnostic is required for timestamps and conditional 100 ppm drift')
    if not isinstance(args.instruction, str) or not args.instruction.strip() or '\0' in args.instruction:
        raise BridgeError('--instruction must be explicit, nonempty text; it is passed verbatim')
    if not 2 <= args.duration_s <= 115:
        raise BridgeError('duration must be finite and between 2 and 115 seconds')


def run(args, *, selection: ModelSelection | None = None):
    check_options(args)  # even direct Namespace callers must acknowledge before any connection
    selection = selection if selection is not None else load_selection(args.bundle)
    run_id = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S.%fZ')+'-'+uuid.uuid4().hex[:8]
    output = ROOT/'experiments'/('md_wla-thor-fixed-'+run_id)
    output.mkdir(parents=True, exist_ok=False)
    report = dict(schema='md_wla.thor_start.v1', completed=False,
                  mode='body_only' if args.permit_body_actuation else 'SHADOW',
                  model_selection=selection.as_record(), bundle_id=selection.bundle_id,
                  instruction=args.instruction, duration_s=args.duration_s,
                  body_transport_mode='fixed_endpoint', action_session_matching=False,
                  hand_commands_sent=0, controllers_started=0, model_workers_started=0,
                  services_changed=False, serial_ports_opened=False,
                  physical_control_ready=False, physical_stop_verified=False,
                  strict_numerical_parity_passed=False, sensor_capture_time_verified=False,
                  drift_bound_is_conditional=True, independent_oscillator_proof=False)
    code = 1
    try:
        calibration_bytes = HAND_MAPPING.read_bytes()
        mapping = ConfirmedIdentityMapping(json.loads(calibration_bytes))
        mapping_path = output/'md_wla_brainco_hand_mapping.json'
        with mapping_path.open('xb') as stream:
            stream.write(calibration_bytes)  # preserve original confirmation bytes
        report['hand_mapping_status'] = mapping.status
        validate_receipt(http_call('/receipt'), selection)
        identities = discover_sources()
        save_json(output/'source_identities.json', identities)
        thor_boot = probe.boot_id(probe.BOOT_PATH.read_text().strip())
        basis = output/'diagnostic-drift-basis.txt'
        with basis.open('x') as stream:
            stream.write(DIAGNOSTIC_BASIS)
        clock_output = output/'clock'
        probe_args = argparse.Namespace(output=clock_output, expected_thor_boot_id=thor_boot,
            samples=32, interval_s=0.1, probe_timeout_s=2.0, total_timeout_s=45.0,
            max_rtt_ms=100.0, validity_s=120.0, timestamp_error_ns=1000,
            drift_bound_ppb=100000, drift_bound_basis=basis)
        if probe.run(probe_args) != 0:
            raise BridgeError('fresh measured clock probe failed; no capture or publishing started')
        clock_path, evidence_path = clock_output/'clock_mapping.json', clock_output/'evidence.json'
        clock = load_clock(clock_path, evidence_path, robot_boot_id=identities['robot_boot_id'],
                           thor_boot_id=thor_boot, now_ns=time.monotonic_ns())
        evidence_sha256 = read_json(clock_path)['evidence_sha256']
        profile = site_profile(args.instruction, mapping_path, identities, clock, evidence_sha256,
                               selection=selection)
        from md_wla.deploy.brainco.site import validate_site_profile
        validate_site_profile(profile, permit_actuation=False)
        binding = dict(schema=FIXED_BINDING_SCHEMA, body_transport_mode='fixed_endpoint',
                       **{k: v for k, v in identities.items() if k != 'body_joint_names'},
                       thor_boot_id=thor_boot, hand_clock_host='robot',
                       calibration_sha256=hashlib.sha256(calibration_bytes).hexdigest(),
                       clock_evidence_sha256=evidence_sha256, timestamp_policy='host_observed_diagnostic')
        validate_binding(binding, profile, clock, thor_boot_id=thor_boot, calibration_bytes=calibration_bytes)
        site_path, binding_path = output/'site.json', output/'observation_binding.json'
        save_json(site_path, profile)
        save_json(binding_path, binding)
        now = time.monotonic_ns()
        clock.require(now, identities['robot_boot_id'])
        if now+int(args.duration_s*1_000_000_000) >= clock.local_end_ns-clock.uncertainty_ns:
            raise BridgeError('fresh clock evidence no longer covers the bounded run; never extend or reuse it')
        entry_args = argparse.Namespace(bundle=selection.bundle_path, site=site_path, observation_binding=binding_path,
            clock_map=clock_path, clock_evidence=evidence_path, duration_s=args.duration_s,
            output=output/'capture', mode='live-shadow')
        if args.permit_body_actuation:
            entry_args.__dict__.update(permit_body_actuation=True, fixed_endpoint=True, session=None,
                body_bind=body.FIXED_BODY_BIND, robot_boot_id=identities['robot_boot_id'],
                site_sha256=hashlib.sha256(site_path.read_bytes()).hexdigest(),
                observation_binding_sha256=hashlib.sha256(binding_path.read_bytes()).hexdigest())
            code = body.run(entry_args, selection=selection)
        else:
            code = runtime.run_capture(entry_args, selection=selection)
        report.update(completed=code == 0, entry_exit_code=code, capture_output=str(entry_args.output))
    except (Exception, KeyboardInterrupt) as error:
        report['error'] = f'{type(error).__name__}: {error}'
    finally:
        save_json(output/'launcher_report.json', report)
    print(json.dumps(dict(output=str(output), **report), indent=2))
    return code


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--bundle', type=Path, required=True)
    parser.add_argument('--instruction', required=True)
    parser.add_argument('--duration-s', type=float, default=8.0)
    parser.add_argument('--accept-host-observed-diagnostic', action='store_true')
    parser.add_argument('--permit-body-actuation', action='store_true')
    args = parser.parse_args(argv)
    try:
        check_options(args)
    except BridgeError as error:
        parser.error(str(error))
    return run(args)


if __name__ == '__main__':
    raise SystemExit(main())
