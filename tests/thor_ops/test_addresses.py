"""The data path's addresses are configuration; its refusal of names is not.

The Thor<->robot data path used to be pinned to two WiFi addresses inside six
files plus one native compile-time check. A wired link therefore needed a code
change. These tests pin the two halves of the fix: every entry takes an explicit
address, and every entry still refuses a hostname, wildcard or malformed literal —
that refusal is the property worth keeping, not the two addresses themselves.
"""
import argparse
import importlib.util
import json
from pathlib import Path
import sys
import types

import pytest

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "src"
SCRIPTS = SRC / "md_wla_thor"
sys.path[:0] = [str(SRC), str(SCRIPTS), str(SRC / "md_wla_robot"),
                str(SRC / "md_wla_common")]


def load(name):
    directories = {
        "md_wla_addresses": SRC / "md_wla_common",
        "md_wla_robot_start": SRC / "md_wla_robot",
        "md_wla_robot_session": SRC / "md_wla_robot",
        "revo2_physical_agent_launcher": SRC / "md_wla_robot",
    }
    spec = importlib.util.spec_from_file_location(
        name, directories.get(name, SCRIPTS) / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


addresses = load("md_wla_addresses")


def test_explicit_ipv4_is_accepted_and_canonical():
    for good in ("192.168.103.74", "10.42.0.2", "127.0.0.1", "172.16.9.201"):
        assert addresses.parse_ipv4(good) == good
    assert addresses.with_port("10.42.0.2", 5556) == "tcp://10.42.0.2:5556"
    assert addresses.endpoint("tcp://10.42.0.2:5556") == ("10.42.0.2", 5556)


def test_names_wildcards_and_shortcuts_are_refused():
    for bad in ("robot", "robot.local", "192.168.103", "192.168.103.74.1", "0.0.0.0",
                "255.255.255.255", "192.168.103.256", "192.168.103.074", " 10.0.0.1",
                "10.0.0.1 ", ""):
        with pytest.raises(ValueError):
            addresses.parse_ipv4(bad)
    for bad in ("10.42.0.1:5556", "udp://10.42.0.1:5556", "tcp://robot:5556",
                "tcp://10.42.0.1", "tcp://10.42.0.1:0", "tcp://10.42.0.1:65536",
                "tcp://10.42.0.1:05556"):
        with pytest.raises(ValueError):
            addresses.endpoint(bad, "wire")
    with pytest.raises(argparse.ArgumentTypeError):
        addresses.ipv4("robot.local")


def test_every_wire_port_is_named_once():
    assert addresses.RESERVED_PORTS == (addresses.CAMERA_PORT, addresses.HAND_FEEDBACK_PORT,
                                        addresses.MODEL_PORT)
    assert set(addresses.WIRE_PORTS) == {5555, 5556, 5557, 5560, 5561, 18077}


def test_robot_body_controller_takes_the_thor_address_and_defaults_to_today():
    robot_start = load("md_wla_robot_start")
    out = Path("/home/unitree/lsy/md_wla_deploy/experiments/probe")
    default = robot_start.native_argv(None, out)
    assert default[default.index("--zmq-host") + 1] == "192.168.103.188"
    assert default[default.index("--zmq-port") + 1] == "5556"
    assert default[default.index("--zmq-out-port") + 1] == "5557"
    wired = robot_start.native_argv(None, out, None, None, "10.42.0.2")
    assert wired[wired.index("--zmq-host") + 1] == "10.42.0.2"
    with pytest.raises(ValueError):
        robot_start.native_argv(None, out, None, None, "thor.local")


def test_source_relay_follows_thor_but_executor_stays_local():
    launcher = load('revo2_physical_agent_launcher')
    session = load('md_wla_robot_session')
    argv = launcher.build_argv()
    assert argv[argv.index('--command-endpoint') + 1] == 'tcp://127.0.0.1:5560'
    source = session.hand_source_argv('10.42.0.2')
    assert source[source.index('--input-endpoint') + 1] == 'tcp://10.42.0.2:5560'
    with pytest.raises(ValueError):
        session.hand_source_argv('thor.local')


def test_thor_reads_the_robot_at_the_configured_address():
    thor_start = load("md_wla_thor_start")
    assert thor_start.sources("10.42.0.2") == {
        "camera": ("tcp://10.42.0.2:5555", b""),
        "body": ("tcp://10.42.0.2:5557", b"g1_debug"),
        "hands": ("tcp://10.42.0.2:5561", b""),
    }
    assert thor_start.SOURCES == thor_start.sources(thor_start.ROBOT_ADDRESS)
    profile = thor_start.site_profile(
        "instruction", Path("/tmp/mapping.json"),
        {"body_joint_names": ["j"] * 29}, type("C", (), {"offset_ns": 0, "uncertainty_ns": 0})(),
        "evidence", selection=type("S", (), {"bundle_path": Path("/tmp/bundle")}) (),
        robot_address="10.42.0.2")
    assert profile["observations"]["camera_endpoint"] == "tcp://10.42.0.2:5555"
    assert profile["observations"]["body_endpoint"] == "tcp://10.42.0.2:5557"
    assert profile["observations"]["feedback_endpoint"] == "tcp://10.42.0.2:5561"


def test_clock_probe_follows_the_same_path_as_the_data():
    probe = load("md_wla_clock_probe")
    assert probe.ssh_command_robot(argparse.Namespace(robot="unitree@10.42.0.2")) == "unitree@10.42.0.2"
    assert probe.ssh_command_robot(argparse.Namespace(robot=None)) == probe.ROBOT
    assert probe.ssh_command("unitree@10.42.0.2")[-2] == "unitree@10.42.0.2"
    # An empty flag means "use the default"; a bare or truncated target never does.
    assert probe.ssh_command_robot(argparse.Namespace(robot="")) == probe.ROBOT
    for bad in ("10.42.0.2", "unitree@", "unitree@10.42.0.2 extra"):
        with pytest.raises(Exception):
            probe.ssh_command_robot(argparse.Namespace(robot=bad))


@pytest.mark.parametrize('metadata', [None, {}, {'ego_view': None}, {'ego_view': 'bad'}])
def test_camera_without_metadata_names_the_wire_instead_of_blames_clock(metadata):
    thor_start = load('md_wla_thor_start')
    raw = {'timestamps': {'ego_view': 1793676535.6}, 'images': {'ego_view': b'jpeg'}}
    if metadata is not None:
        raw['frame_metadata'] = metadata
    with pytest.raises(thor_start.BridgeError, match='camera on tcp://10.42.0.2:5555.*frame_metadata'):
        thor_start.camera_identity(raw, 'tcp://10.42.0.2:5555')


@pytest.mark.parametrize('boot', [None, 'unknown', 'BE8DC550-55C3-4EC6-A96A-B10B36391E48'])
def test_camera_identity_still_rejects_missing_or_noncanonical_boot(boot):
    thor_start = load('md_wla_thor_start')
    raw = {'frame_metadata': {'ego_view': {'host_boot_id': boot, 'stream_id': 'camera'}}}
    with pytest.raises(thor_start.BridgeError, match='frame_metadata.ego_view.host_boot_id'):
        thor_start.camera_identity(raw, 'tcp://10.42.0.2:5555')


def test_camera_identity_preserves_real_source_and_requires_stream():
    thor_start = load('md_wla_thor_start')
    boot = 'be8dc550-55c3-4ec6-a96a-b10b36391e48'
    raw = {'frame_metadata': {'ego_view': {'host_boot_id': boot, 'stream_id': 'camera'}}}
    assert thor_start.camera_identity(raw, 'tcp://10.42.0.2:5555') == {
        'robot_boot_id': boot, 'camera_stream_id': 'camera'}
    del raw['frame_metadata']['ego_view']['stream_id']
    with pytest.raises(thor_start.BridgeError, match='frame_metadata.ego_view.stream_id'):
        thor_start.camera_identity(raw, 'tcp://10.42.0.2:5555')


def test_the_entry_registers_and_resolves_its_address_flags(monkeypatch):
    """A flag that parses is not the same as a flag that is wired: call the entry.

    One refactor of this entry silently dropped the flag registration while the
    code that reads the values stayed, which only fails on real hardware. So drive
    the entry's own main() with a stubbed run instead of checking the module text.
    """
    thor_start = load("md_wla_thor_start")
    captured = {}
    monkeypatch.setattr(thor_start, "run", lambda args, **kw: captured.update(vars(args)) or 0)
    base = ["--bundle", "releases/x/bundle", "--instruction", "i",
            "--accept-host-observed-diagnostic"]
    assert thor_start.main(base) == 0
    assert captured["robot_address"] is None and captured["thor_address"] is None
    assert captured["robot_ssh"] is None
    assert thor_start.main(base + ["--robot-address", "10.42.0.2", "--thor-address", "10.42.0.1",
                                   "--robot-ssh", "unitree@10.42.0.2"]) == 0
    assert captured["robot_address"] == "10.42.0.2"
    assert captured["thor_address"] == "10.42.0.1"
    assert captured["robot_ssh"] == "unitree@10.42.0.2"
    with pytest.raises(SystemExit):
        thor_start.main(base + ["--robot-address", "thor.local"])


def test_the_robot_entry_registers_its_thor_address_flag(monkeypatch, tmp_path, capsys):
    robot_start = load("md_wla_robot_start")
    monkeypatch.setattr(robot_start, "ROOT", tmp_path)
    # The startup lock lives beside the tool, so point it into the test directory
    # too; the entry itself is unchanged and still creates it on demand.
    monkeypatch.setattr(robot_start, "LOCK", tmp_path / "service" / "startup.lock")
    monkeypatch.setattr(robot_start, "controller_processes", lambda: [])
    monkeypatch.setattr(robot_start, "require_free_endpoint", lambda: None)
    monkeypatch.setattr(robot_start, "verify_assets", lambda: {})
    assert robot_start.main(["--dry-run", "--thor-address", "10.42.0.2"]) == 0
    assert "--zmq-host 10.42.0.2" in capsys.readouterr().out
    with pytest.raises(SystemExit):
        robot_start.main(["--dry-run", "--thor-address", "robot.local"])


def test_the_hand_command_bind_follows_this_runs_thor_address():
    """Both wires must sit on one address unless the operator says otherwise."""
    thor_start = load("md_wla_thor_start")

    def args(hand_command_endpoint=None, thor_address=None):
        return types.SimpleNamespace(hand_command_endpoint=hand_command_endpoint,
                                     thor_address=thor_address)

    assert thor_start.resolve_hand_command_endpoint(args()) == "tcp://192.168.103.188:5560"
    assert thor_start.resolve_hand_command_endpoint(args(thor_address="192.168.123.222")) == \
        "tcp://192.168.123.222:5560"
    assert thor_start.resolve_hand_command_endpoint(
        args(hand_command_endpoint="tcp://10.9.9.9:5599", thor_address="192.168.123.222")) == \
        "tcp://10.9.9.9:5599"
    # The parsed default must stay empty, otherwise the resolution above never runs.
    parser = argparse.ArgumentParser()
    parser.add_argument("--hand-command-endpoint", default=None)
    assert parser.parse_args([]).hand_command_endpoint is None


def selected_contract(name):
    return types.SimpleNamespace(contract=types.SimpleNamespace(name=name))


def test_observation_mapping_precedence_cli_then_environment(monkeypatch, tmp_path):
    thor_start = load("md_wla_thor_start")
    cli = tmp_path / "cli.json"
    env = tmp_path / "env.json"
    cli.write_text(json.dumps({"source": "cli"}))
    env.write_text(json.dumps({"source": "env"}))
    monkeypatch.setenv("MD_WLA_HAND_MAPPING", str(env))
    monkeypatch.setattr(thor_start, "hand_mapping_path", lambda: env)
    monkeypatch.setattr(
        thor_start, "ConfirmedIdentityMapping",
        lambda document: types.SimpleNamespace(status=document["source"]),
    )

    data, mapping, name = thor_start.observation_mapping(
        types.SimpleNamespace(hand_mapping=cli), selected_contract("revo2"))
    assert json.loads(data) == {"source": "cli"}
    assert mapping.status == "cli" and name == "md_wla_brainco_hand_mapping.json"

    data, mapping, _ = thor_start.observation_mapping(
        types.SimpleNamespace(hand_mapping=None), selected_contract("revo2"))
    assert json.loads(data) == {"source": "env"}
    assert mapping.status == "env"


def test_native_revo2_mapping_needs_no_implicit_legacy_path(monkeypatch):
    thor_start = load("md_wla_thor_start")
    monkeypatch.delenv("MD_WLA_HAND_MAPPING", raising=False)
    monkeypatch.setattr(
        thor_start, "hand_mapping_path",
        lambda: pytest.fail("native Revo2 must not resolve the historical mapping"),
    )
    data, mapping, name = thor_start.observation_mapping(
        types.SimpleNamespace(hand_mapping=None), selected_contract("revo2"))
    assert json.loads(data)["schema"] == "md_wla.revo2.native_observation.v1"
    assert mapping.status == "sdk_normalized_identity"
    assert name == "revo2_native_observation.json"


def test_explicit_missing_or_malformed_mapping_fails_instead_of_native_fallback(tmp_path):
    thor_start = load("md_wla_thor_start")
    missing = tmp_path / "missing.json"
    with pytest.raises(FileNotFoundError):
        thor_start.observation_mapping(
            types.SimpleNamespace(hand_mapping=missing), selected_contract("revo2"))
    malformed = tmp_path / "bad.json"
    malformed.write_text("not-json")
    with pytest.raises(json.JSONDecodeError):
        thor_start.observation_mapping(
            types.SimpleNamespace(hand_mapping=malformed), selected_contract("revo2"))


@pytest.mark.parametrize("contents", [None, "not-json", "{}"])
def test_explicit_environment_mapping_is_not_silently_ignored(monkeypatch, tmp_path, contents):
    thor_start = load("md_wla_thor_start")
    path = tmp_path / "configured.json"
    if contents is not None:
        path.write_text(contents)
    monkeypatch.setenv("MD_WLA_HAND_MAPPING", str(path))
    error = (FileNotFoundError if contents is None else
             json.JSONDecodeError if contents == "not-json" else thor_start.BridgeError)
    with pytest.raises(error):
        thor_start.observation_mapping(types.SimpleNamespace(), selected_contract("revo2"))


def test_legacy_contract_still_uses_implicit_mapping(monkeypatch, tmp_path):
    thor_start = load("md_wla_thor_start")
    legacy = tmp_path / "legacy.json"
    legacy.write_text(json.dumps({"schema": "legacy"}))
    monkeypatch.delenv("MD_WLA_HAND_MAPPING", raising=False)
    monkeypatch.setattr(thor_start, "hand_mapping_path", lambda: legacy)
    monkeypatch.setattr(
        thor_start, "ConfirmedIdentityMapping",
        lambda document: types.SimpleNamespace(status=document["schema"]),
    )
    data, mapping, name = thor_start.observation_mapping(
        types.SimpleNamespace(hand_mapping=None), selected_contract("brainco"))
    assert data == legacy.read_bytes()
    assert mapping.status == "legacy"
    assert name == "md_wla_brainco_hand_mapping.json"


@pytest.mark.parametrize("phase", ["startup", "renewal"])
def test_native_descriptor_hash_matches_binding_and_tamper_is_rejected(phase):
    import hashlib
    import md_wla_thor.md_wla_observations as observations

    thor_start = load("md_wla_thor_start")
    calibration, _mapping, _name = thor_start.observation_mapping(
        types.SimpleNamespace(hand_mapping=None), selected_contract("revo2"))
    digest = hashlib.sha256(calibration).hexdigest()
    clock = types.SimpleNamespace(robot_boot_id="robot", offset_ns=10, uncertainty_ns=2)
    profile = {
        "observations": {"clock": {
            "mode": "mapped_source", "evidence_sha256": phase + "-evidence",
            "camera_offset_ns": -12, "body_offset_ns": -12, "hand_offset_ns": -12,
        }}
    }
    binding = {
        "schema": observations.FIXED_BINDING_SCHEMA,
        "body_transport_mode": "fixed_endpoint",
        "robot_boot_id": "robot", "thor_boot_id": "thor",
        "controller_boot_id": "controller", "camera_stream_id": "camera",
        "hand_session_id": "hands", "hand_agent_boot_id": "agent",
        "hand_clock_host": "robot", "calibration_sha256": digest,
        "clock_evidence_sha256": phase + "-evidence",
        "timestamp_policy": "host_observed_diagnostic",
    }
    assert observations.validate_binding(
        binding, profile, clock, thor_boot_id="thor", calibration_bytes=calibration) is binding
    tampered = bytearray(calibration)
    tampered[-2] ^= 1
    with pytest.raises(observations.BridgeError, match="calibration file changed"):
        observations.validate_binding(
            binding, profile, clock, thor_boot_id="thor", calibration_bytes=bytes(tampered))


def test_mocked_startup_and_renewal_keep_native_descriptor_hash_and_reject_tamper(
        monkeypatch, tmp_path):
    import hashlib
    import md_wla_thor.md_wla_observations as observations

    thor_start = load("md_wla_thor_start")
    monkeypatch.delenv("MD_WLA_HAND_MAPPING", raising=False)
    for name in ("md_wla", "md_wla.deploy", "md_wla.deploy.brainco"):
        package = types.ModuleType(name)
        package.__path__ = []
        monkeypatch.setitem(sys.modules, name, package)
    site_module = types.ModuleType("md_wla.deploy.brainco.site")
    site_module.validate_site_profile = lambda *_args, **_kwargs: None
    monkeypatch.setitem(sys.modules, site_module.__name__, site_module)
    monkeypatch.setattr(thor_start, "ROOT", tmp_path)
    boot = tmp_path / "boot_id"
    boot.write_text("11111111-1111-1111-1111-111111111111")
    monkeypatch.setattr(thor_start.probe, "BOOT_PATH", boot)
    identities = {
        "robot_boot_id": "robot", "controller_boot_id": "controller",
        "camera_stream_id": "camera", "hand_session_id": "hands",
        "hand_agent_boot_id": "agent", "body_joint_names": [f"j{i}" for i in range(29)],
    }
    monkeypatch.setattr(thor_start, "discover_sources", lambda *_args, **_kwargs: identities)
    monkeypatch.setattr(thor_start, "http_call", lambda *_args, **_kwargs: {})
    monkeypatch.setattr(thor_start, "validate_receipt", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(thor_start, "validate_binding", lambda *args, **kwargs:
                        observations.validate_binding(*args, **kwargs))

    evidence_index = {"value": 0}

    def probe_run(args):
        evidence_index["value"] += 1
        args.output.mkdir(parents=True)
        digest = ("%064x" % evidence_index["value"])
        (args.output / "clock_mapping.json").write_text(json.dumps({"evidence_sha256": digest}))
        (args.output / "evidence.json").write_text("{}")
        return 0

    monkeypatch.setattr(thor_start.probe, "run", probe_run)
    clock = types.SimpleNamespace(robot_boot_id="robot", offset_ns=10, uncertainty_ns=2,
                                  local_end_ns=10**30,
                                  require=lambda *_args, **_kwargs: None)
    monkeypatch.setattr(thor_start, "load_clock", lambda *_args, **_kwargs: clock)
    seen = []

    def continuous(_args, *, selection, refresh_clock):
        output = _args.site.parent
        initial_binding = json.loads((output / "observation_binding.json").read_text())
        initial_bytes = (output / "revo2_native_observation.json").read_bytes()
        assert initial_binding["calibration_sha256"] == hashlib.sha256(initial_bytes).hexdigest()
        new_clock, new_site, new_binding_path = refresh_clock()
        renewed_binding = json.loads(new_binding_path.read_text())
        renewed_profile = json.loads(new_site.read_text())
        assert renewed_binding["calibration_sha256"] == initial_binding["calibration_sha256"]
        assert renewed_binding["clock_evidence_sha256"] == renewed_profile["observations"]["clock"]["evidence_sha256"]
        with pytest.raises(observations.BridgeError, match="calibration file changed"):
            observations.validate_binding(
                renewed_binding, renewed_profile, new_clock,
                thor_boot_id="11111111-1111-1111-1111-111111111111",
                calibration_bytes=initial_bytes + b" ")
        seen.append(True)
        return 0

    module = types.ModuleType("md_wla_thor.md_wla_continuous_control")
    module.run = continuous
    monkeypatch.setitem(sys.modules, module.__name__, module)
    selection = types.SimpleNamespace(
        contract=types.SimpleNamespace(name="revo2"), bundle_path=tmp_path / "bundle",
        bundle_id="bundle", as_record=lambda: {"contract": "revo2"})
    args = argparse.Namespace(
        accept_host_observed_diagnostic=True, instruction="task", duration_s=0.0,
        permit_body_actuation=True, permit_hand_actuation=True, hand_state_hold_ms=0,
        observation_lease_ms=thor_start.DEFAULT_OBSERVATION_LEASE_MS, viewer=False,
        viewer_port=None, viewer_bind="127.0.0.1", robot_address="127.0.0.1",
        thor_address="127.0.0.1", robot_ssh=None, hand_command_endpoint=None,
        hand_mapping=None, gr00t_policy_host=None, gr00t_policy_port=5550,
        enable_at_measured_hold=False, viewer_assets=None, rtc=False,
    )
    assert thor_start.run(args, selection=selection) == 0
    assert seen == [True]


@pytest.mark.parametrize("body,hands,expected", [
    (False, True, "SHADOW"),
    (True, False, "body_only"),
    (True, True, "body_and_hands"),
])
def test_launcher_report_modes(monkeypatch, tmp_path, body, hands, expected):
    thor_start = load("md_wla_thor_start")
    monkeypatch.delenv("MD_WLA_HAND_MAPPING", raising=False)
    monkeypatch.setattr(thor_start, "ROOT", tmp_path)
    selection = types.SimpleNamespace(
        contract=types.SimpleNamespace(name="revo2"), bundle_id="bundle",
        as_record=lambda: {"contract": "revo2"})
    monkeypatch.setattr(thor_start, "load_selection", lambda _path: selection)
    monkeypatch.setattr(thor_start, "hand_mapping_path",
                        lambda: pytest.fail("implicit legacy mapping accessed"))
    def receipt_tripwire(*_args, **_kwargs):
        raise RuntimeError("receipt tripwire")
    monkeypatch.setattr(thor_start, "http_call", receipt_tripwire)
    argv = ["--bundle", str(tmp_path / "bundle"), "--instruction", "task",
            "--accept-host-observed-diagnostic", "--robot-address", "127.0.0.1",
            "--thor-address", "127.0.0.1"]
    if body:
        argv.append("--permit-body-actuation")
    if not hands:
        argv.append("--no-permit-hand-actuation")
    assert thor_start.main(argv) == 1
    report = json.loads(next((tmp_path / "experiments").glob("*/launcher_report.json")).read_text())
    assert report["mode"] == expected
    assert report["hand_mapping_status"] == "sdk_normalized_identity"
    assert report["error"] == "RuntimeError: receipt tripwire"


def test_thor_site_moves_all_wires_and_explicit_flags_override(monkeypatch, tmp_path):
    import json
    import md_wla_common.md_wla_site as md_wla_site
    thor_start = load("md_wla_thor_start")
    monkeypatch.setattr(md_wla_site, "ROOT", tmp_path)
    (tmp_path / "deploy").mkdir()
    config = tmp_path / "deploy/site.json"
    config.write_text(json.dumps({"robot_address": "192.168.123.164", "thor_address": "192.168.123.222"}))
    args = types.SimpleNamespace(robot_address=None, thor_address=None, hand_command_endpoint=None)
    thor_start.resolve_data_addresses(args)
    assert all("192.168.123.164" in endpoint for endpoint, topic in thor_start.sources(args.robot_address).values())
    assert thor_start.resolve_hand_command_endpoint(args) == "tcp://192.168.123.222:5560"
    args.robot_address, args.thor_address = "10.42.0.2", "10.42.0.1"
    thor_start.resolve_data_addresses(args)
    assert args.robot_address == "10.42.0.2" and args.thor_address == "10.42.0.1"
    config.write_text(json.dumps({"robot_address": "robot.local"}))
    args.robot_address = None
    with pytest.raises(ValueError):
        thor_start.resolve_data_addresses(args)


def test_gr00t_startup_needs_no_bundle_or_config(monkeypatch, tmp_path):
    thor_start = load("md_wla_thor_start")
    monkeypatch.setattr(thor_start, "ROOT", tmp_path)
    monkeypatch.setattr(
        thor_start,
        "load_selection",
        lambda *_args, **_kwargs: pytest.fail("legacy load_selection called for GR00T"),
    )
    monkeypatch.setattr(
        thor_start,
        "discover_sources",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("network tripwire")),
    )
    args = argparse.Namespace(
        accept_host_observed_diagnostic=True, instruction="task", duration_s=0.0,
        permit_body_actuation=True, permit_hand_actuation=True, hand_state_hold_ms=0,
        observation_lease_ms=thor_start.DEFAULT_OBSERVATION_LEASE_MS, viewer=False,
        viewer_port=None, viewer_bind="0.0.0.0", robot_address="127.0.0.1",
        thor_address="127.0.0.1", robot_ssh=None, hand_command_endpoint=None,
        hand_mapping=None,
        gr00t_policy_host="127.0.0.1", gr00t_policy_port=5550,
        enable_at_measured_hold=False,
        viewer_assets=None,
    )
    assert thor_start.run(args) == 1
    report_path = next((tmp_path / "experiments").glob("*/launcher_report.json"))
    report = json.loads(report_path.read_text())
    assert "gr00t_observation_config" not in report
    assert "model_selection" not in report and "bundle_id" not in report
    assert report["error"] == "RuntimeError: network tripwire"


def test_gr00t_parser_and_launcher_need_no_observation_config(monkeypatch):
    thor_start = load("md_wla_thor_start")
    captured = {}
    monkeypatch.setattr(thor_start, "run", lambda args, **_kwargs: captured.update(vars(args)) or 0)
    common = ["--instruction", "task", "--accept-host-observed-diagnostic"]
    assert thor_start.main(common + ["--bundle", "/legacy/bundle"]) == 0
    assert captured["bundle"] == Path("/legacy/bundle")
    captured.clear()
    assert thor_start.main(common + ["--gr00t-policy-host", "127.0.0.1"]) == 0
    assert captured["bundle"] is None
    assert "gr00t_observation_config" not in captured
    with pytest.raises(SystemExit):
        thor_start.main(common)

    launcher = (ROOT / "entrypoints" / "thor" / "gr00t_thor_live.sh").read_text()
    assert "GR00T_OBSERVATION_CONFIG" not in launcher
    assert "--gr00t-observation-config" not in launcher
    assert "MD_WLA_BUNDLE" not in launcher and "--bundle" not in launcher


def test_gr00t_profile_reuses_discovered_body_order(tmp_path):
    from types import SimpleNamespace

    thor_start = load("md_wla_thor_start")
    joints = [f"joint_{index}" for index in range(29)]
    profile = thor_start.site_profile(
        "task", tmp_path / "mapping.json", {"body_joint_names": joints},
        SimpleNamespace(offset_ns=0, uncertainty_ns=1), "clock-hash",
    )
    assert profile["observations"]["camera_key"] == "ego_view"
    assert profile["observations"]["body_joint_names"] == joints
    assert "bundle" not in profile and "observation_config" not in profile


@pytest.mark.skipif(importlib.util.find_spec("md_wla") is None,
                    reason="optional installed md_wla runtime is unavailable")
def test_gr00t_source_reuses_live_sensors_without_model_config(monkeypatch, tmp_path):
    from md_wla.deploy.brainco import live, site
    import md_wla_observations

    runtime = load("md_wla_stream_runtime")
    thor_start = load("md_wla_thor_start")
    profile = thor_start.site_profile(
        "task", ROOT / "deploy" / "md_wla_brainco_hand_mapping.json",
        {"body_joint_names": [f"joint_{i}" for i in range(29)]},
        types.SimpleNamespace(offset_ns=0, uncertainty_ns=1), "clock-hash",
    )
    path = tmp_path / "site.json"
    path.write_text(json.dumps(profile))
    subscribers = []

    class FakeSubscriber:
        def __init__(self, endpoint, *, topic):
            self.endpoint, self.topic, self.closed = endpoint, topic, False
            subscribers.append(self)

        def close(self):
            self.closed = True

    monkeypatch.setattr(live, "Subscriber", FakeSubscriber)
    monkeypatch.setattr(md_wla_observations, "validate_binding", lambda *a, **k: None)
    monkeypatch.setattr(md_wla_observations, "accepted_hand_sessions", lambda *a: set())
    monkeypatch.setattr(site, "validate_site_profile", lambda *a, **k: pytest.fail("legacy site validator"))
    source = runtime.ShadowSource(path, gr00t=True, observation_binding={}, clock=object())
    try:
        assert isinstance(source.sensors, live.LiveSensors)
        assert source.sensors.config["camera_key"] == "ego_view"
        assert source.selection is None
        assert [s.topic for s in subscribers] == [b"", b"g1_debug", b"", b"sonic_body_control"]
    finally:
        source.close()
    assert all(s.closed for s in subscribers)
