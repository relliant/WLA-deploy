#!/usr/bin/env python3
"""Stage a reviewed Revo2 controller-ID removal without touching the source tree.

The input is an installed/runtime ``revo2_control`` package.  The output receives
only the four affected modules, preserving every unrelated byte in each host's
variant.  Refuse partial or already-divergent inputs instead of guessing.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path


FILES = (
    "sonic_contract.py",
    "sonic_agent_state.py",
    "sonic_physical_agent.py",
    "sonic_glove_source.py",
)


class TransformError(RuntimeError):
    pass


def replace_count(text: str, old: str, new: str, label: str, expected: int = 1) -> str:
    count = text.count(old)
    if count != expected:
        raise TransformError(f"{label}: expected {expected} match(es), found {count}")
    return text.replace(old, new, expected)


def replace_once(text: str, old: str, new: str, label: str) -> str:
    return replace_count(text, old, new, label)


def transform_contract(text: str) -> str:
    text = replace_once(text, "class CommandPacket:\n    session_id: str\n    controller_id: str\n",
                        "class CommandPacket:\n    session_id: str\n", "CommandPacket.controller_id")
    text = replace_once(text, "class TopologyCommandPacket:\n    session_id: str\n    controller_id: str\n",
                        "class TopologyCommandPacket:\n    session_id: str\n", "TopologyCommandPacket.controller_id")
    text = replace_once(text, '"schema", "session_id", "controller_id", "seq", "control_frame_index",',
                        '"schema", "session_id", "seq", "control_frame_index",', "command wire key")
    return replace_once(text,
                        '        controller_id=_string(obj["controller_id"], "command.controller_id"),\n',
                        "", "command parser field")


def transform_state(text: str) -> str:
    text = replace_once(text, "    expected_controller_id: str | None = None\n", "",
                        "receiver expected_controller_id")
    text = replace_once(text, '        for name in ("expected_controller_id", "expected_source"):\n',
                        '        for name in ("expected_source",):\n', "receiver option validation")
    text = replace_once(text, '        self.controller_id = "none"\n', "", "receiver state field")
    gate = '''        if (
            self.expected_controller_id is not None
            and checked.controller_id != self.expected_controller_id
        ):
            raise ContractError(
                "command.controller_id does not match the configured controller"
            )
'''
    text = replace_once(text, gate, "", "receiver controller gate")
    return replace_once(text, "        self.controller_id = packet.controller_id\n", "",
                        "receiver controller assignment")


def transform_agent(text: str) -> str:
    text = replace_once(text, "    controller_id: str\n", "", "agent config field")
    text = replace_once(text, '''        controller_id = _nonempty(self.controller_id, "controller_id")
        if not _SAFE_ID.fullmatch(controller_id):
            raise ValueError("controller_id contains unsafe characters")
''', "", "agent config validation")
    text = replace_count(text, "            expected_controller_id=config.controller_id,\n", "",
                         "agent receiver gate wiring", expected=2)
    text = replace_once(text, '            "controller_id": self.config.controller_id,\n', "",
                        "agent ready field")
    text = replace_once(text, '    parser.add_argument("--controller-id")\n', "", "agent CLI")
    text = replace_once(text, '            "controller_id",\n', "", "agent required CLI")
    text = replace_once(text, "        controller_id=args.controller_id,\n", "", "agent config wiring")

    text = replace_once(text, "    checkout_root: str\n    expected_checkout_commit: str\n", "",
                        "checkout environment fields")
    text = replace_count(text, '''            "checkout_root",
            "expected_checkout_commit",
''', "", "checkout environment and required CLI", expected=2)
    text = replace_once(text, '''        if not re.fullmatch(r"[0-9a-f]{40}", self.expected_checkout_commit):
            raise ValueError("expected_checkout_commit must be a full lowercase SHA")
''', "", "checkout SHA validation")
    text = replace_once(text, '        for name in ("checkout_root", "run_dir", "tactile_wal_dir"):\n',
                        '        for name in ("run_dir", "tactile_wal_dir"):\n', "checkout absolute paths")
    start = text.find("def _verify_checkout(root: str, expected_commit: str) -> str:\n")
    end = text.find("\ndef _endpoint_port(", start)
    if start < 0 or end < 0:
        raise TransformError("checkout verifier: expected one complete function")
    text = text[:start] + text[end + 1:]
    text = replace_once(text, '''    checkout_commit = _verify_checkout(
        environment.checkout_root, environment.expected_checkout_commit
    )
''', "", "checkout verifier call")
    text = replace_once(text, "        checkout_commit=checkout_commit,\n", "", "checkout receipt value")
    text = replace_once(text, "    checkout_commit: str = \"\"\n", "", "checkout result field")
    text = replace_once(text, '''            "checkout_commit": self.checkout_commit,
            "checkout_clean": True,
''', "", "checkout preflight claims")
    text = replace_once(text, '    parser.add_argument("--checkout-root")\n    parser.add_argument("--expected-checkout-commit")\n',
                        "", "checkout CLI")
    return replace_once(text, '''        checkout_root=args.checkout_root,
        expected_checkout_commit=args.expected_checkout_commit,
''', "", "checkout environment wiring")


def transform_glove(text: str) -> str:
    text = replace_once(text,
                        '        self, *, session_id: Optional[str] = None, controller_id: str = "virdyn-dual",\n',
                        '        self, *, session_id: Optional[str] = None,\n', "glove constructor")
    text = replace_once(text, "        self.controller_id = controller_id\n", "", "glove state field")
    text = replace_once(text, '            "controller_id": self.controller_id,\n', "", "glove wire field")
    text = replace_once(text, "        controller_id=args.controller_id,\n", "", "glove config wiring")
    return replace_once(text, '    parser.add_argument("--controller-id", default="virdyn-dual")\n',
                        "", "glove CLI")


TRANSFORMS = {
    "sonic_contract.py": transform_contract,
    "sonic_agent_state.py": transform_state,
    "sonic_physical_agent.py": transform_agent,
    "sonic_glove_source.py": transform_glove,
}


def stage(source: Path, output: Path) -> dict:
    source = source.expanduser().resolve(strict=True)
    output = output.expanduser().resolve()
    if output.exists() or output.is_symlink():
        raise TransformError("output must not already exist")
    output.mkdir(parents=True)
    receipt = {"schema": "md_wla.revo2_controller_id_removal.v1", "files": {}}
    for name in FILES:
        src = source / name
        if not src.is_file():
            raise TransformError(f"missing source module: {src}")
        before = src.read_bytes()
        after = TRANSFORMS[name](before.decode("utf-8")).encode("utf-8")
        if b"controller_id" in after or b"controller-id" in after:
            raise TransformError(f"{name}: controller ID residue remains")
        dst = output / name
        dst.write_bytes(after)
        receipt["files"][name] = {
            "source_sha256": hashlib.sha256(before).hexdigest(),
            "output_sha256": hashlib.sha256(after).hexdigest(),
        }
    (output / "receipt.json").write_text(json.dumps(receipt, indent=2, sort_keys=True) + "\n")
    return receipt


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    print(json.dumps(stage(args.source, args.output), indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
