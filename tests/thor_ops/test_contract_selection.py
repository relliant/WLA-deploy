"""Local-only fixtures for the deployment contracts this repository accepts.

Stdlib only, no host, no bundle weights and no installed md_wla package: these tests
pin the contract table, the ``(schema, codec.name)`` dispatch, the receipt the service
must answer with, and how a bundle manifest is read. They deliberately say nothing
about ``resolved_config`` or ``normalization`` contents - the installed ``md_wla``
package owns those and revalidates them when it loads the bundle.
"""
import copy
import json
from pathlib import Path
import subprocess
import sys

import pytest

import importlib.util

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "src/md_wla_thor/wla/wla_model_selection.py"
sys.path[:0] = [str(ROOT / "src"), str(SCRIPT.parent)]
spec = importlib.util.spec_from_file_location("wla_model_selection", SCRIPT)
selection = importlib.util.module_from_spec(spec)
# dataclasses on Python 3.14 resolves annotations through sys.modules.
sys.modules["wla_model_selection"] = selection
spec.loader.exec_module(selection)

CONTRACTS = selection.CONTRACTS
CONTRACT_BY_CODEC = selection.CONTRACT_BY_CODEC

NATIVE = selection.REVO2_NATIVE_CODEC
TAIL12 = selection.REVO2_TAIL12_CODEC
BRAINCO = selection.BRAINCO_CODEC

ARCHITECTURE_ENVIRONMENT = {
    "MD_WLA_DIAGNOSTIC_BLOCK0_QK_NORM_BLEND": "1.0",
    "MD_WLA_DIAGNOSTIC_ACTION_EXPERT_MASK": "1",
}


def write_bundle(root, *, schema="g1.revo2.bundle.v2", codec=NATIVE,
                 architecture_environment=ARCHITECTURE_ENVIRONMENT, training_source="b" * 40):
    root.mkdir(parents=True, exist_ok=True)
    manifest = {
        "schema": schema,
        "adapter_source": "a" * 40,
        "adapter_dirty": False,
        "training_source": training_source,
        "backbone_revision": "c" * 40,
        "architecture_environment": architecture_environment,
        "sampler": {"name": "flow", "steps": 4},
        "files": {},
    }
    (root / "bundle.json").write_text(json.dumps(manifest))
    (root / "codec.json").write_text(json.dumps({"name": codec}))
    return root


def test_the_three_contracts_are_registered_under_their_own_names():
    assert [contract.name for contract in CONTRACTS] == ["brainco", "revo2", "revo2"]
    assert set(CONTRACT_BY_CODEC) == {BRAINCO, NATIVE, TAIL12}
    assert selection.BRAINCO_CONTRACT.state_field == "raw_state43"
    assert selection.REVO2_NATIVE_CONTRACT.state_field == "raw_state41"
    assert selection.REVO2_TAIL12_CONTRACT.state_field == "raw_state41"
    assert selection.BRAINCO_CONTRACT.hand_mapping_module == "md_wla.deploy.brainco.hand_mapping"
    assert selection.REVO2_NATIVE_CONTRACT.hand_mapping_module is None
    assert selection.REVO2_TAIL12_CONTRACT.hand_mapping_module is None
    assert (selection.REVO2_NATIVE_CONTRACT.request_schema
            == selection.REVO2_TAIL12_CONTRACT.request_schema == "g1.revo2.request.v1")
    assert (selection.REVO2_NATIVE_CONTRACT.response_schema
            == selection.REVO2_TAIL12_CONTRACT.response_schema == "g1.revo2.response.v1")


def test_revo2_codecs_declare_their_own_horizon_and_rate():
    assert (selection.REVO2_NATIVE_CONTRACT.valid_steps,
            selection.REVO2_NATIVE_CONTRACT.control_hz) == (30, 30)
    assert (selection.REVO2_TAIL12_CONTRACT.valid_steps,
            selection.REVO2_TAIL12_CONTRACT.control_hz) == (50, 50)
    assert selection.REVO2_TAIL12_CONTRACT.prompt_header.endswith("Task:")
    assert "50 Hz" in selection.REVO2_TAIL12_CONTRACT.prompt_header
    assert selection.REVO2_NATIVE_CONTRACT.prompt_header is None
    assert selection.BRAINCO_CONTRACT.prompt_header is None


@pytest.mark.parametrize("schema", ["g1.revo2.bundle.v1", "g1.revo2.bundle.v2"])
@pytest.mark.parametrize("codec", [NATIVE, TAIL12])
def test_both_revo2_codecs_dispatch_under_both_revo2_schemas(schema, codec):
    assert selection.contract_for_bundle(schema, codec) is CONTRACT_BY_CODEC[codec]


def test_brainco_dispatch_is_limited_to_its_own_schema():
    assert selection.contract_for_bundle(
        "brainco.g1.bundle.v1", BRAINCO) is selection.BRAINCO_CONTRACT
    with pytest.raises(ValueError, match="does not carry codec"):
        selection.contract_for_bundle("g1.revo2.bundle.v2", BRAINCO)
    with pytest.raises(ValueError, match="does not carry codec"):
        selection.contract_for_bundle("brainco.g1.bundle.v1", NATIVE)


def test_unknown_schema_or_codec_is_refused():
    with pytest.raises(ValueError, match="Unsupported bundle codec"):
        selection.contract_for_bundle("g1.revo2.bundle.v2", "not-a-codec")
    with pytest.raises(ValueError, match="Unsupported bundle schema"):
        selection.contract_for_schema("unknown.bundle.v1")


def test_selection_reads_the_declared_architecture_environment_verbatim(tmp_path):
    root = write_bundle(tmp_path / "bundle", codec=TAIL12)
    selected = selection.load_selection(root)
    assert selected.contract is selection.REVO2_TAIL12_CONTRACT
    assert selected.manifest["architecture_environment"] == ARCHITECTURE_ENVIRONMENT
    record = selected.as_record()
    assert record["codec"] == TAIL12
    assert record["valid_steps"] == 50
    assert record["control_hz"] == 50
    assert record["architecture_environment"] == ARCHITECTURE_ENVIRONMENT
    assert record["bundle_id"] == selection.hashlib.sha256(
        (root / "bundle.json").read_bytes()).hexdigest()


def test_a_bundle_must_declare_a_nonempty_string_environment(tmp_path):
    for index, environment in enumerate(({}, {"KEY": ""}, {"KEY": 1.0})):
        root = write_bundle(tmp_path / ("bundle-%d" % index),
                            architecture_environment=environment)
        with pytest.raises(ValueError, match="architecture environment"):
            selection.load_selection(root)


def test_a_bundle_must_name_its_training_source(tmp_path):
    root = write_bundle(tmp_path / "bundle")
    manifest = json.loads((root / "bundle.json").read_text())
    manifest["training_source"] = ""
    (root / "bundle.json").write_text(json.dumps(manifest))
    with pytest.raises(ValueError, match="training source"):
        selection.load_selection(root)


def test_dirty_source_is_reported_not_refused(tmp_path):
    root = write_bundle(tmp_path / "bundle")
    (root / "revisions.json").write_text(json.dumps({"source_dirty": True}))
    selected = selection.load_selection(root)
    assert selected.source_dirty is True
    assert selected.as_record()["source_dirty"] is True


def test_receipt_expectations_differ_only_by_family():
    revo2 = selection.REVO2_TAIL12_CONTRACT
    expected = selection.ModelSelection(
        Path("/bundle"), "0" * 64, "b" * 40, revo2, "{}").expected_receipt
    assert expected["belief"] == "baseline"
    assert expected["mode"] == "no_robot"
    assert expected["robot_command_sockets"] == 0
    assert expected["contract"] == TAIL12
    assert expected["hand_units"] == "sdk_normalized_0_to_1"
    brainco = selection.ModelSelection(
        Path("/bundle"), "0" * 64, "b" * 40, selection.BRAINCO_CONTRACT, "{}").expected_receipt
    assert "contract" not in brainco and "hand_units" not in brainco


def test_receipt_must_report_the_served_codec(tmp_path):
    selected = selection.load_selection(write_bundle(tmp_path / "bundle", codec=TAIL12))
    good = dict(selected.expected_receipt)
    selected.validate_receipt(good)
    for key, value in (("contract", NATIVE), ("mode", "robot"), ("sampling_steps", 4.0)):
        tampered = copy.deepcopy(good)
        tampered[key] = value
        with pytest.raises(ValueError, match=key):
            selected.validate_receipt(tampered)


def test_selection_module_stays_standard_library_only():
    sources = SCRIPT.read_text()
    for forbidden in ("import torch", "import numpy", "import requests", "import zmq"):
        assert forbidden not in sources
    proc = subprocess.run([sys.executable, "-I", "-B", str(SCRIPT)], capture_output=True, text=True)
    assert proc.returncode == 0
