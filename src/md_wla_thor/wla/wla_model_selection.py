"""Selection of the deployment bundle this host is allowed to serve.

Three training-owned contracts are supported and coexist:

* ``brainco.g1.bundle.v1`` - BrainCo psi/sonic10 Action128 with joint-space hands.
* ``g1.revo2.bundle.v1`` / ``g1.revo2.bundle.v2`` - Revo2 motion64 with twelve
  SDK-normalized hand channels; v2 additionally embeds its backbone.

The Revo2 schemas are shared by two codecs (``codec.json["name"]`` is the only
distinguisher): the native 30 Hz action layout and the 50 Hz tail-hands layout that
addresses hand slots ``107..118`` instead of ``65..77``.

This module deliberately does NOT re-validate the bundle. The installed ``md_wla``
package rehashes every asset, verifies the checkpoint against its own config and
strict-loads the weights at service start, so a second, narrower copy of those
checks here could only refuse shapes that package already accepts. What remains is
the small amount of information the client chain needs before it talks to the
service: which contract the bundle names, its wire schemas, its state width, its
chunk length and control rate, and its receipt expectations.

Imports stay on the standard library so the module runs under ``python3 -I -B``.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
from typing import Any, Mapping

DEFAULT_MODEL_URL = "http://127.0.0.1:18077"

BRAINCO_SCHEMA = "brainco.g1.bundle.v1"
REVO2_V1_SCHEMA = "g1.revo2.bundle.v1"
REVO2_V2_SCHEMA = "g1.revo2.bundle.v2"

BRAINCO_CODEC = "brainco-psi-sonic10-action128-v1"
REVO2_NATIVE_CODEC = "g1-revo2-native-action128-v1"
REVO2_TAIL12_CODEC = "g1-revo2-motion64-hands12-tail-v1"

# Prompt header the deployed checkpoint was trained with: the static part of the
# training instruction up to and including ``Task:``; the task text is appended by
# the service. ``None`` means the contract renders prompts through the installed
# collator, which is byte-identical to the native recipe.
REVO2_TAIL12_PROMPT_HEADER = (
    "Robot: Unitree G1-Revo2\n"
    "Control mode: motion_token + Revo2 dexterous hands (6 left + 6 right) at 50 Hz, "
    "76 active dims\n"
    "Task:"
)


def _require(condition, message):
    if not condition:
        raise ValueError(message)


def _json(data):
    """Decode one JSON object, rejecting duplicate keys and non-finite numbers."""
    def pairs(items):
        result = {}
        for key, value in items:
            _require(key not in result, f"Duplicate JSON key: {key}")
            result[key] = value
        return result

    def constant(value):
        raise ValueError(f"Nonfinite JSON value: {value}")

    value = json.loads(data, object_pairs_hook=pairs, parse_constant=constant)
    _require(type(value) is dict, "Bundle metadata must be a JSON object")
    return value


@dataclass(frozen=True)
class Contract:
    """Deployment-visible identity of one supported training contract.

    Only what the sender or the receipt check must know lives here; the meaning of
    ``resolved_config.json``, ``codec.json`` and ``normalization.json`` is owned by
    the installed ``md_wla`` package that loads them.
    """
    name: str
    bundle_schema: str
    codec: str
    state_field: str
    state_width: int
    observation_module: str
    hand_mapping_module: str | None
    request_schema: str
    response_schema: str
    valid_steps: int
    control_hz: int
    control_period_ns: int
    prompt_header: str | None


BRAINCO_CONTRACT = Contract(
    name="brainco",
    bundle_schema=BRAINCO_SCHEMA,
    codec=BRAINCO_CODEC,
    state_field="raw_state43",
    state_width=43,
    observation_module="md_wla.deploy.brainco.observation",
    hand_mapping_module="md_wla.deploy.brainco.hand_mapping",
    request_schema="brainco.g1.request.v1",
    response_schema="brainco.g1.response.v1",
    valid_steps=30,
    control_hz=30,
    control_period_ns=20_000_000,
    prompt_header=None,
)

REVO2_NATIVE_CONTRACT = Contract(
    name="revo2",
    bundle_schema=REVO2_V2_SCHEMA,
    codec=REVO2_NATIVE_CODEC,
    state_field="raw_state41",
    state_width=41,
    observation_module="md_wla.deploy.revo2.observation",
    # Revo2 hand values already arrive SDK-normalized; no calibration matrix.
    hand_mapping_module=None,
    request_schema="g1.revo2.request.v1",
    response_schema="g1.revo2.response.v1",
    valid_steps=30,
    control_hz=30,
    control_period_ns=20_000_000,
    prompt_header=None,
)

REVO2_TAIL12_CONTRACT = Contract(
    name="revo2",
    bundle_schema=REVO2_V2_SCHEMA,
    codec=REVO2_TAIL12_CODEC,
    state_field="raw_state41",
    state_width=41,
    observation_module="md_wla.deploy.revo2.observation",
    hand_mapping_module=None,
    request_schema="g1.revo2.request.v1",
    response_schema="g1.revo2.response.v1",
    # One second at the training rate: 50 rows of motion64 + twelve hand slots.
    valid_steps=50,
    control_hz=50,
    control_period_ns=20_000_000,
    prompt_header=REVO2_TAIL12_PROMPT_HEADER,
)

CONTRACTS = (BRAINCO_CONTRACT, REVO2_NATIVE_CONTRACT, REVO2_TAIL12_CONTRACT)
CONTRACT_BY_CODEC = {contract.codec: contract for contract in CONTRACTS}

# Every schema a codec may appear under. The v1 Revo2 schema still names an
# external backbone; both Revo2 codecs load through it unchanged.
SCHEMAS_BY_CODEC = {
    BRAINCO_CODEC: frozenset({BRAINCO_SCHEMA}),
    REVO2_NATIVE_CODEC: frozenset({REVO2_V1_SCHEMA, REVO2_V2_SCHEMA}),
    REVO2_TAIL12_CODEC: frozenset({REVO2_V1_SCHEMA, REVO2_V2_SCHEMA}),
}

# Convenience alias for callers that only know the schema, and for the schema a
# family's canonical release uses. A Revo2 caller that must distinguish the codecs
# uses ``contract_for_bundle`` instead.
CONTRACT_BY_SCHEMA = {
    BRAINCO_SCHEMA: BRAINCO_CONTRACT,
    REVO2_V1_SCHEMA: REVO2_NATIVE_CONTRACT,
    REVO2_V2_SCHEMA: REVO2_NATIVE_CONTRACT,
}


def contract_for_schema(schema):
    contract = CONTRACT_BY_SCHEMA.get(schema)
    _require(contract is not None, f"Unsupported bundle schema: {schema!r}")
    return contract


def contract_for_bundle(schema, codec_name):
    """Dispatch on ``(schema, codec.name)``; Revo2's two codecs share a schema."""
    _require(isinstance(codec_name, str) and codec_name,
             "Bundle codec must declare a name")
    contract = CONTRACT_BY_CODEC.get(codec_name)
    _require(contract is not None, f"Unsupported bundle codec: {codec_name!r}")
    _require(schema in SCHEMAS_BY_CODEC[codec_name],
             f"Bundle schema {schema!r} does not carry codec {codec_name!r}")
    return contract


def _read_asset(root: Path, name: str) -> dict | None:
    path = root / name
    return _json(path.read_bytes()) if path.is_file() else None


@dataclass(frozen=True)
class ModelSelection:
    bundle_path: Path
    bundle_id: str
    training_source: str
    contract: Contract
    _manifest_json: str
    source_dirty: bool = False

    @classmethod
    def from_bundle(cls, path):
        _require(path is not None, "An explicit bundle path is required")
        root = Path(path).expanduser().resolve(strict=True)
        _require(root.is_dir(), "Bundle path must be a directory")
        manifest_path = root / "bundle.json"
        _require(manifest_path.is_file(), "Bundle lacks bundle.json")
        payload = manifest_path.read_bytes()
        manifest = _json(payload)
        codec = _read_asset(root, "codec.json")
        _require(codec is not None, "Bundle lacks codec.json")
        contract = contract_for_bundle(manifest.get("schema"), codec.get("name"))
        training_source = manifest.get("training_source")
        _require(isinstance(training_source, str) and training_source,
                 "Bundle manifest names no training source")
        # The architecture switches travel with the bundle; the launcher applies
        # them verbatim, so this only checks they can be applied at all.
        environment = manifest.get("architecture_environment")
        _require(isinstance(environment, dict) and bool(environment)
                 and all(isinstance(key, str) and key and isinstance(value, str) and value
                         for key, value in environment.items()),
                 "Bundle must declare its architecture environment")
        revisions = _read_asset(root, "revisions.json") or {}
        return cls(root, hashlib.sha256(payload).hexdigest(), training_source, contract,
                   json.dumps(manifest, sort_keys=True, allow_nan=False),
                   revisions.get("source_dirty") is not False)

    @property
    def manifest(self):
        return json.loads(self._manifest_json)

    def observation_module(self):
        """Import the selected contract's installed observation helpers."""
        from importlib import import_module
        return import_module(self.contract.observation_module)

    @property
    def expected_receipt(self) -> Mapping[str, Any]:
        """Only the behavioural contract is cross-checked, not the model identity.

        The service receipt used to be compared on ``bundle_id`` and
        ``training_source`` as well. That refused every run whose sender bundle did
        not name the exact release the service happens to be serving, which broke
        ordinary operation whenever the service was switched without editing the
        sender's default. Identity is therefore not enforced here; the operator is
        responsible for pointing the sender at the served release
        (``MD_WLA_BUNDLE``). What is still enforced is everything that makes a
        response interpretable: sampler, noise dtype and the no-robot-command
        guarantees, plus the served codec for Revo2.
        """
        receipt = {"belief": "baseline", "sampling_steps": 4, "noise_dtype": "float32",
                   "mode": "no_robot", "robot_command_sockets": 0}
        if self.contract.name == "revo2":
            receipt.update(contract=self.contract.codec, hand_units="sdk_normalized_0_to_1")
        return receipt

    def validate_receipt(self, receipt):
        _require(type(receipt) is dict, "Model receipt must be an object")
        for key, expected in self.expected_receipt.items():
            _require(type(receipt.get(key)) is type(expected) and receipt[key] == expected,
                     f"Model receipt differs from selected model: {key}")

    def as_record(self):
        return {"bundle": str(self.bundle_path), "bundle_id": self.bundle_id,
                "training_source": self.training_source,
                "backbone_revision": self.manifest["backbone_revision"],
                "sampler": self.manifest["sampler"],
                "contract": self.contract.name, "codec": self.contract.codec,
                "valid_steps": self.contract.valid_steps,
                "control_hz": self.contract.control_hz,
                "source_dirty": self.source_dirty,
                "architecture_environment": self.manifest["architecture_environment"],
                "source_verification": "declared_by_bundle; not an independent training-source verification"}


def load_selection(path):
    return ModelSelection.from_bundle(path)
