#!/usr/bin/env python3
"""Thor r4 fixed-endpoint entry; SHADOW by default, body publishing by opt-in.

Requires an operator-supplied instruction verbatim and explicit acknowledgement
of host-observed diagnostic timestamps and a CONDITIONAL 100 ppm drift bound.
Uses the explicitly selected compatible model and dispatches by its contract; never
starts a model/controller, changes services, opens serial devices or automatically arms.
Without an explicit permission this entry only observes and infers. Both contracts
accept only the user-confirmed identity hand mapping deployed as
md_wla_brainco_hand_mapping.json beside this script; the Revo2 contract additionally
publishes revo2.command.v3 hand targets, and only under --permit-hand-actuation after
the operator types arm and then enable (see docs/md_wla_revo2_hand_control.md).
The robot controller must already advertise action_session_matching=false.
All inputs, clock evidence and reports are new files below experiments.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sys
import time
from urllib.parse import urlsplit
import uuid


sys.path.insert(0, str(Path(__file__).resolve().parent))
from md_wla_addresses import (
    BODY_OBSERVATION_PORT,
    BODY_TOKEN_PORT,
    CAMERA_PORT,
    HAND_COMMAND_PORT,
    HAND_FEEDBACK_PORT,
    ROBOT_ADDRESS,
    THOR_ADDRESS,
    ipv4,
    parse_ipv4,
    with_port,
)
from md_wla_brainco_confirmed_mapping import ConfirmedIdentityMapping
import md_wla_clock_probe as probe
from md_wla_live_control import load_clock
from md_wla_observations import (
    DEFAULT_HAND_STATE_HOLD_MS,
    DEFAULT_OBSERVATION_LEASE_MS,
    FIXED_BINDING_SCHEMA,
    MAX_AGE_NS,
    MAX_HAND_STATE_HOLD_MS,
    MAX_OBSERVATION_LEASE_MS,
    body_snapshot,
    camera_snapshot,
    validate_binding,
)
from md_wla_plan_bridge import (
    MODEL_URL,
    BridgeError,
    http_call,
    read_json,
    save_json,
    validate_receipt,
)
from md_wla_site import settings
import md_wla_stream_runtime as runtime
from wla_model_selection import ModelSelection, load_selection


ROOT = Path('/home/nvidia/lsy/md_wla_depoly/g1_brainco')
GR00T_OBSERVATION_SCHEMA = 'gr00t.g1.observations.v1'
HAND_MAPPING = Path(__file__).with_name('md_wla_brainco_hand_mapping.json')
def sources(robot_address=ROBOT_ADDRESS):
    """The three robot wires this host reads, at the operator's address.

    The addresses used to be constants tied to one WiFi link; a wired data path
    keeps every port and changes only the address, which is now configuration.
    """
    return {'camera': (with_port(robot_address, CAMERA_PORT), b''),
            'body': (with_port(robot_address, BODY_OBSERVATION_PORT), b'g1_debug'),
            'hands': (with_port(robot_address, HAND_FEEDBACK_PORT), b'')}


SOURCES = sources()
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
    from revo2_control.sonic_contract import (
        TopologyFeedbackPacket,
        feedback_hand,
        validate_feedback,
    )
    packet = validate_feedback(raw)
    if not isinstance(packet, TopologyFeedbackPacket):
        raise BridgeError('hand feedback must be a topology packet')
    for side in ('left', 'right'):
        stamp = feedback_hand(packet, side).measured_agent_monotonic_ns
        if not 0 <= packet.agent_monotonic_ns-stamp < MAX_AGE_NS:
            raise BridgeError('hand measurement is stale at its source')
    return dict(hand_session_id=packet.session_id, hand_agent_boot_id=packet.agent_boot_id)


def camera_identity(raw, endpoint, camera_key='ego_view'):
    """Name the configured camera wire when its identity is missing, before clock probing."""
    frames = raw.get('frame_metadata')
    metadata = frames.get(camera_key) if isinstance(frames, dict) else None
    if not isinstance(metadata, dict):
        raise BridgeError('camera on ' + endpoint + f' has no frame_metadata.{camera_key}; '
                          'verify --robot-address reaches the intended G1 and its '
                          'camera publisher includes identity metadata')
    try:
        robot_boot = probe.boot_id(metadata.get('host_boot_id'))
    except probe.ProbeError as error:
        raise BridgeError('camera on ' + endpoint + ' has missing or invalid '
                          f'frame_metadata.{camera_key}.host_boot_id; verify the G1 '
                          'address and camera publisher') from error
    stream_id = metadata.get('stream_id')
    if not isinstance(stream_id, str) or not stream_id:
        raise BridgeError('camera on ' + endpoint + ' has missing or invalid '
                          f'frame_metadata.{camera_key}.stream_id')
    return dict(robot_boot_id=robot_boot, camera_stream_id=stream_id)


def discover_sources(robot_address=ROBOT_ADDRESS, freshness_ns=MAX_AGE_NS,
                     camera_key='ego_view'):
    """Read-only bounded SUB discovery; pin source instances, never model sessions."""
    from md_wla.deploy.brainco.clients import Subscriber
    sources_by_name = sources(robot_address)
    subscribers, found, received = {}, {}, {}
    # The measured body feed can stall for a few hundred milliseconds while the
    # link carries the ego-view stream, so a short window can miss the instant at
    # which all three sources are simultaneously fresh. Wait, but never inject.
    deadline = time.monotonic_ns()+20_000_000_000
    try:
        for name, (endpoint, topic) in sources_by_name.items():
            subscribers[name] = Subscriber(endpoint, topic=topic)
        while time.monotonic_ns() < deadline:
            for name, sub in subscribers.items():
                raw = sub.poll()
                if raw is None:
                    continue
                if name == 'camera':
                    identity = camera_identity(raw, sources_by_name[name][0], camera_key)
                    camera_snapshot(raw, identity, camera_key)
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
            if len(found) == len(sources_by_name) and all(0 <= now-stamp < freshness_ns for stamp in received.values()):
                return dict(**found['camera'], **found['body'], **found['hands'])
            time.sleep(0.002)
        # Name the silent wire. A bare deadline message leaves the operator guessing
        # which robot-side process is missing while the native receiver's own
        # first-row deadline (`md_wla_initial_observation_wait_timeout`) is already
        # running; "no usable message" and "seen but stale" are different fixes.
        now = time.monotonic_ns()
        detail = []
        for name, (endpoint, _) in sources_by_name.items():
            if name not in found:
                detail.append(name+' has no usable message on '+endpoint)
            else:
                detail.append(name+' was last fresh '+str(round((now-received[name])/1e6))+
                              ' ms ago on '+endpoint+' (limit '+str(freshness_ns//1_000_000)+' ms)')
        raise BridgeError('current camera/body/dual-hand observations unavailable within discovery '
                          'deadline; '+' ; '.join(detail))
    finally:
        for sub in subscribers.values():
            sub.close()


def load_gr00t_observation_config(path):
    """Load only the measured layout needed by the official GR00T live client."""
    value = read_json(path)
    if set(value) != {'schema', 'camera_key', 'body_joint_names'}:
        raise BridgeError('GR00T observation config must contain only schema, camera_key, and body_joint_names')
    if value['schema'] != GR00T_OBSERVATION_SCHEMA:
        raise BridgeError('unsupported GR00T observation config schema')
    if not isinstance(value['camera_key'], str) or not value['camera_key']:
        raise BridgeError('GR00T observation camera_key must be nonempty text')
    names = value['body_joint_names']
    if (not isinstance(names, list) or len(names) != 29
            or any(not isinstance(name, str) or not name for name in names)
            or len(set(names)) != 29):
        raise BridgeError('GR00T observation body_joint_names must be 29 unique names in source order')
    return value


def site_profile(instruction, mapping_path, identities, clock, evidence_sha256, *,
                 selection: ModelSelection | None = None, observation_config=None,
                 robot_address=ROBOT_ADDRESS):
    if (selection is None) == (observation_config is None):
        raise BridgeError('site profile requires exactly one WLA selection or GR00T observation config')
    camera_key = observation_config['camera_key'] if observation_config else 'ego_view'
    body_joint_names = identities['body_joint_names']
    if observation_config and body_joint_names != observation_config['body_joint_names']:
        raise BridgeError('live body joint layout differs from the GR00T observation configuration')
    profile = dict(schema='brainco.g1.site.v1', mode='live_shadow',
                   description=instruction, calibration=str(mapping_path),
                   policy=dict(url=MODEL_URL, timeout_s=5.0, argv=None, startup_timeout_s=5.0),
                   observations=dict(camera_endpoint=sources(robot_address)['camera'][0],
                       camera_key=camera_key, body_endpoint=sources(robot_address)['body'][0],
                       body_joint_names=body_joint_names,
                       feedback_endpoint=sources(robot_address)['hands'][0],
                       body_status_endpoint=sources(robot_address)['body'][0],
                       body_status_topic='sonic_body_control', clock=dict(mode='mapped_source',
                           evidence_sha256=evidence_sha256, **{key: -clock.offset_ns-clock.uncertainty_ns
                           for key in ('camera_offset_ns', 'body_offset_ns', 'hand_offset_ns')})),
                   commands=dict(body_bind=None, hand_bind=None),
                   roles=dict(body_argv=None, hand_argv=None), agent={})
    if selection is not None:
        profile['bundle'] = str(selection.bundle_path)
    else:
        profile['observation_config'] = observation_config
    return profile


def resolve_hand_command_endpoint(args):
    """The hand command bind for this run: explicit, else this run's Thor address.

    The parsed default used to be the module constant, so an explicit --thor-address
    moved the body token stream to the wire while the hand commands silently stayed
    on the old network. Resolving here keeps both wires on one address unless the
    operator names a different endpoint deliberately.
    """
    if args.hand_command_endpoint:
        return args.hand_command_endpoint
    return with_port(args.thor_address or THOR_ADDRESS, HAND_COMMAND_PORT)


def check_options(args):
    if not args.accept_host_observed_diagnostic:
        raise BridgeError('--accept-host-observed-diagnostic is required for timestamps and conditional 100 ppm drift')
    if not isinstance(args.instruction, str) or not args.instruction.strip() or '\0' in args.instruction:
        raise BridgeError('--instruction must be explicit, nonempty text; it is passed verbatim')
    import math
    if not math.isfinite(args.duration_s) or args.duration_s < 0:
        raise BridgeError('duration must be finite and nonnegative; 0 means continuous')
    if not args.permit_body_actuation and not 2 <= args.duration_s <= 115:
        raise BridgeError('shadow capture requires an explicit duration between 2 and 115 seconds')
    if (type(args.hand_state_hold_ms) is not int
            or not 0 <= args.hand_state_hold_ms <= MAX_HAND_STATE_HOLD_MS):
        raise BridgeError('--hand-state-hold-ms must be an integer between 0 and '
                          + str(MAX_HAND_STATE_HOLD_MS) + '; 0 keeps the fail-closed behaviour')
    if (type(args.observation_lease_ms) is not int
            or not 1 <= args.observation_lease_ms <= MAX_OBSERVATION_LEASE_MS):
        raise BridgeError('--observation-lease-ms must be an integer between 1 and '
                          + str(MAX_OBSERVATION_LEASE_MS) + '; the deployment default is '
                          + str(DEFAULT_OBSERVATION_LEASE_MS)
                          + ' ms and 200 restores the original per-wire contract')
    if args.viewer:
        if args.viewer_port is None:
            # Same convention as the reference viewer: one thousand ports above
            # the policy service, so one host can run several instances.
            policy_port = urlsplit(MODEL_URL).port or 18077
            args.viewer_port = policy_port + 1000
        if not 1 <= args.viewer_port <= 65535:
            raise BridgeError('--viewer-port must be between 1 and 65535')
        if not args.viewer_bind:
            raise BridgeError('--viewer-bind must name an address')


def resolve_data_addresses(args):
    """Use explicit flags, then this deployment's site, then legacy defaults."""
    site = settings()
    args.robot_address = parse_ipv4(args.robot_address or site.get('robot_address', ROBOT_ADDRESS), '--robot-address')
    args.thor_address = parse_ipv4(args.thor_address or site.get('thor_address', THOR_ADDRESS), '--thor-address')


def run(args, *, selection: ModelSelection | None = None):
    check_options(args)  # even direct Namespace callers must acknowledge before any connection
    resolve_data_addresses(args)
    gr00t_mode = bool(getattr(args, 'gr00t_policy_host', None))
    if gr00t_mode:
        if selection is not None:
            raise BridgeError('GR00T startup accepts observation config, not a legacy model selection')
        observation_config = load_gr00t_observation_config(args.gr00t_observation_config)
    else:
        observation_config = None
        selection = selection if selection is not None else load_selection(args.bundle)
    run_id = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S.%fZ')+'-'+uuid.uuid4().hex[:8]
    output = ROOT/'experiments'/('md_wla-thor-fixed-'+run_id)
    output.mkdir(parents=True, exist_ok=False)
    report = dict(schema='md_wla.thor_start.v1', completed=False,
                  mode='body_only' if args.permit_body_actuation else 'SHADOW',
                  instruction=args.instruction, duration_s=args.duration_s,
                  body_transport_mode='fixed_endpoint', action_session_matching=False,
                  hand_commands_sent=0, controllers_started=0, model_workers_started=0,
                  services_changed=False, serial_ports_opened=False,
                  physical_control_ready=False, physical_stop_verified=False,
                  strict_numerical_parity_passed=False, sensor_capture_time_verified=False,
                  drift_bound_is_conditional=True, independent_oscillator_proof=False)
    if gr00t_mode:
        report['gr00t_observation_config'] = observation_config
    else:
        report.update(model_selection=selection.as_record(), bundle_id=selection.bundle_id)
    args.hand_command_endpoint = resolve_hand_command_endpoint(args)
    robot_address = args.robot_address or ROBOT_ADDRESS
    thor_address = args.thor_address or THOR_ADDRESS
    robot_ssh = args.robot_ssh or ('unitree@' + robot_address)
    code = 1
    try:
        hand_mapping = getattr(args, 'hand_mapping', HAND_MAPPING)
        calibration_bytes = hand_mapping.read_bytes()
        mapping = ConfirmedIdentityMapping(json.loads(calibration_bytes))
        mapping_path = output/'md_wla_brainco_hand_mapping.json'
        with mapping_path.open('xb') as stream:
            stream.write(calibration_bytes)  # preserve original confirmation bytes
        report['hand_mapping_status'] = mapping.status
        if not getattr(args, 'gr00t_policy_host', None):
            validate_receipt(http_call('/receipt'), selection)
        freshness_ns = args.observation_lease_ms * 1_000_000
        identities = discover_sources(
            robot_address, freshness_ns,
            camera_key=observation_config['camera_key'] if observation_config else 'ego_view')
        save_json(output/'source_identities.json', identities)
        thor_boot = probe.boot_id(probe.BOOT_PATH.read_text().strip())
        basis = output/'diagnostic-drift-basis.txt'
        with basis.open('x') as stream:
            stream.write(DIAGNOSTIC_BASIS)
        clock_output = output/'clock'
        probe_args = argparse.Namespace(output=clock_output, expected_thor_boot_id=thor_boot,
            robot=robot_ssh,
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
                               selection=selection, observation_config=observation_config, robot_address=robot_address)
        if not gr00t_mode:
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
        if not args.permit_body_actuation and now+int(args.duration_s*1_000_000_000) >= clock.local_end_ns-clock.uncertainty_ns:
            raise BridgeError('fresh clock evidence no longer covers the bounded run; never extend or reuse it')
        entry_args = argparse.Namespace(site=site_path, observation_binding=binding_path,
            clock_map=clock_path, clock_evidence=evidence_path, duration_s=args.duration_s,
            output=output/'capture', mode='live-shadow', observation_lease_ms=args.observation_lease_ms,
            hand_state_hold_ms=args.hand_state_hold_ms)
        if selection is not None:
            entry_args.bundle = selection.bundle_path
        report['observation_lease_ms'] = args.observation_lease_ms
        report['hand_state_hold_ms'] = args.hand_state_hold_ms
        if args.permit_body_actuation:
            entry_args.__dict__.update(permit_body_actuation=True, fixed_endpoint=True, session=None,
                body_bind=with_port(thor_address, BODY_TOKEN_PORT), robot_boot_id=identities['robot_boot_id'],
                site_sha256=hashlib.sha256(site_path.read_bytes()).hexdigest(),
                observation_binding_sha256=hashlib.sha256(binding_path.read_bytes()).hexdigest(),
                permit_hand_actuation=args.permit_hand_actuation,
                hand_command_endpoint=args.hand_command_endpoint or with_port(thor_address, HAND_COMMAND_PORT),
                enable_at_measured_hold=args.enable_at_measured_hold,
                viewer=args.viewer,
                viewer_port=args.viewer_port,
                viewer_bind=args.viewer_bind,
                viewer_assets=args.viewer_assets)
            report.update(hand_actuation_permitted=args.permit_hand_actuation,
                          hand_command_endpoint=args.hand_command_endpoint if args.permit_hand_actuation else None)
            report.update(enable_at_measured_hold=args.enable_at_measured_hold,
                          viewer=args.viewer, viewer_bind=args.viewer_bind,
                          viewer_port=args.viewer_port)
            renewal_index = 0

            def refresh_clock():
                nonlocal renewal_index
                renewal_index += 1
                renewed_output = output / ('clock-renewal-%04d' % renewal_index)
                renewed_args = argparse.Namespace(**vars(probe_args))
                renewed_args.output = renewed_output
                if probe.run(renewed_args) != 0:
                    raise BridgeError('clock renewal failed; old evidence will not be extended')
                new_map = renewed_output / 'clock_mapping.json'
                new_clock = load_clock(new_map, renewed_output / 'evidence.json',
                                       robot_boot_id=identities['robot_boot_id'], thor_boot_id=thor_boot,
                                       now_ns=time.monotonic_ns())
                new_sha = read_json(new_map)['evidence_sha256']
                new_profile = site_profile(args.instruction, mapping_path, identities, new_clock, new_sha,
                                           selection=selection, observation_config=observation_config, robot_address=robot_address)
                new_binding = dict(binding, clock_evidence_sha256=new_sha)
                validate_binding(new_binding, new_profile, new_clock,
                                 thor_boot_id=thor_boot, calibration_bytes=calibration_bytes)
                new_site, new_binding_path = renewed_output / 'site.json', renewed_output / 'binding.json'
                save_json(new_site, new_profile)
                save_json(new_binding_path, new_binding)
                return new_clock, new_site, new_binding_path

            if gr00t_mode:
                from gr00t_official_client import run_existing_session_live
                code = run_existing_session_live(entry_args, observation_config=observation_config,
                    policy_host=args.gr00t_policy_host, policy_port=args.gr00t_policy_port,
                    prompt=args.instruction, refresh_clock=refresh_clock)
            else:
                from md_wla_continuous_control import run as run_continuous
                code = run_continuous(entry_args, selection=selection, refresh_clock=refresh_clock)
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
    parser.add_argument('--bundle', type=Path,
                        help='legacy WLA model bundle (required unless --gr00t-policy-host is used)')
    parser.add_argument('--gr00t-observation-config', type=Path,
                        help='independent camera/body layout config required with --gr00t-policy-host')
    parser.add_argument('--hand-mapping', type=Path, default=HAND_MAPPING,
                        help='confirmed hand mapping JSON (default: beside this module)')
    parser.add_argument('--instruction', required=True)
    parser.add_argument('--duration-s', type=float, default=None,
                        help='0 runs continuously with measured clock renewal; positive values end normally')
    parser.add_argument('--observation-lease-ms', type=int, default=DEFAULT_OBSERVATION_LEASE_MS,
                        help='how old a measured sample may be when a plan is built; deployment '
                             'default ' + str(DEFAULT_OBSERVATION_LEASE_MS) + ' ms (the receiver '
                             'contract is 200 ms per wire, pass 200 to restore it). Larger values '
                             'ride out burst delivery on the robot-Thor link at the cost of acting '
                             'on older state; the 1 s plan window is unchanged')
    parser.add_argument('--hand-state-hold-ms', type=int, default=DEFAULT_HAND_STATE_HOLD_MS,
                        help='how long the last accepted hand sample may be reused while the hand '
                             'feedback carries a fault; default ' + str(DEFAULT_HAND_STATE_HOLD_MS)
                             + ' ms (fail closed). A transient serial fault otherwise freezes the '
                             'camera pairing and ends the run one lease later')
    parser.add_argument('--accept-host-observed-diagnostic', action='store_true')
    parser.add_argument('--permit-body-actuation', action='store_true')
    parser.add_argument('--gr00t-policy-host',
                        help='use the official GR00T PolicyClient loop with the existing live session')
    parser.add_argument('--gr00t-policy-port', type=int, default=5550)
    parser.add_argument('--permit-hand-actuation', action='store_true',
                        help='publish fresh Revo2 hand targets during live body actuation; ignored '
                             'by capture mode and requires --permit-body-actuation')
    parser.add_argument('--hand-command-endpoint',
                        help='explicit tcp://<ipv4>:<port> bind the hand agent connects to '
                             '(default: this run\'s --thor-address with port ' +
                             str(HAND_COMMAND_PORT) + ')')
    parser.add_argument('--enable-at-measured-hold', action='store_true',
                        help='allow an enable whose target is the measured hand position, so the '
                             'hands can be tested while the body merely stands. Off by default.')
    parser.add_argument('--viewer', action='store_true',
                        help='serve the read-only monitoring page; it has no control '
                             'endpoint and never publishes a token or hand command')
    parser.add_argument('--viewer-port', type=int,
                        help='page port; default is the policy port plus 1000')
    parser.add_argument('--viewer-bind', default='0.0.0.0',
                        help='page bind address; pass 127.0.0.1 to require an SSH tunnel')
    parser.add_argument('--viewer-assets', type=Path,
                        help='viewer payload root (default <repo>/assets/viewer)')
    parser.add_argument('--robot-address', type=ipv4,
                        help='explicit IPv4 of the robot wires this host reads (default: '
                             + ROBOT_ADDRESS + '; a wired data path changes only this)')
    parser.add_argument('--thor-address', type=ipv4,
                        help='explicit IPv4 this host binds its body/hand streams to (default: '
                             + THOR_ADDRESS + ')')
    parser.add_argument('--robot-ssh',
                        help='SSH target the clock probe uses to reach the robot (default: '
                             'unitree@<robot-address>, so the measured path matches the data path)')
    args = parser.parse_args(argv)
    if args.gr00t_policy_host:
        if args.bundle is not None:
            parser.error('--bundle is legacy-only; use --gr00t-observation-config for GR00T')
        if args.gr00t_observation_config is None:
            parser.error('--gr00t-observation-config is required with --gr00t-policy-host')
    elif args.bundle is None:
        parser.error('--bundle is required unless --gr00t-policy-host is used')
    elif args.gr00t_observation_config is not None:
        parser.error('--gr00t-observation-config requires --gr00t-policy-host')
    if args.duration_s is None:
        args.duration_s = 0.0 if args.permit_body_actuation else 8.0
    try:
        check_options(args)
    except BridgeError as error:
        parser.error(str(error))
    return run(args)


if __name__ == '__main__':
    raise SystemExit(main())
