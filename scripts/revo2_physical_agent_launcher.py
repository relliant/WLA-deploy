#!/usr/bin/env python3
"""Systemd launcher for the Revo2 physical agent (BrainCo 6-DOF hands).

This process is the --owner-stdin "owner": it keeps the agent's stdin pipe open
for the lifetime of the service. On SIGTERM/SIGINT it closes stdin, which makes
the agent observe the same ``launcher_owner_channel_lost`` EOF it would see if
its SSH launcher dropped, and the agent then performs its own clean hand stop /
worker shutdown. The launcher waits for the agent and propagates its exit code.

Run this under systemd (see revo2-physical-agent.service); it is NOT for a
manual foreground shell.
"""
from __future__ import annotations

import os
import signal
import subprocess
import sys
import time

VENV_PYTHON = "/home/unitree/venvs/revo2-hand-receipt-1178e55-20261010/bin/python"
CHECKOUT = "/home/unitree/revo2-sonic-integration"
EXPECTED_COMMIT = "1178e55b475414e6bcb8b1f53f7f551af41ad9ed"
RUN_ROOT = "/home/unitree/revo2-runs"

# Same bootstrap the AGX launcher uses: pin the checkout commit + cleanliness,
# then import the agent module from that exact source tree.
BOOTSTRAP = (
    "import importlib,pathlib,subprocess,sys;"
    "root=pathlib.Path(sys.argv.pop(1)).resolve(strict=True);"
    "expected_commit=sys.argv.pop(1);"
    "head=subprocess.run(('git','-C',str(root),'rev-parse','HEAD'),check=True,"
    "stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True,timeout=3).stdout.strip();"
    "head==expected_commit or sys.exit('physical agent checkout HEAD mismatch');"
    "dirty=subprocess.run(('git','-C',str(root),'status','--porcelain=v1','--untracked-files=all'),"
    "check=True,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True,timeout=3).stdout;"
    "not dirty or sys.exit('physical agent checkout is dirty');"
    "source=(root/'src').resolve(strict=True);"
    "sys.path.insert(0,str(source));"
    "module=importlib.import_module('revo2_control.sonic_physical_agent');"
    "sys.exit(module.main())"
)


def build_argv() -> list[str]:
    run_id = "physical-service-" + time.strftime("%Y%m%dT%H%M%S") + "Z"
    run_dir = os.path.join(RUN_ROOT, run_id)
    return [
        VENV_PYTHON, "-I", "-B", "-c", BOOTSTRAP, CHECKOUT, EXPECTED_COMMIT,
        "--run-id", run_id,
        "--run-dir", run_dir,
        "--checkout-root", CHECKOUT,
        "--expected-checkout-commit", EXPECTED_COMMIT,
        "--command-schema", "revo2.command.v3",
        "--actuated-sides", "left", "right",
        "--command-endpoint", "tcp://192.168.123.79:5560",
        "--controller-id", "pico-revo2-" + run_id,
        "--expected-command-lease-ms", "200",
        "--ready-timeout-ms", "20000",
        "--expected-command-source", "glove",
        "--feedback-bind-endpoint", "tcp://0.0.0.0:5561",
        "--body-control-endpoint", "tcp://192.168.123.79:5557",
        "--body-control-topic", "sonic_body_control",
        "--expected-body-control-lease-ms", "200",
        "--expected-body-control-source", "sonic_deploy",
        "--tactile-wal-dir", os.path.join(run_dir, "tactile"),
        "--tactile-pub-bind", "tcp://*:5562",
        "--left-port", "/dev/serial/by-path/platform-3610000.xhci-usb-0:2.3.1:1.0-port0",
        "--left-adapter-id-path", "platform-3610000.xhci-usb-0:2.3.1:1.0",
        "--left-adapter-vid", "1a86",
        "--left-adapter-pid", "7523",
        "--left-hand-serial", "BCXTL1357J2500013",
        "--left-hand-hardware-type", "Revo2Touch",
        "--left-baudrate", "460800",
        "--left-slave-id", "126",
        "--left-tactile-kind", "auto",
        "--right-port", "/dev/serial/by-path/platform-3610000.xhci-usb-0:2.3.3:1.0-port0",
        "--right-adapter-id-path", "platform-3610000.xhci-usb-0:2.3.3:1.0",
        "--right-adapter-vid", "1a86",
        "--right-adapter-pid", "7523",
        "--right-hand-serial", "BCXTR1357J2500010",
        "--right-hand-hardware-type", "Revo2Touch",
        "--right-baudrate", "460800",
        "--right-slave-id", "127",
        "--right-tactile-kind", "auto",
        "--native-sonic-body",
        "--move-duration-ms", "50",
        "--permit-actuation",
        "--owner-stdin",
    ]


def main() -> int:
    proc = subprocess.Popen(build_argv(), stdin=subprocess.PIPE)
    closed = {"done": False}

    def close_stdin(signum, frame):
        if not closed["done"]:
            closed["done"] = True
            try:
                proc.stdin.close()
            except Exception:
                pass

    signal.signal(signal.SIGTERM, close_stdin)
    signal.signal(signal.SIGINT, close_stdin)

    # Hold the write end open while the agent runs; on signal we close it above
    # so the agent sees EOF and shuts down cleanly.
    return proc.wait()


if __name__ == "__main__":
    sys.exit(main())
