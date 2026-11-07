#!/usr/bin/env python3
"""Temporary, site-pinned CH343 driver comparison; never opens a hand tty.

This diagnostic is for the two G1 adapters observed on 2026-11-03. It is not
part of controller startup. `inspect` is read-only; `apply` and `rollback`
require root, an idle controller, and the exact adapter identities below.
The vendor module and udev rule are transient (no install or CDC blacklist).
"""
from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess
import sys

ROOT = Path(os.environ.get('MD_WLA_ROOT', Path.cwd())).resolve()
USB = Path('/sys/bus/usb/devices')
DRIVERS = Path('/sys/bus/usb/drivers')
STATE = Path('/run/md-wla-revo2-ch343-test')
RULE = Path('/run/udev/rules.d/99-md-wla-revo2-ch343-test.rules')
KERNEL = '5.10.104-tegra'
MODULE = ROOT / 'runtime/hand/ch343-driver-test-20261103/driver/ch343.ko'
MODULE_SHA256 = '225cedcff8596dbf2c4d9a8c6b0e5231dbc3800148953cfd4dc010123bd52714'
SOURCE_COMMIT = 'b5515b91110f30b8c1a7423674c2dc88f1069a29'
VENDOR = 'usb_ch343'
TARGETS = (
    dict(side='left', usb='1-2.3.2', serial='5C7C006296',
         id_path='platform-3610000.xhci-usb-0:2.3.2:1.0'),
    dict(side='right', usb='1-2.3.1', serial='5CFE010235',
         id_path='platform-3610000.xhci-usb-0:2.3.1:1.0'),
)
ACTIVE_PROGRAMS = {
    'md_wla_robot_session.py', 'md_wla_robot_start.py',
    'revo2_physical_agent_launcher.py', 'sonic_physical_agent.py',
}


def run(*argv):
    result = subprocess.run(argv, check=True, text=True, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, timeout=20)
    return result.stdout.strip()


def error_details(error):
    details = dict(type=type(error).__name__, message=str(error))
    if isinstance(error, OSError):
        details['errno'] = error.errno
    if isinstance(error, subprocess.SubprocessError):
        for key in ('cmd', 'returncode', 'stdout', 'stderr'):
            value = getattr(error, key, None)
            if isinstance(value, bytes):
                value = value.decode(errors='replace')
            if value is not None:
                details[key] = value
    return details


class DriverChangeError(ValueError):
    def __init__(self, original, rollback):
        self.original_error = error_details(original)
        self.rollback_error = error_details(rollback)
        super().__init__('driver change failed: %s; rollback also failed: %s' % (original, rollback))


def driver(interface):
    link = USB / interface / 'driver'
    return link.resolve().name if link.is_symlink() else None


def inventory(*, allow_missing=False):
    result = []
    for target in TARGETS:
        device = USB / target['usb']
        observed = dict(target)
        port = Path('/dev/serial/by-path') / target['id_path']
        observed['port'] = str(port)
        try:
            for key, filename in (('vid', 'idVendor'), ('pid', 'idProduct'),
                                  ('actual_serial', 'serial')):
                observed[key] = (device / filename).read_text().strip()
            bus, number = (int((device / key).read_text()) for key in ('busnum', 'devnum'))
        except FileNotFoundError:
            if not allow_missing:
                raise ValueError('USB adapter missing or re-enumerating: ' + target['side'])
            observed['present'] = False
            result.append(observed)
            continue
        observed['present'] = True
        observed['driver'] = driver(target['usb'] + ':1.0')
        observed['data_driver'] = driver(target['usb'] + ':1.1')
        observed['usb_node'] = '/dev/bus/usb/%03d/%03d' % (bus, number)
        observed['tty'] = str(port.resolve()) if port.exists() else None
        result.append(observed)
    return result


def validate_identity(devices, *, allow_missing=False):
    if len(devices) != len(TARGETS):
        raise ValueError('both hand adapters must be present')
    for observed, expected in zip(devices, TARGETS):
        if any(observed.get(key) != expected[key] for key in ('side', 'usb', 'id_path')):
            raise ValueError('adapter topology does not match the pinned site')
        if observed.get('present') is False:
            if allow_missing:
                continue
            raise ValueError('USB adapter missing or re-enumerating: ' + expected['side'])
        if (observed.get('vid'), observed.get('pid'), observed.get('actual_serial')) != (
                '1a86', '55d3', expected['serial']):
            raise ValueError('adapter identity mismatch: ' + expected['side'])
    # Loading this module could claim another currently unbound WCH device.
    # Refuse any extra WCH device, even if its PID is not in the driver's table.
    allowed = {target['usb'] for target in TARGETS}
    for device in USB.iterdir():
        vid = device / 'idVendor'
        if vid.exists() and vid.read_text().strip() == '1a86' and device.name not in allowed:
            raise ValueError('additional WCH USB device present: ' + device.name)


def assert_idle(devices, proc=Path('/proc')):
    rdevs = set()
    for device in devices:
        for key in ('port', 'usb_node'):
            if not device.get(key):
                continue
            try:
                rdevs.add(Path(device[key]).stat().st_rdev)
            except FileNotFoundError:
                pass
    for process in proc.iterdir():
        if not process.name.isdigit() or int(process.name) == os.getpid():
            continue
        try:
            args = (process / 'cmdline').read_bytes().decode(errors='replace').split('\0')
            if any(Path(arg).name in ACTIVE_PROGRAMS or
                   Path(arg).name.startswith('g1_deploy_onnx') or
                   'revo2_control.sonic_physical_agent' in arg for arg in args):
                raise ValueError('controller/hand agent still running: pid ' + process.name)
            for fd in (process / 'fd').iterdir():
                try:
                    info = fd.stat()
                except FileNotFoundError:
                    continue
                if stat.S_ISCHR(info.st_mode) and info.st_rdev in rdevs:
                    raise ValueError('adapter still owned by pid ' + process.name)
        except (FileNotFoundError, ProcessLookupError):
            continue
        # Permission errors are intentionally fatal: incomplete ownership scans
        # must not authorize a driver change. Mutation requires root.


def udev_rule():
    lines = ['# md_wla temporary CH343 test; exact two adapter serials only.']
    for target in TARGETS:
        match = (
            'ACTION=="add|change", SUBSYSTEM=="tty", KERNEL=="ttyCH343USB*", '
            'ATTRS{idVendor}=="1a86", ATTRS{idProduct}=="55d3", '
            'ATTRS{serial}=="' + target['serial'] + '", ')
        # A separate rule imports ID_PATH before the subsequent rule matches it.
        lines.append(match + 'IMPORT{builtin}="usb_id", IMPORT{builtin}="path_id"')
        lines.append(match +
            'ENV{ID_PATH}=="' + target['id_path'] + '", '
            'GROUP="dialout", MODE="0660", '
            'SYMLINK+="serial/by-path/$env{ID_PATH}"')
    return '\n'.join(lines) + '\n'


def switch(target, desired):
    interface = target['usb'] + ':1.0'
    current = driver(interface)
    if current == desired:
        return
    if current not in (None, 'cdc_acm', VENDOR):
        raise ValueError('unexpected USB driver: ' + str(current))
    if current:
        (DRIVERS / current / 'unbind').write_text(interface)
    (DRIVERS / desired / 'bind').write_text(interface)
    if driver(interface) != desired:
        raise ValueError('USB driver bind did not complete: ' + interface)


def refresh_udev(*, allow_missing=False):
    run('udevadm', 'control', '--reload-rules')
    errors = []
    # Only trigger descendants of the two hand adapters, not other USB devices.
    for target in TARGETS:
        try:
            parent = (USB / target['usb']).resolve(strict=True)
        except FileNotFoundError:
            if not allow_missing:
                errors.append(dict(side=target['side'], error='USB adapter missing'))
            continue
        try:
            run('udevadm', 'trigger', '--action=change', '--subsystem-match=tty',
                '--parent-match=' + str(parent))
        except (OSError, subprocess.SubprocessError) as error:
            errors.append(dict(side=target['side'], error=error_details(error)))
    try:
        run('udevadm', 'settle', '--timeout=10')
    except (OSError, subprocess.SubprocessError) as error:
        errors.append(dict(error=error_details(error)))
    if errors:
        raise ValueError('udev refresh failed: ' + json.dumps(errors))


def verify_ports(expected_driver):
    devices = inventory()
    validate_identity(devices)
    for device in devices:
        if device['driver'] != expected_driver or device['data_driver'] != expected_driver:
            raise ValueError('unexpected interface binding: ' + device['side'])
        port = Path(device['port'])
        if not port.exists() or not stat.S_ISCHR(port.stat().st_mode):
            raise ValueError('pinned serial path missing: ' + device['port'])
        properties = dict(line.split('=', 1) for line in run(
            'udevadm', 'info', '--query=property', '--name=' + str(port)).splitlines()
            if '=' in line)
        if any(properties.get(key) != value for key, value in (
                ('ID_PATH', device['id_path']), ('ID_VENDOR_ID', '1a86'),
                ('ID_MODEL_ID', '55d3'), ('ID_SERIAL_SHORT', device['serial']))):
            raise ValueError('udev identity mismatch: ' + device['side'])
    return devices


def receipt(status, **extra):
    data = dict(status=status, source_commit=SOURCE_COMMIT,
                module_sha256=MODULE_SHA256, robot_commands_sent=0, **extra)
    previous = STATE / 'receipt.json'
    if previous.exists():
        # Preserve the previous attempt, including receipts from the old tool.
        with (STATE / 'history.jsonl').open('a') as history:
            history.write(json.dumps(json.loads(previous.read_text())) + '\n')
    temporary = STATE / 'receipt.tmp'
    temporary.write_text(json.dumps(data, indent=2) + '\n')
    temporary.replace(STATE / 'receipt.json')
    print(json.dumps(data), flush=True)


def restore(*, original_error=None):
    errors = []
    details = []
    devices = inventory(allow_missing=True)
    validate_identity(devices, allow_missing=True)
    for target in TARGETS:
        if not (USB / target['usb']).exists():
            errors.append('USB adapter missing: ' + target['side'])
            continue
        try:
            switch(target, 'cdc_acm')
        except Exception as error:
            errors.append(str(error))
            details.append(error_details(error))
    if RULE.exists():
        if RULE.read_text() != udev_rule():
            errors.append('refusing to remove a modified udev rule')
        else:
            RULE.unlink()
    try:
        refresh_udev(allow_missing=True)
    except Exception as error:
        errors.append(str(error))
        details.append(error_details(error))
    try:
        if (Path('/sys/module') / 'ch343').exists():
            # Never unload a module that another USB interface has claimed.
            bound = [p.name for p in (DRIVERS / VENDOR).iterdir()
                     if p.is_symlink() and ':1.' in p.name]
            if bound:
                raise ValueError('vendor driver still has bound interfaces: ' + repr(bound))
            run('rmmod', 'ch343')
    except Exception as error:
        errors.append(str(error))
        details.append(error_details(error))
    try:
        devices = verify_ports('cdc_acm')
    except Exception as error:
        errors.append(str(error))
        details.append(error_details(error))
        devices = inventory(allow_missing=True)
    receipt('rollback_incomplete' if errors else 'rolled_back', errors=errors,
            error_details=details, original_error=original_error, devices=devices)
    if errors:
        raise ValueError('rollback incomplete: ' + '; '.join(errors))


def apply():
    if os.uname().release != KERNEL:
        raise ValueError('module was built only for ' + KERNEL)
    if hashlib.sha256(MODULE.read_bytes()).hexdigest() != MODULE_SHA256:
        raise ValueError('candidate module checksum mismatch')
    if run('modinfo', '-F', 'vermagic', str(MODULE)).split()[0] != KERNEL:
        raise ValueError('candidate module vermagic mismatch')
    previous = None
    if (STATE / 'receipt.json').exists():
        previous = json.loads((STATE / 'receipt.json').read_text())
        if previous['status'] == 'applied':
            print(json.dumps(dict(status='already_applied', devices=verify_ports(VENDOR))))
            return
        if previous['status'] not in ('rolled_back', 'rollback_incomplete', 'applying'):
            raise ValueError('previous test needs rollback before reapplying')
    # A prior attempt may have failed before making any driver/rule change.
    # Reconcile it only after proving both original bindings/identities and the
    # absence of the candidate module and rule. Never trust the receipt alone.
    devices = verify_ports('cdc_acm')
    if Path('/sys/module/ch343').exists() or RULE.exists():
        raise ValueError('an existing vendor module/rule is not owned by this test')
    receipt('applying', before=devices,
            recovered_previous_status=previous['status'] if previous else None)
    try:
        # Do not reset USB here: on the wedged CH343 this caused descriptor
        # timeouts and disappearance before the driver comparison even started.
        RULE.parent.mkdir(parents=True, exist_ok=True)
        with RULE.open('x') as handle:
            handle.write(udev_rule())
        run('udevadm', 'control', '--reload-rules')
        run('insmod', str(MODULE))
        for target in TARGETS:
            devices = inventory()
            validate_identity(devices)
            assert_idle(devices)
            print('Switching adapter: ' + target['side'], flush=True)
            switch(target, VENDOR)
        refresh_udev()
        receipt('applied', devices=verify_ports(VENDOR))
    except BaseException as original:
        detail = error_details(original)
        print(json.dumps(dict(event='apply_failed', original_error=detail)), flush=True)
        try:
            restore(original_error=detail)
        except BaseException as rollback:
            raise DriverChangeError(original, rollback) from original
        raise


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('inspect', 'apply', 'rollback'), default='inspect', nargs='?')
    args = parser.parse_args(argv)
    # Missing hardware must remain inspectable, and must not prevent rollback
    # of the still-present hand or removal of this tool's temporary rule.
    missing_allowed = args.action in ('inspect', 'rollback')
    devices = inventory(allow_missing=missing_allowed)
    validate_identity(devices, allow_missing=missing_allowed)
    if args.action == 'inspect':
        print(json.dumps(dict(kernel=os.uname().release, devices=devices,
                              candidate_sha256=hashlib.sha256(MODULE.read_bytes()).hexdigest(),
                              robot_commands_sent=0), indent=2))
        return 0
    if os.geteuid() != 0:
        raise ValueError('apply/rollback needs sudo; inspect does not')
    # This is the same lock held throughout the deployed controller session.
    # Require it to exist so a root-created lock cannot prevent future starts.
    with (ROOT / 'service/.md_wla-native-5557.lock').open('r+') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        assert_idle(devices)
        if STATE.is_symlink() or (STATE.exists() and (
                STATE.stat().st_uid != 0 or STATE.stat().st_mode & 0o022)):
            raise ValueError('test state directory must be root-owned and not writable by others')
        if args.action == 'rollback' and not (STATE / 'receipt.json').exists():
            raise ValueError('no receipt; refusing to change a test not owned by this utility')
        STATE.mkdir(mode=0o755, exist_ok=True)
        if args.action == 'apply':
            apply()
        else:
            restore()
    return 0


if __name__ == '__main__':
    try:
        sys.exit(main())
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        report = dict(ok=False, error=str(error), details=error_details(error), robot_commands_sent=0)
        if isinstance(error, DriverChangeError):
            report.update(original_error=error.original_error, rollback_error=error.rollback_error)
        print(json.dumps(report), file=sys.stderr)
        sys.exit(1)
