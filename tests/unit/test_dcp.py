"""Tiny hand-encoded DCP metadata; never imports torch or touches real weights."""
import builtins
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import pickle
import struct

import pytest

from md_wla_deploy import dcp


@dataclass(eq=False)
class Record:
    name: str
    state: object


@dataclass(eq=False)
class Call:
    module: str
    name: str
    args: tuple


@dataclass(eq=False)
class Global:
    module: str
    name: str


def encode(value):
    """Encode an intentionally small protocol-2 subset without running globals."""
    if value is None:
        return b"N"
    if type(value) is bool:
        return b"\x88" if value else b"\x89"
    if type(value) is int:
        return b"J" + struct.pack("<i", value)
    if type(value) is str:
        data = value.encode("utf8")
        return b"X" + struct.pack("<I", len(data)) + data
    if type(value) is tuple:
        return b"(" + b"".join(encode(x) for x in value) + b"t"
    if type(value) is list:
        return b"](" + b"".join(encode(x) for x in value) + b"e"
    if type(value) is dict:
        return b"}(" + b"".join(encode(k) + encode(v) for k, v in value.items()) + b"u"
    if isinstance(value, Global):
        return f"c{value.module}\n{value.name}\n".encode()
    if isinstance(value, Record):
        module = "torch.distributed.checkpoint.filesystem" if value.name == "_StorageInfo" else "torch.distributed.checkpoint.metadata"
        return (f"c{module}\n{value.name}\n".encode() + b")\x81" + encode(value.state) + b"b")
    if isinstance(value, Call):
        return f"c{value.module}\n{value.name}\n".encode() + encode(value.args) + b"R"
    raise AssertionError(type(value))


def metadata_bytes(metadata):
    return b"\x80\x02" + encode(metadata) + b"."


def write_json(path, value):
    path.write_text(json.dumps(value), encoding="utf8")


@pytest.fixture
def checkpoint(tmp_path):
    root = tmp_path / "step-55000"
    (root / "assets/processor").mkdir(parents=True)
    assets = sorted(dcp._JSON_ASSETS | dcp._PROCESSOR_ASSETS)
    for name in assets:
        (root / name).write_text("{}" if name.endswith(".json") else "template", encoding="utf8")
    rng = [f"rng-rank-{i}.json" for i in range(32)]
    for name in rng:
        write_json(root / name, {"rank": int(name.split("-")[2].split(".")[0])})
    declaration = {"format_version": 1, "components": sorted(dcp._COMPONENTS),
                   "metadata": {"global_step": 55000}, "saved_world_size": 32,
                   "rng_files": rng, "asset_files": assets}
    write_json(root / "checkpoint.json", declaration)
    (root / "_SUCCESS").write_bytes(b"step=55000\n")
    states, storage = {}, {}
    for i, component in enumerate(sorted(dcp._COMPONENTS)):
        path = f"__{i}_0.distcp"
        (root / path).write_bytes(b"tinydata")
        offset = None
        if component == "model":
            offset = Call("torch", "Size", ([0],))
            properties = Record("TensorProperties", (
                Global("torch", "bfloat16"),
                Call("torch.serialization", "_get_layout", ("torch.strided",)),
                False, Call("torch.distributed.checkpoint.metadata", "_MEM_FORMAT_ENCODING", (0,)), False))
            states[component] = Record("TensorStorageMetadata", {
                "properties": properties, "size": Call("torch", "Size", ([2],)),
                "chunks": [Record("ChunkStorageMetadata", {"offsets": offset, "sizes": Call("torch", "Size", ([2],))})]})
        else:
            states[component] = Record("BytesStorageMetadata", {})
        storage[Record("MetadataIndex", {"fqn": component, "offset": offset, "index": None})] = Record(
            "_StorageInfo", {"relative_path": path, "offset": 0, "length": 8})
    metadata = Record("Metadata", {"state_dict_metadata": states, "storage_data": storage,
        "planner_data": {name: (name,) for name in states},
        "storage_meta": Record("StorageMeta", {"checkpoint_id": Call("pathlib", "PosixPath", ("/", "training", "step-55000")),
                                               "save_id": "synthetic", "load_id": None})})
    (root / ".metadata").write_bytes(metadata_bytes(metadata))
    return root, declaration, metadata


def blocked(root, **kwargs):
    report = dcp.verify_checkpoint(root, **kwargs)
    assert report["passed"] is False, report
    assert report["status"] == "blocked"
    assert report["all_referenced_shards_verified"] is False
    assert report["full_hashes"] is False
    assert report["source_provenance_verified"] is False
    return report


def test_full_hashes_all_references_assets_rng(checkpoint):
    root, declaration, metadata = checkpoint
    report = dcp.verify_checkpoint(root, expected_step=55000)
    assert report["passed"], report
    assert report["all_referenced_shards_verified"] and report["full_hashes"]
    assert report["artifact_integrity"] == "full_hashes"
    assert report["referenced_shard_count"] == 5
    assert report["referenced_shard_bytes"] == 40
    assert len(report["references"]) == 5
    assert len(report["files"]) == len(declaration["asset_files"]) + 32 + 3
    assert all(x["sha256"] == hashlib.sha256(b"tinydata").hexdigest() for x in report["shards"].values())
    assert report["source_provenance_verified"] is False
    assert report["gpu_used"] is False and report["model_loaded"] is False
    json.dumps(report, allow_nan=False)


def test_nonhash_still_checks_every_reference(checkpoint):
    root, _, _ = checkpoint
    report = dcp.verify_checkpoint(root, hash_shards=False)
    assert report["passed"], report
    assert report["all_referenced_shards_verified"]
    assert report["artifact_integrity"] == "all_referenced_shards_verified"
    assert not report["full_hashes"] and not report["complete_content_verification"]
    assert all(x["sha256"] is None for x in report["shards"].values())


@pytest.mark.parametrize("name", ["_SUCCESS", "checkpoint.json", ".metadata", "__0_0.distcp",
                                 "rng-rank-31.json", "assets/processor/tokenizer.json",
                                 "assets/processor/chat_template.jinja", "assets/resolved_config.json"])
def test_missing_file_blocked(checkpoint, name):
    root, _, _ = checkpoint
    (root / name).unlink()
    blocked(root)


@pytest.mark.parametrize("marker", [b"step=55000", b"step=55000\r\n", b"step=45000\n", b"ok\n", b""])
def test_marker_must_be_exact(checkpoint, marker):
    root, _, _ = checkpoint
    (root / "_SUCCESS").write_bytes(marker)
    assert not blocked(root)["publication_marker_valid"]


@pytest.mark.parametrize("step", [45000, "55000", True])
def test_expected_step_must_match(checkpoint, step):
    blocked(checkpoint[0], expected_step=step)


@pytest.mark.parametrize("key,value", [("format_version", 2), ("format_version", True),
    ("components", ["model"]), ("components", sorted(dcp._COMPONENTS) + ["model"]),
    ("saved_world_size", 31), ("saved_world_size", True), ("rng_files", []),
    ("rng_files", ["rng-rank-0.json"] * 32), ("asset_files", [])])
def test_invalid_declaration(checkpoint, key, value):
    root, declaration, _ = checkpoint
    declaration[key] = value
    write_json(root / "checkpoint.json", declaration)
    blocked(root)


def test_wrong_global_step(checkpoint):
    root, declaration, _ = checkpoint
    declaration["metadata"]["global_step"] = 50000
    write_json(root / "checkpoint.json", declaration)
    assert "global_step" in blocked(root)["error"]


@pytest.mark.parametrize("path", ["../outside.distcp", "/tmp/escape.distcp", "*.distcp", "foo/../../x.distcp",
                                   "./__0_0.distcp", "foo//x.distcp", "foo\\x.distcp", "[ab].distcp"])
def test_storage_path_escape_or_glob(checkpoint, path):
    root, _, metadata = checkpoint
    next(iter(metadata.state["storage_data"].values())).state["relative_path"] = path
    (root / ".metadata").write_bytes(metadata_bytes(metadata))
    blocked(root)


@pytest.mark.parametrize("path", ["../outside.json", "assets/*.json", "/tmp/x.json", "assets/../../x.json"])
def test_asset_path_escape_or_glob(checkpoint, path):
    root, declaration, _ = checkpoint
    declaration["asset_files"].append(path)
    write_json(root / "checkpoint.json", declaration)
    blocked(root)


@pytest.mark.parametrize("offset,length", [(-1, 8), (0, 9), (7, 2), (0, 0), (False, 8), (0, True), ("0", 8)])
def test_storage_range_invalid(checkpoint, offset, length):
    root, _, metadata = checkpoint
    next(iter(metadata.state["storage_data"].values())).state.update(offset=offset, length=length)
    (root / ".metadata").write_bytes(metadata_bytes(metadata))
    blocked(root)


def test_absent_reference_is_not_full_verification(checkpoint):
    root, _, metadata = checkpoint
    metadata.state["storage_data"].pop(next(iter(metadata.state["storage_data"])))
    (root / ".metadata").write_bytes(metadata_bytes(metadata))
    blocked(root)


def test_unknown_state_metadata_blocked(checkpoint):
    root, _, metadata = checkpoint
    metadata.state["state_dict_metadata"]["model"] = Record("StorageMeta", {})
    (root / ".metadata").write_bytes(metadata_bytes(metadata))
    blocked(root)


def test_undeclared_asset_blocked(checkpoint):
    root, _, _ = checkpoint
    (root / "assets/unlisted.json").write_text("{}")
    assert "inventory" in blocked(root)["error"]


def test_declared_missing_processor_blocked(checkpoint):
    root, declaration, _ = checkpoint
    declaration["asset_files"].remove("assets/processor/tokenizer.json")
    (root / "assets/processor/tokenizer.json").unlink()
    write_json(root / "checkpoint.json", declaration)
    assert "processor" in blocked(root)["error"]


@pytest.mark.parametrize("target", ["__0_0.distcp", "assets/processor/tokenizer.json", "rng-rank-0.json"])
def test_out_of_bounds_symlink_blocked(checkpoint, target, tmp_path):
    root, _, _ = checkpoint
    outside = tmp_path / "outside"
    outside.write_bytes((root / target).read_bytes())
    (root / target).unlink()
    (root / target).symlink_to(outside)
    assert "Symlink" in blocked(root)["error"]


def test_symlink_asset_directory_blocked(checkpoint, tmp_path):
    root, _, _ = checkpoint
    outside = tmp_path / "outside-processor"
    (root / "assets/processor").rename(outside)
    (root / "assets/processor").symlink_to(outside, target_is_directory=True)
    blocked(root)


def test_malicious_reduce_does_not_run(checkpoint, tmp_path):
    root, _, _ = checkpoint
    sentinel = tmp_path / "unsafe-side-effect"
    class Evil:
        def __reduce__(self):
            return os.system, (f"touch {sentinel}",)
    (root / ".metadata").write_bytes(pickle.dumps(Evil(), protocol=4))
    report = blocked(root)
    assert "Blocked metadata GLOBAL" in report["error"]
    assert report["artifact_integrity"] == "marker_only"
    assert not report["metadata_safely_decoded"]
    assert not sentinel.exists()


def test_unknown_global_does_not_import(checkpoint, monkeypatch):
    root, _, _ = checkpoint
    original = builtins.__import__
    def guarded(name, *args, **kwargs):
        assert not name.startswith("checkpoint_attacker")
        return original(name, *args, **kwargs)
    monkeypatch.setattr(builtins, "__import__", guarded)
    (root / ".metadata").write_bytes(b"\x80\x02ccheckpoint_attacker.module\nexecute\n)R.")
    assert "Blocked metadata GLOBAL" in blocked(root)["error"]


@pytest.mark.parametrize("opcode", [b"\x82\x01", b"\x83\x01\x00", b"\x84\x01\x00\x00\x00"])
def test_extension_opcodes_blocked_before_cache(checkpoint, opcode):
    root, _, _ = checkpoint
    (root / ".metadata").write_bytes(b"\x80\x02" + opcode + b".")
    assert "Blocked metadata opcode: EXT" in blocked(root)["error"]


def test_huge_pickle_memo_blocked(checkpoint):
    root, _, _ = checkpoint
    (root / ".metadata").write_bytes(b"\x80\x02Nr" + struct.pack("<I", 2**31) + b".")
    assert "memo limit" in blocked(root)["error"]


@pytest.mark.parametrize("suffix", [b"N.", b"garbage"])
def test_metadata_trailing_data_blocked(checkpoint, suffix):
    root, _, _ = checkpoint
    with (root / ".metadata").open("ab") as handle:
        handle.write(suffix)
    assert "Trailing data" in blocked(root)["error"]


def test_changed_stat_after_hash_is_blocked(checkpoint, monkeypatch):
    root, _, _ = checkpoint
    original = dcp._Observation.read
    def changed(self, name, **kwargs):
        result = original(self, name, **kwargs)
        if name == "__0_0.distcp":
            (root / name).write_bytes(b"different-size")
        return result
    monkeypatch.setattr(dcp._Observation, "read", changed)
    assert "Changed file" in blocked(root)["error"]


def test_changed_future_shard_is_blocked(checkpoint, monkeypatch):
    root, _, _ = checkpoint
    original = dcp._Observation.read
    def changed(self, name, **kwargs):
        result = original(self, name, **kwargs)
        if name == "_SUCCESS":
            shard = root / "__4_0.distcp"
            before = shard.stat()
            shard.write_bytes(b"mutation")  # same size, explicitly changed stat
            os.utime(shard, ns=(before.st_atime_ns, before.st_mtime_ns + 2_000_000_000))
        return result
    monkeypatch.setattr(dcp._Observation, "read", changed)
    assert "Changed file" in blocked(root)["error"]


def test_added_file_during_observation_blocked(checkpoint, monkeypatch):
    root, _, _ = checkpoint
    original = dcp._Observation.read
    def changed(self, name, **kwargs):
        result = original(self, name, **kwargs)
        if name == ".metadata":
            (root / "new-training-file").write_bytes(b"changed")
        return result
    monkeypatch.setattr(dcp._Observation, "read", changed)
    assert "Changed" in blocked(root)["error"]


def test_no_torch_import_even_when_decoding(checkpoint, monkeypatch):
    original = builtins.__import__
    def guarded(name, *args, **kwargs):
        assert name != "torch" and not name.startswith("torch.")
        return original(name, *args, **kwargs)
    monkeypatch.setattr(builtins, "__import__", guarded)
    report = dcp.verify_checkpoint(checkpoint[0])
    assert report["passed"], report


def test_invalid_root_name(checkpoint):
    root, _, _ = checkpoint
    renamed = root.with_name("latest")
    root.rename(renamed)
    assert "step-N" in blocked(renamed)["error"]


def test_root_symlink_blocked(checkpoint, tmp_path):
    link_parent = tmp_path / "link-parent"
    link_parent.mkdir()
    link = link_parent / "step-55000"
    link.symlink_to(checkpoint[0], target_is_directory=True)
    assert "Symlink" in blocked(link)["error"]


def test_duplicate_json_keys_blocked(checkpoint):
    root, _, _ = checkpoint
    (root / "checkpoint.json").write_text('{"format_version":1,"format_version":1}')
    assert "Duplicate JSON" in blocked(root)["error"]


def test_nonregular_file_blocked(checkpoint):
    root, _, _ = checkpoint
    os.mkfifo(root / "training-pipe")
    assert "Non-regular" in blocked(root)["error"]


@pytest.mark.parametrize("protocol", [4, 5])
def test_framed_pickle_protocols(checkpoint, protocol):
    root, _, metadata = checkpoint
    payload = encode(metadata) + b"."
    framed = b"\x80" + bytes([protocol]) + b"\x95" + struct.pack("<Q", len(payload)) + payload
    (root / ".metadata").write_bytes(framed)
    report = dcp.verify_checkpoint(root)
    assert report["passed"], report


def test_changed_stat_during_shard_read_blocked(checkpoint, monkeypatch):
    from types import SimpleNamespace
    root, _, _ = checkpoint
    target = (root / "__0_0.distcp").stat()
    original = os.fstat
    observations = 0
    def changing_stat(fd):
        nonlocal observations
        result = original(fd)
        if result.st_ino == target.st_ino and result.st_dev == target.st_dev:
            observations += 1
            if observations == 2:  # after the read, rather than before opening
                values = {name: getattr(result, name) for name in (
                    "st_dev", "st_ino", "st_mode", "st_size", "st_mtime_ns", "st_ctime_ns")}
                values["st_mtime_ns"] += 1
                return SimpleNamespace(**values)
        return result
    monkeypatch.setattr(dcp.os, "fstat", changing_stat)
    assert "Changed file during read" in blocked(root)["error"]


def test_invalid_rng_path_declaration_blocked(checkpoint):
    root, declaration, _ = checkpoint
    declaration["rng_files"][-1] = "../rng-rank-31.json"
    write_json(root / "checkpoint.json", declaration)
    assert "relative path" in blocked(root)["error"]


def test_unknown_memory_format_enum_blocked(checkpoint):
    root, _, metadata = checkpoint
    props = metadata.state["state_dict_metadata"]["model"].state["properties"]
    props.state = (*props.state[:3], Call("torch.distributed.checkpoint.metadata", "_MEM_FORMAT_ENCODING", (99,)), False)
    (root / ".metadata").write_bytes(metadata_bytes(metadata))
    assert "memory format enum" in blocked(root)["error"]


@pytest.mark.parametrize("scope", ["metadata", "full"])
def test_cli_verify_dcp_real_fixture(checkpoint, tmp_path, capsys, scope):
    from md_wla_deploy.cli import main
    root, _, _ = checkpoint
    output = tmp_path / "receipt.json"
    assert main(["--root", str(tmp_path), "checkpoints", "verify-dcp",
                 "--checkpoint", str(root), "--expected-step", "55000",
                 "--scope", scope, "--output", str(output)]) == 0
    result = json.loads(capsys.readouterr().out)
    report = json.loads(output.read_text())
    assert result["result"]["passed"] is True
    assert report["full_hashes"] is (scope == "full")
    assert report["source_provenance_verified"] is False
    assert report["gpu_used"] is False


def test_cli_failure_persists_actual_evidence(checkpoint, tmp_path, capsys):
    from md_wla_deploy.cli import main
    root, _, _ = checkpoint
    (root / "_SUCCESS").unlink()
    output = tmp_path / "failed.json"
    assert main(["--root", str(tmp_path), "checkpoints", "verify-dcp",
                 "--checkpoint", str(root), "--expected-step", "55000",
                 "--output", str(output)]) == 4
    assert json.loads(output.read_text())["passed"] is False
    assert "DCP verification blocked" in capsys.readouterr().err


def test_cli_existing_evidence_cannot_be_overwritten(checkpoint, tmp_path):
    from md_wla_deploy.cli import main
    root, _, _ = checkpoint
    output = tmp_path / "existing.json"
    output.write_text("preserved")
    assert main(["--root", str(tmp_path), "checkpoints", "verify-dcp",
                 "--checkpoint", str(root), "--expected-step", "55000",
                 "--output", str(output)]) == 2
    assert output.read_text() == "preserved"

