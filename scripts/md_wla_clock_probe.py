#!/usr/bin/env python3
"""Read-only Thor -> robot CLOCK_MONOTONIC probe, using Python's stdlib only.

Run ON THOR, with its independently checked boot ID. One persistent, strict-host-
key, BatchMode SSH session runs a bounded clock reader on unitree@192.168.103.74.
No controller, model, hand SDK, serial device, or existing service is touched.

No network symmetry is assumed. For each causal echo, robot t2 was sampled
between Thor t1 and t3, so the offset belongs to [t2-t3, t2-t1]. Intersect
intervals after inflating them for an explicitly supplied relative drift bound.
The frozen map covers the ENTIRE requested future window, not just one RTT.

Finite probes cannot guarantee future oscillator/slew behavior. By default this
is diagnostic-only and exits nonzero without clock_mapping.json. Map emission
requires --drift-bound-ppb AND --drift-bound-basis (a file documenting the external
engineering bound and its assumptions). An emitted map is CONDITIONAL on that
bound, causal honest clocks, no suspend/reboot/clock discontinuity, and the
stated timestamp error. A fitted empirical drift is never used as a guarantee.
CLOCK_MONOTONIC excludes suspend; suspend invalidates these assumptions.

All artifacts, including failed probes, go to a fresh --output under experiments.
Evidence hashes bind exact bytes, not a reserialized JSON object. Robot realtime
minus monotonic is bracketed only at probe instants: this is NOT camera hardware
capture-time calibration, nor a bound on future realtime steps.
"""
from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass
import hashlib
import json
import math
import os
from pathlib import Path
import select
import shlex
import socket
import subprocess
import sys
import time
import uuid

SECOND_NS = 1_000_000_000
INT64_MAX = (1 << 63) - 1
MAX_UNCERTAINTY_NS = 20_000_000
MAX_VALIDITY_NS = 120 * SECOND_NS
ROBOT = 'unitree@192.168.103.74'
BOOT_PATH = Path('/proc/sys/kernel/random/boot_id')
MAPPING_SCHEMA = 'md_wla.clock_mapping.v1'
PROBE_SCHEMA = 'md_wla.clock_probe.echo.v1'

# This reader never writes remote files. It expires even if its caller vanishes.
REMOTE_READER = r'''
import json, math, select, sys, time
from pathlib import Path
boot = Path('/proc/sys/kernel/random/boot_id').read_text().strip()
print(json.dumps(dict(schema='md_wla.clock_probe.ready.v1', robot_boot_id=boot,
    monotonic_resolution_ns=math.ceil(time.get_clock_info('monotonic').resolution*1e9),
    realtime_resolution_ns=math.ceil(time.get_clock_info('time').resolution*1e9))), flush=True)
end = time.monotonic() + 60
for seq in range(256):
    remaining = min(5.0, end-time.monotonic())
    if remaining <= 0 or not select.select([sys.stdin], [], [], remaining)[0]: break
    line = sys.stdin.readline(4097)
    if not line: break
    if len(line) > 4096 or not line.endswith('\n'): raise ValueError('bad request length')
    req = json.loads(line)
    if set(req) != {'seq', 't1_ns'} or type(req['seq']) is not int or req['seq'] != seq:
        raise ValueError('bad sequence')
    if type(req['t1_ns']) is not int or req['t1_ns'] < 0: raise ValueError('bad t1')
    t2 = time.monotonic_ns()
    before = time.monotonic_ns()
    realtime = time.time_ns()
    after = time.monotonic_ns()
    print(json.dumps(dict(schema='md_wla.clock_probe.echo.v1', seq=seq,
        t1_ns=req['t1_ns'], t2_ns=t2, robot_boot_id=boot,
        robot_realtime_ns=realtime, robot_realtime_before_ns=before,
        robot_realtime_after_ns=after)), flush=True)
'''


class ProbeError(ValueError):
    """Invalid evidence or an unavailable conservative map; never a fallback."""


def integer(value, name, low=0, high=INT64_MAX):
    if type(value) is not int or not low <= value <= high:
        raise ProbeError(f'{name} must be an integer in [{low}, {high}]')
    return value


def boot_id(value):
    if not isinstance(value, str):
        raise ProbeError('boot ID must be a canonical UUID from /proc')
    try:
        parsed = uuid.UUID(value)
    except ValueError as error:
        raise ProbeError('boot ID must be a canonical UUID from /proc') from error
    if str(parsed) != value or parsed.int == 0:
        raise ProbeError('boot ID must be a nonzero canonical UUID from /proc')
    return value


def drift_margin(elapsed_ns, ppb):
    """Outward rounding; ppb means ns of offset change per Thor second."""
    return (abs(elapsed_ns) * ppb + SECOND_NS - 1) // SECOND_NS


@dataclass(frozen=True)
class ProbeSample:
    seq: int
    t1_ns: int
    t2_ns: int
    t3_ns: int
    robot_boot_id: str
    robot_realtime_ns: int | None = None
    robot_realtime_before_ns: int | None = None
    robot_realtime_after_ns: int | None = None

    @property
    def rtt_ns(self):
        return self.t3_ns - self.t1_ns

    @property
    def midpoint_ns(self):
        return (self.t1_ns + self.t3_ns) // 2


def validate_samples(samples):
    if not isinstance(samples, (list, tuple)) or not 1 <= len(samples) <= 256:
        raise ProbeError('expected 1..256 ordered samples')
    previous = None
    for seq, sample in enumerate(samples):
        if not isinstance(sample, ProbeSample):
            raise ProbeError('expected ProbeSample')
        integer(sample.seq, 'seq')
        if sample.seq != seq:
            raise ProbeError('sequence gap, replay, or reordered sample')
        for name in ('t1_ns', 't2_ns', 't3_ns'):
            integer(getattr(sample, name), name)
        boot_id(sample.robot_boot_id)
        if sample.t3_ns <= sample.t1_ns:
            raise ProbeError('nonpositive RTT or Thor clock rollback')
        epoch = (sample.robot_realtime_ns, sample.robot_realtime_before_ns,
                 sample.robot_realtime_after_ns)
        if any(value is not None for value in epoch):
            for name in ('robot_realtime_ns', 'robot_realtime_before_ns', 'robot_realtime_after_ns'):
                integer(getattr(sample, name), name)
            if not sample.t2_ns <= sample.robot_realtime_before_ns <= sample.robot_realtime_after_ns:
                raise ProbeError('robot clock rollback within realtime bracket')
        if previous:
            if sample.robot_boot_id != previous.robot_boot_id:
                raise ProbeError('robot boot changed during probe')
            if sample.t1_ns <= previous.t3_ns or sample.t2_ns <= previous.t2_ns:
                raise ProbeError('clock rollback, overlapping exchange, or replay')
            if (previous.robot_realtime_after_ns is not None
                    and sample.t2_ns <= previous.robot_realtime_after_ns):
                raise ProbeError('robot clock rollback after realtime bracket')
        previous = sample


def empirical_diagnostics(samples):
    """Descriptive only: neither midpoint offsets nor their slope are bounds."""
    validate_samples(samples)
    rows = []
    for s in samples:
        row = dict(seq=s.seq, rtt_ns=s.rtt_ns,
                   midpoint_offset_ns=s.t2_ns-s.midpoint_ns,
                   causal_offset_interval_ns=[s.t2_ns-s.t3_ns, s.t2_ns-s.t1_ns])
        if s.robot_realtime_ns is not None:
            row['realtime_minus_monotonic_interval_ns'] = [
                s.robot_realtime_ns-s.robot_realtime_after_ns,
                s.robot_realtime_ns-s.robot_realtime_before_ns]
        rows.append(row)
    slope = None
    if len(samples) > 1:
        first, last = samples[0], samples[-1]
        slope = ((rows[-1]['midpoint_offset_ns']-rows[0]['midpoint_offset_ns'])
                 * SECOND_NS / (last.midpoint_ns-first.midpoint_ns))
    return dict(samples=rows, minimum_rtt_ns=min(s.rtt_ns for s in samples),
                endpoint_midpoint_slope_ppb=slope, future_drift_bound_established=False,
                hardware_capture_time_calibrated=False,
                note='Midpoint slope is biased by changing asymmetric delay; realtime brackets '
                     'apply only to these clock reads, not camera capture or future realtime.')


def estimate_clock(samples, *, thor_boot_id, local_start_ns, validity_ns,
                   drift_bound_ppb, timestamp_error_ns=1000,
                   max_rtt_ns=100_000_000, min_samples=5):
    """Pure conservative estimator under an explicit Lipschitz drift model.

    o(t)=robot_monotonic(t)-thor_monotonic(t), |o(t)-o(u)| <= ppb*|t-u|/1e9.
    No constant-rate fit or symmetry assumption is made. Each causal interval is
    first moved to its midpoint with drift padding, then to each reference time.
    All midpoint constraints must be mutually consistent. At local_start, their
    intersection is expanded for the ENTIRE future validity; center and radius
    are integer-rounded outward. Slow valid samples may be omitted, but invalid
    samples (including rollback) can never be hidden by RTT filtering.
    """
    validate_samples(samples)
    boot_id(thor_boot_id)
    if thor_boot_id == samples[0].robot_boot_id:
        raise ProbeError('Thor and robot boot IDs must be distinct')
    integer(local_start_ns, 'local_start_ns')
    integer(validity_ns, 'validity_ns', 1, MAX_VALIDITY_NS)
    integer(drift_bound_ppb, 'drift_bound_ppb', 0, SECOND_NS-1)
    integer(timestamp_error_ns, 'timestamp_error_ns', 1, MAX_UNCERTAINTY_NS)
    integer(max_rtt_ns, 'max_rtt_ns', 1, 2*SECOND_NS)
    integer(min_samples, 'min_samples', 2, 256)
    end = integer(local_start_ns+validity_ns, 'local_end_ns')
    if local_start_ns < samples[-1].t3_ns:
        raise ProbeError('validity must start at or after the last completed probe')
    accepted = [s for s in samples if s.rtt_ns <= max_rtt_ns]
    if len(accepted) < min_samples:
        raise ProbeError('too few acceptable RTT samples; no map')
    all_intervals = []
    for s in samples:
        pad = timestamp_error_ns + drift_margin(
            max(s.midpoint_ns-s.t1_ns, s.t3_ns-s.midpoint_ns), drift_bound_ppb)
        all_intervals.append((s.midpoint_ns, s.t2_ns-s.t3_ns-pad, s.t2_ns-s.t1_ns+pad))
    intervals = [bounds for s, bounds in zip(samples, all_intervals) if s.rtt_ns <= max_rtt_ns]

    def intersection(at, constraints):
        lower = max(lo-drift_margin(at-mid, drift_bound_ppb) for mid, lo, hi in constraints)
        upper = min(hi+drift_margin(at-mid, drift_bound_ppb) for mid, lo, hi in constraints)
        if lower > upper:
            raise ProbeError('offset intervals inconsistent with declared drift/error bounds')
        return lower, upper

    # Slow exchanges cannot authorize a map or hide a clock discontinuity.
    for mid, _, _ in all_intervals:
        intersection(mid, all_intervals)
    lower, upper = intersection(local_start_ns, intervals)
    future = drift_margin(validity_ns, drift_bound_ppb)
    offset = (lower+upper)//2
    uncertainty = max(offset-lower, upper-offset) + future
    integer(offset, 'offset_ns', -INT64_MAX, INT64_MAX)
    if uncertainty > MAX_UNCERTAINTY_NS:
        raise ProbeError(f'full-window uncertainty {uncertainty} ns exceeds 5000000 ns cap')
    if validity_ns <= uncertainty:
        raise ProbeError('no conservatively usable validity interval')
    integer(local_start_ns+offset, 'converted start')
    integer(end+offset, 'converted end')
    fields = dict(schema=MAPPING_SCHEMA, thor_boot_id=thor_boot_id,
                  robot_boot_id=samples[0].robot_boot_id, local_start_ns=local_start_ns,
                  local_end_ns=end, offset_ns=offset, uncertainty_ns=uncertainty)
    diagnostics = dict(reference_interval_ns=[lower, upper],
                       full_window_interval_ns=[lower-future, upper+future],
                       future_drift_margin_ns=future,
                       accepted_sequences=[s.seq for s in accepted],
                       excluded_high_rtt_sequences=[s.seq for s in samples if s.rtt_ns > max_rtt_ns],
                       drift_model='absolute_relative_offset_lipschitz_bound',
                       drift_bound_ppb=drift_bound_ppb, timestamp_error_ns=timestamp_error_ns,
                       bound_is_conditional_on_external_basis=True,
                       future_drift_bound_established_by_probe=False)
    return fields, diagnostics


def json_bytes(value):
    return (json.dumps(value, sort_keys=True, indent=2, allow_nan=False)+'\n').encode()


def write_new(path, data):
    with Path(path).open('xb') as handle:
        handle.write(data)


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def bind_evidence(fields, evidence_bytes):
    expected = {'schema', 'thor_boot_id', 'robot_boot_id', 'local_start_ns',
                'local_end_ns', 'offset_ns', 'uncertainty_ns'}
    if set(fields) != expected or fields['schema'] != MAPPING_SCHEMA:
        raise ProbeError('invalid mapping fields')
    return dict(fields, evidence_sha256=sha256(evidence_bytes))


def validate_robot_target(robot):
    """One explicit user@host SSH target: never a bare host, empty part or list."""
    if not isinstance(robot, str) or robot.count('@') != 1 or any(c.isspace() for c in robot):
        raise ProbeError('clock probe robot must be an explicit user@host SSH target')
    user, host = robot.split('@')
    if not user or not host:
        raise ProbeError('clock probe robot must be an explicit user@host SSH target')
    return robot


def ssh_command_robot(args):
    """The SSH target this probe must use, so the measured path matches the data path."""
    return validate_robot_target(getattr(args, 'robot', None) or ROBOT)


def ssh_command(robot=ROBOT):
    validate_robot_target(robot)
    return ['ssh', '-T', '-o', 'BatchMode=yes', '-o', 'StrictHostKeyChecking=yes',
            '-o', 'ConnectTimeout=5', '-o', 'ConnectionAttempts=1',
            '-o', 'ServerAliveInterval=3', '-o', 'ServerAliveCountMax=2',
            '-o', 'ControlMaster=no', '-o', 'ControlPath=none',
            '-o', 'ClearAllForwardings=yes', '-o', 'PermitLocalCommand=no',
            robot, 'python3 -u -c '+shlex.quote(REMOTE_READER)]


class SSHClockReader:
    """One owned SSH child, bounded nonblocking pipe I/O and raw byte journal."""
    def __init__(self, journal, stderr, deadline_ns, now_ns=time.monotonic_ns, robot=ROBOT):
        self.journal, self.deadline_ns, self.now_ns = journal, deadline_ns, now_ns
        self.robot = robot
        self.child = subprocess.Popen(ssh_command(self.robot), stdin=subprocess.PIPE,
                                      stdout=subprocess.PIPE, stderr=stderr, bufsize=0)
        os.set_blocking(self.child.stdin.fileno(), False)
        os.set_blocking(self.child.stdout.fileno(), False)

    def log(self, event):
        self.journal.write(json.dumps(event, sort_keys=True, allow_nan=False)+'\n')
        self.journal.flush()

    def wait(self, *, write=False, deadline_ns):
        remaining = (min(deadline_ns, self.deadline_ns)-self.now_ns())/SECOND_NS
        if remaining <= 0:
            raise ProbeError('bounded SSH probe timeout')
        readable, writable, _ = select.select([] if write else [self.child.stdout],
                                              [self.child.stdin] if write else [], [], remaining)
        if not (readable or writable):
            raise ProbeError('bounded SSH probe timeout')

    def receive(self, deadline_ns):
        line = bytearray()
        while True:
            self.wait(deadline_ns=deadline_ns)
            data = os.read(self.child.stdout.fileno(), 4097)
            received = self.now_ns()  # before JSON parsing or any evidence disk I/O
            if not data:
                raise ProbeError('SSH reader exited before a complete response')
            self.log(dict(event='stdout_chunk', received_ns=received, hex=data.hex()))
            if received > min(deadline_ns, self.deadline_ns):
                raise ProbeError('SSH response arrived after bounded deadline')
            line.extend(data)
            if len(line) > 4096:
                raise ProbeError('oversized SSH response')
            if b'\n' in line:
                if not line.endswith(b'\n') or line.count(b'\n') != 1:
                    raise ProbeError('unsolicited or multiple SSH response lines')
                try:
                    value = json.loads(line)
                except (ValueError, UnicodeError) as error:
                    raise ProbeError('invalid SSH JSON response') from error
                if not isinstance(value, dict):
                    raise ProbeError('SSH response must be an object')
                return value, received

    def exchange(self, seq, timeout_ns):
        t1 = self.now_ns()  # before request construction and every write
        payload = (json.dumps(dict(seq=seq, t1_ns=t1))+'\n').encode()
        self.log(dict(event='request', seq=seq, t1_ns=t1, hex=payload.hex()))
        remaining = memoryview(payload)
        while remaining:
            self.wait(write=True, deadline_ns=t1+timeout_ns)
            sent = os.write(self.child.stdin.fileno(), remaining)
            if not sent:
                raise ProbeError('SSH request pipe closed')
            remaining = remaining[sent:]
        response, t3 = self.receive(t1+timeout_ns)
        required = {'schema', 'seq', 't1_ns', 't2_ns', 'robot_boot_id', 'robot_realtime_ns',
                    'robot_realtime_before_ns', 'robot_realtime_after_ns'}
        if set(response) != required or response['schema'] != PROBE_SCHEMA:
            raise ProbeError('unexpected echo schema')
        if type(response['seq']) is not int or response['seq'] != seq:
            raise ProbeError('echo sequence mismatch')
        if type(response['t1_ns']) is not int or response['t1_ns'] != t1:
            raise ProbeError('echo t1 mismatch')
        response.pop('schema')
        return ProbeSample(t3_ns=t3, **response)

    def close(self):
        child = self.child
        child.stdin.close()
        try:
            child.wait(timeout=1)
        except subprocess.TimeoutExpired:
            child.terminate()  # owned SSH only, never another process/service
            try:
                child.wait(timeout=1)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait(timeout=1)
        finally:
            child.stdout.close()
        self.log(dict(event='ssh_closed', returncode=child.returncode))


def collect(args, output, evidence):
    thor = boot_id(BOOT_PATH.read_text().strip())
    if thor != boot_id(args.expected_thor_boot_id):
        raise ProbeError('local boot differs from independently checked Thor boot ID')
    evidence.update(thor_boot_id=thor, hostname=socket.gethostname(),
                    local_monotonic_resolution_ns=math.ceil(
                        time.get_clock_info('monotonic').resolution*SECOND_NS))
    deadline = time.monotonic_ns()+int(args.total_timeout_s*SECOND_NS)
    samples = []
    evidence['samples'] = []
    with (output/'raw_probe.jsonl').open('x') as journal, (output/'ssh.stderr').open('xb') as stderr:
        reader = SSHClockReader(journal, stderr, deadline,
                                robot=ssh_command_robot(args))
        try:
            ready, _ = reader.receive(min(deadline, time.monotonic_ns()+8*SECOND_NS))
            if set(ready) != {'schema', 'robot_boot_id', 'monotonic_resolution_ns', 'realtime_resolution_ns'}:
                raise ProbeError('invalid SSH ready fields')
            if ready['schema'] != 'md_wla.clock_probe.ready.v1':
                raise ProbeError('invalid SSH ready schema')
            boot_id(ready['robot_boot_id'])
            if ready['robot_boot_id'] == thor:
                raise ProbeError('robot and Thor are the same boot')
            integer(ready['monotonic_resolution_ns'], 'robot clock resolution', 1, MAX_UNCERTAINTY_NS)
            integer(ready['realtime_resolution_ns'], 'robot realtime resolution', 1, SECOND_NS)
            evidence['robot_ready'] = ready
            for seq in range(args.samples):
                if seq:
                    delay = int(args.interval_s*SECOND_NS)
                    if time.monotonic_ns()+delay >= deadline:
                        raise ProbeError('total probe time budget exhausted')
                    time.sleep(delay/SECOND_NS)
                sample = reader.exchange(seq, int(args.probe_timeout_s*SECOND_NS))
                evidence['samples'].append(asdict(sample))  # preserve invalid sample too
                if sample.robot_boot_id != ready['robot_boot_id']:
                    raise ProbeError('echo boot differs from ready boot')
                samples.append(sample)
                validate_samples(samples)
            if BOOT_PATH.read_text().strip() != thor:
                raise ProbeError('Thor boot changed during measurement')
        finally:
            reader.close()
    return samples


def run(args):
    output = args.output.resolve()
    if 'experiments' not in output.parts:
        raise ProbeError('output must be under experiments')
    output.mkdir(parents=True, exist_ok=False)
    evidence = dict(schema='md_wla.clock_probe.evidence.v1', robot=getattr(args, 'robot', ROBOT),
                    source_sha256=sha256(Path(__file__).read_bytes()),
                    remote_reader_sha256=sha256(REMOTE_READER.encode()),
                    configuration={key: str(value) if isinstance(value, Path) else value
                                   for key, value in vars(args).items()},
                    mapping_candidate_ready=False, robot_commands_sent=0,
                    hardware_capture_time_calibrated=False)
    fields = None
    try:
        if args.drift_bound_basis is not None:
            basis = args.drift_bound_basis.read_bytes()
            if not basis.strip() or len(basis) > 1_000_000:
                raise ProbeError('drift basis must be nonempty and at most 1 MB')
            write_new(output/'drift_bound_basis.txt', basis)
            evidence['drift_bound_basis_sha256'] = sha256(basis)
        samples = collect(args, output, evidence)
        evidence['empirical'] = empirical_diagnostics(samples)
        if args.drift_bound_ppb is None:
            raise ProbeError('diagnostic only: no externally justified future drift bound supplied')
        timestamp_error = max(args.timestamp_error_ns,
                              evidence['local_monotonic_resolution_ns']
                              + evidence['robot_ready']['monotonic_resolution_ns'])
        fields, estimate = estimate_clock(samples, thor_boot_id=evidence['thor_boot_id'],
            local_start_ns=time.monotonic_ns(), validity_ns=int(args.validity_s*SECOND_NS),
            drift_bound_ppb=args.drift_bound_ppb, timestamp_error_ns=timestamp_error,
            max_rtt_ns=int(args.max_rtt_ms*1_000_000))
        evidence['estimate'] = estimate
        evidence['mapping_fields'] = fields
        evidence['mapping_candidate_ready'] = True
    except (Exception, KeyboardInterrupt) as error:
        evidence['error'] = f'{type(error).__name__}: {error}'
        fields = None
    for name in ('raw_probe.jsonl', 'ssh.stderr', 'drift_bound_basis.txt'):
        path = output/name
        if path.exists():
            evidence.setdefault('artifact_sha256', {})[name] = sha256(path.read_bytes())
    # Finalize evidence before binding its exact bytes in the strict sender schema.
    encoded = json_bytes(evidence)
    write_new(output/'evidence.json', encoded)
    report = dict(schema='md_wla.clock_probe.report.v1', passed=False, output=str(output),
                  evidence_sha256=sha256(encoded), robot_commands_sent=0,
                  hardware_capture_time_calibrated=False,
                  future_drift_guaranteed_by_probe=False)
    if fields is not None:
        if time.monotonic_ns() >= fields['local_end_ns']-fields['uncertainty_ns']:
            report['error'] = 'map expired while saving evidence; no mapping emitted'
        else:
            mapping = bind_evidence(fields, encoded)
            write_new(output/'clock_mapping.json', json_bytes(mapping))
            report.update(passed=True, mapping=mapping,
                          bound_status='conditional_on_external_drift_basis_and_clock_assumptions')
    else:
        report['error'] = evidence.get('error', 'no usable map')
    write_new(output/'report.json', json_bytes(report))
    print(json.dumps(report, sort_keys=True, indent=2))
    return 0 if report['passed'] else 1


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--expected-thor-boot-id', required=True)
    parser.add_argument('--robot', default=ROBOT,
                        help='user@host SSH target of the robot clock reader (default: ' + ROBOT +
                             '; keep it on the same path the data uses)')
    parser.add_argument('--samples', type=int, default=32)
    parser.add_argument('--interval-s', type=float, default=0.25)
    parser.add_argument('--probe-timeout-s', type=float, default=2.0)
    parser.add_argument('--total-timeout-s', type=float, default=45.0)
    parser.add_argument('--max-rtt-ms', type=float, default=100.0)
    parser.add_argument('--validity-s', type=float, default=20.0)
    parser.add_argument('--timestamp-error-ns', type=int, default=1000)
    parser.add_argument('--drift-bound-ppb', type=int,
                        help='external absolute relative drift bound; 100000 ppb = 100 ppm')
    parser.add_argument('--drift-bound-basis', type=Path,
                        help='file documenting bound provenance, no-suspend/slew assumptions and limitations')
    args = parser.parse_args(argv)
    try:
        boot_id(args.expected_thor_boot_id)
        integer(args.samples, 'samples', 5, 256)
        integer(args.timestamp_error_ns, 'timestamp_error_ns', 1, MAX_UNCERTAINTY_NS)
        for name, lo, hi in (('interval_s', 0.001, 2), ('probe_timeout_s', 0.01, 2),
                             ('total_timeout_s', 1, 50), ('max_rtt_ms', 0.001, 2000),
                             ('validity_s', 0.001, 120)):
            value = getattr(args, name)
            if not math.isfinite(value) or not lo <= value <= hi:
                raise ProbeError(f'{name} must be finite in [{lo}, {hi}]')
        if (args.drift_bound_ppb is None) != (args.drift_bound_basis is None):
            raise ProbeError('supply both drift bound and basis, or neither for diagnostic-only probing')
        if args.drift_bound_ppb is not None:
            integer(args.drift_bound_ppb, 'drift_bound_ppb', 0, SECOND_NS-1)
    except ProbeError as error:
        parser.error(str(error))
    return run(args)


if __name__ == '__main__':
    raise SystemExit(main())
