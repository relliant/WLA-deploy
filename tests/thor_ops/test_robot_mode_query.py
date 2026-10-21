"""The takeover gate's mode query stays read-only.

`md_wla_startup_release_mode_failed` is invisible from the operator's seat, so the
field needs a query it can trust not to change anything. These tests pin that: the
entry calls CheckMode and nothing else, and reports an active mode as a non-zero
exit so a scripted caller cannot mistake it for "clear".
"""
import importlib.util
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "md_wla_robot_mode.py"
spec = importlib.util.spec_from_file_location("md_wla_robot_mode", SCRIPT)
robot_mode = importlib.util.module_from_spec(spec)
sys.modules["md_wla_robot_mode"] = robot_mode
spec.loader.exec_module(robot_mode)


class FakeClient:
    calls = []

    def __init__(self):
        pass

    def SetTimeout(self, seconds):
        FakeClient.calls.append(("timeout", seconds))

    def Init(self):
        FakeClient.calls.append(("init", None))

    def CheckMode(self):
        FakeClient.calls.append(("check", None))
        return FakeClient.reply

    def ReleaseMode(self):  # must never be reached
        FakeClient.calls.append(("release", None))
        raise AssertionError("the query must never release a mode")


def install(monkeypatch, reply):
    FakeClient.reply = reply
    FakeClient.calls = []
    core = type(sys)("unitree_sdk2py.core.channel")
    core.ChannelFactoryInitialize = lambda domain, interface: FakeClient.calls.append(("dds", interface))
    client_module = type(sys)("unitree_sdk2py.comm.motion_switcher.motion_switcher_client")
    client_module.MotionSwitcherClient = FakeClient
    package = type(sys)("unitree_sdk2py")
    monkeypatch.setitem(sys.modules, "unitree_sdk2py", package)
    monkeypatch.setitem(sys.modules, "unitree_sdk2py.core", type(sys)("unitree_sdk2py.core"))
    monkeypatch.setitem(sys.modules, "unitree_sdk2py.core.channel", core)
    monkeypatch.setitem(sys.modules, "unitree_sdk2py.comm", type(sys)("unitree_sdk2py.comm"))
    monkeypatch.setitem(sys.modules, "unitree_sdk2py.comm.motion_switcher", type(sys)("unitree_sdk2py.comm.motion_switcher"))
    monkeypatch.setitem(sys.modules, "unitree_sdk2py.comm.motion_switcher.motion_switcher_client", client_module)


def test_no_active_mode_is_clear(monkeypatch, capsys):
    install(monkeypatch, (0, {"form": "0", "name": ""}))
    assert robot_mode.main(["--interface", "eth1"]) == 0
    assert "nothing to release" in capsys.readouterr().out
    assert [name for name, _ in FakeClient.calls] == ["dds", "timeout", "init", "check"]


def test_an_active_mode_is_reported_as_not_clear_and_names_the_write(monkeypatch, capsys):
    install(monkeypatch, (0, {"form": "0", "name": "ai"}))
    assert robot_mode.main([]) == 1
    out = capsys.readouterr()
    assert "name=ai" in out.out
    assert "md_wla_startup_release_mode_failed" in out.err
    assert "release" not in [name for name, _ in FakeClient.calls]


def test_a_rejected_query_is_its_own_error(monkeypatch, capsys):
    install(monkeypatch, (3103, {}))
    assert robot_mode.main([]) == 1
    assert "rejected the query" in capsys.readouterr().err
