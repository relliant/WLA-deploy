"""Read-only, stdlib-only verification of a published format-v1 DCP checkpoint.

No tensors or RNG states are deserialized. The metadata pickle is decoded only
with an explicit whitelist of inert constructors; unknown globals are blocked.
Hashes describe the observed bytes, NOT authenticated training-source provenance.
Failures are returned as ``passed=False, status='blocked'``; no unsafe fallback.
The caller must select a fixed step, rather than following the training writer.
"""
from __future__ import annotations

import hashlib
import io
import json
import os
from pathlib import Path
import pickle
import pickletools
import re
import stat
from datetime import datetime, timezone

_COMPONENTS = {"model", "optimizer", "scheduler", "sampler", "train_state"}
_JSON_ASSETS = {f"assets/{name}.json" for name in (
    "resolved_config", "revisions", "codec", "normalization", "fingerprints")}
_PROCESSOR_ASSETS = {f"assets/processor/{name}" for name in (
    "chat_template.jinja", "processor_config.json", "tokenizer.json", "tokenizer_config.json")}
_SMALL_LIMIT = 64 * 1024 * 1024
# Job61877 step55000 has 6,507,197 opcodes in 20,011,661 bytes.
# Keep bounded decoding, allowing the observed 32-rank AdamW metadata without
# changing the GLOBAL whitelist or permitting unrestricted deserialization.
_PICKLE_OPERATION_LIMIT = 8_000_000
_PICKLE_MEMO_LIMIT = 2_000_000


class DCPVerificationError(ValueError):
    """An incomplete, unsupported, unsafe, or concurrently modified checkpoint."""


def _require(value, message):
    if not value:
        raise DCPVerificationError(message)


class _Proxy:
    """Inert metadata object; never imports or calls the original torch class."""
    def __new__(cls, *args, **kwargs):
        _require(not args and not kwargs, "Unsupported metadata constructor arguments")
        return object.__new__(cls)

    def __setstate__(self, state):
        _require(type(state) is dict, "Unsupported metadata object state")
        _require(all(type(k) is str and not k.startswith("_") for k in state),
                 "Unsafe metadata attribute")
        self.__dict__.update(state)


class _TensorProperties(_Proxy):
    def __setstate__(self, state):
        # PyTorch 2.x uses a five-element custom state with a memory-format
        # enum, mapped to an inert token instead of a torch.memory_format object.
        if type(state) is tuple and len(state) == 5:
            dtype, layout, requires_grad, memory_format, pin_memory = state
            _require(type(requires_grad) is bool and type(pin_memory) is bool
                     and isinstance(memory_format, _Token)
                     and memory_format.name in {"memory_format_0", "memory_format_1", "memory_format_2"},
                     "Unsupported TensorProperties tuple")
            state = dict(dtype=dtype, layout=layout, requires_grad=requires_grad,
                         memory_format=memory_format, pin_memory=pin_memory)
        super().__setstate__(state)


# Local classes have identity hashing, so malicious metadata cannot invoke torch
# hashing/equality methods while constructing storage_data's MetadataIndex keys.
_PROXY_TYPES = {name: type(name, (_Proxy,), {}) for name in (
    "Metadata", "MetadataIndex", "TensorStorageMetadata", "BytesStorageMetadata",
    "ChunkStorageMetadata", "StorageMeta", "_StorageInfo")}
_PROXY_TYPES["TensorProperties"] = _TensorProperties


class _Token:
    def __init__(self, name):
        self.name = name

    def __setstate__(self, state):
        raise DCPVerificationError("Blocked token mutation")


_TOKENS = {name: _Token(name) for name in (
    "float16", "half", "bfloat16", "float32", "float", "float64", "double",
    "uint8", "int8", "int16", "short", "int32", "int", "int64", "long", "bool",
    "complex32", "complex64", "complex128", "float8_e4m3fn", "float8_e5m2",
    "strided", "sparse_coo", "sparse_csr", "sparse_csc", "sparse_bsr", "sparse_bsc",
    "contiguous_format", "channels_last", "channels_last_3d", "preserve_format")}


def _size(values):
    _require(type(values) in (tuple, list) and len(values) <= 64
             and all(type(x) is int and x >= 0 for x in values), "Invalid torch.Size")
    return tuple(values)


def _layout(name):
    _require(type(name) is str and name in {
        "torch.strided", "torch.sparse_coo", "torch.sparse_csr", "torch.sparse_csc",
        "torch.sparse_bsr", "torch.sparse_bsc"}, "Unsupported torch layout")
    return _TOKENS[name[6:]]


def _memory_format(value):
    _require(type(value) is int and value in (0, 1, 2), "Unsupported memory format enum")
    return _Token(f"memory_format_{value}")


def _path_token(*parts):
    # StorageMeta.checkpoint_id can be a pathlib.PosixPath. Keep it as inert
    # information only: never resolve, open, or otherwise use this path.
    _require(parts and all(type(part) is str for part in parts), "Invalid metadata path token")
    return _Token("path:" + "/".join(parts))


class _MetadataUnpickler(pickle.Unpickler):
    def find_class(self, module, name):
        if module == "torch.distributed.checkpoint.metadata" and name == "_MEM_FORMAT_ENCODING":
            return _memory_format
        if module == "pathlib" and name in {"PosixPath", "PurePosixPath"}:
            return _path_token
        if module == "torch.distributed.checkpoint.metadata" and name in _PROXY_TYPES and name != "_StorageInfo":
            return _PROXY_TYPES[name]
        if module == "torch.distributed.checkpoint.filesystem" and name == "_StorageInfo":
            return _PROXY_TYPES[name]
        if module == "torch" and name == "Size":
            return _size
        if module == "torch" and name in _TOKENS:
            return _TOKENS[name]
        if module == "torch.serialization" and name == "_get_layout":
            return _layout
        raise DCPVerificationError(f"Blocked metadata GLOBAL: {module}.{name}")

    def persistent_load(self, pid):
        raise DCPVerificationError("Blocked metadata persistent reference")


def _decode_metadata(data):
    # EXT opcodes can consult pickle's process-wide extension cache without
    # find_class. Refuse them before decoding, even in a reused Python process.
    operations = 0
    stop = None
    for opcode, argument, position in pickletools.genops(data):
        operations += 1
        _require(operations <= _PICKLE_OPERATION_LIMIT, "Metadata pickle operation limit exceeded")
        _require(opcode.name not in {"EXT1", "EXT2", "EXT4", "PERSID", "BINPERSID"},
                 f"Blocked metadata opcode: {opcode.name}")
        if opcode.name in {"BINPUT", "LONG_BINPUT", "PUT", "BINGET", "LONG_BINGET", "GET"}:
            _require(0 <= int(argument) <= _PICKLE_MEMO_LIMIT, "Metadata pickle memo limit exceeded")
        if opcode.name == "STOP":
            stop = position
    _require(stop == len(data) - 1, "Trailing data in DCP metadata")
    stream = io.BytesIO(data)
    result = _MetadataUnpickler(stream).load()
    _require(stream.tell() == len(data), "Trailing data in DCP metadata")
    _require(type(result) is _PROXY_TYPES["Metadata"], "DCP metadata is not Metadata")
    return result


def _relative(name):
    _require(type(name) is str and name and "\\" not in name and "\x00" not in name
             and not any(c in name for c in "*?[]"), "Unsafe relative path or glob")
    parts = name.split("/")
    _require(all(p not in ("", ".", "..") for p in parts), "Unsafe relative path")
    return parts


def _signature(value):
    return (value.st_dev, value.st_ino, value.st_mode, value.st_size,
            value.st_mtime_ns, value.st_ctime_ns)


class _Observation:
    """Open each path via pinned directory descriptors, refusing all symlinks.

    Snapshot the entire tree before reading anything, and reobserve it at the
    end. Per-descriptor checks additionally detect changes during each read.
    This detects ordinary concurrent writers; it is not an adversarial snapshot
    filesystem or a cryptographic publication protocol.
    """
    def __init__(self, root):
        self.root = Path(root).absolute()
        _require(self.root.resolve(strict=True) == self.root, "Symlink checkpoint root/ancestor rejected")
        self.fds = {}
        self.files = {}
        self.dirs = {}
        self.entries = {}
        try:
            self.fds[""] = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            self._scan("")
        except BaseException:
            self.close()
            raise

    def _scan(self, relative):
        fd = self.fds[relative]
        self.dirs[relative] = _signature(os.fstat(fd))
        names = sorted(os.listdir(fd))
        self.entries[relative] = names
        for name in names:
            _relative(name)
            child = f"{relative}/{name}" if relative else name
            info = os.stat(name, dir_fd=fd, follow_symlinks=False)
            _require(not stat.S_ISLNK(info.st_mode), f"Symlink rejected: {child}")
            if stat.S_ISDIR(info.st_mode):
                new = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
                self.fds[child] = new
                _require(_signature(os.fstat(new)) == _signature(info), f"Changed directory: {child}")
                self._scan(child)
            else:
                _require(stat.S_ISREG(info.st_mode), f"Non-regular checkpoint file: {child}")
                self.files[child] = _signature(info)
        _require(self.dirs[relative] == _signature(os.fstat(fd)), f"Changed directory: {relative}")

    def _open(self, name):
        _relative(name)
        _require(name in self.files, f"Missing file: {name}")
        parent, _, leaf = name.rpartition("/")
        fd = os.open(leaf, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=self.fds[parent])
        if _signature(os.fstat(fd)) != self.files[name]:
            os.close(fd)
            raise DCPVerificationError(f"Changed file: {name}")
        return fd

    def read(self, name, *, hash_file=True, capture=False, limit=_SMALL_LIMIT):
        size = self.files.get(name, (None,) * 4)[3]
        if capture:
            _require(size is not None and size <= limit, f"Missing/oversize metadata file: {name}")
        fd = self._open(name)
        digest = hashlib.sha256() if hash_file else None
        chunks = [] if capture else None
        count = 0
        with os.fdopen(fd, "rb") as handle:
            if hash_file or capture:
                while True:
                    chunk = handle.read(4 * 1024 * 1024)
                    if not chunk:
                        break
                    count += len(chunk)
                    _require(count <= size, f"Changed file during read: {name}")
                    if digest is not None:
                        digest.update(chunk)
                    if capture:
                        chunks.append(chunk)
                _require(count == size, f"Changed file during read: {name}")
            _require(_signature(os.fstat(handle.fileno())) == self.files[name], f"Changed file during read: {name}")
        result = {"bytes": size, "sha256": digest.hexdigest() if digest is not None else None}
        return (result, b"".join(chunks)) if capture else result

    def finish(self):
        _require(self.root.resolve(strict=True) == self.root
                 and _signature(self.root.stat()) == self.dirs[""], "Changed checkpoint root")
        for relative, expected in self.dirs.items():
            fd = self.fds[relative]
            _require(sorted(os.listdir(fd)) == self.entries[relative], f"Changed directory entries: {relative}")
            _require(_signature(os.fstat(fd)) == expected, f"Changed directory: {relative}")
            if relative:
                parent, _, leaf = relative.rpartition("/")
                actual = os.stat(leaf, dir_fd=self.fds[parent], follow_symlinks=False)
                _require(_signature(actual) == expected, f"Changed directory: {relative}")
        for relative, expected in self.files.items():
            parent, _, leaf = relative.rpartition("/")
            actual = os.stat(leaf, dir_fd=self.fds[parent], follow_symlinks=False)
            _require(_signature(actual) == expected, f"Changed file: {relative}")

    def close(self):
        for fd in self.fds.values():
            os.close(fd)
        self.fds.clear()


def _json(data, label):
    def pairs(items):
        result = {}
        for key, value in items:
            _require(key not in result, f"Duplicate JSON key in {label}: {key}")
            result[key] = value
        return result
    def constant(value):
        raise DCPVerificationError(f"Non-finite JSON value in {label}: {value}")
    return json.loads(data, object_pairs_hook=pairs, parse_constant=constant)


def _sequence(value, label):
    _require(type(value) is list and all(type(x) is str for x in value)
             and len(set(value)) == len(value), f"Invalid {label} declaration")
    for name in value:
        _relative(name)
    return set(value)


def _shape(value):
    _require(type(value) in (tuple, list) and len(value) <= 64
             and all(type(x) is int and x >= 0 for x in value), "Invalid tensor shape/offset")
    return tuple(value)


def _references(metadata):
    states = getattr(metadata, "state_dict_metadata", None)
    storage = getattr(metadata, "storage_data", None)
    _require(type(states) is dict and states and type(storage) is dict and storage,
             "Missing state_dict_metadata/storage_data")
    _require(all(type(name) is str and name for name in states), "Invalid state metadata keys")
    _require(_COMPONENTS <= {name.split(".")[0] for name in states}, "DCP component metadata incomplete")
    wanted = set()
    for fqn, entry in states.items():
        if type(entry) is _PROXY_TYPES["BytesStorageMetadata"]:
            wanted.add((fqn, None))
        elif type(entry) is _PROXY_TYPES["TensorStorageMetadata"]:
            shape = _shape(getattr(entry, "size", None))
            props = getattr(entry, "properties", None)
            _require(type(props) is _TensorProperties and isinstance(getattr(props, "dtype", None), _Token)
                     and isinstance(getattr(props, "layout", None), _Token), "Unsupported tensor properties")
            chunks = getattr(entry, "chunks", None)
            _require(type(chunks) is list and chunks, "Missing tensor chunks")
            for chunk in chunks:
                _require(type(chunk) is _PROXY_TYPES["ChunkStorageMetadata"], "Invalid tensor chunk")
                offsets, sizes = _shape(getattr(chunk, "offsets", None)), _shape(getattr(chunk, "sizes", None))
                _require(len(offsets) == len(sizes) == len(shape)
                         and all(o + s <= dim for o, s, dim in zip(offsets, sizes, shape)), "Invalid tensor chunk extent")
                key = (fqn, offsets)
                _require(key not in wanted, "Duplicate tensor chunk offset")
                wanted.add(key)
        else:
            raise DCPVerificationError(f"Unsupported state metadata: {fqn}")
    seen = set()
    records = []
    for index, info in storage.items():
        _require(type(index) is _PROXY_TYPES["MetadataIndex"]
                 and type(info) is _PROXY_TYPES["_StorageInfo"], "Invalid storage_data entry")
        fqn = getattr(index, "fqn", None)
        _require(type(fqn) is str, "Invalid storage index fqn")
        offset = getattr(index, "offset", None)
        key = (fqn, None if offset is None else _shape(offset))
        _require(key in wanted and key not in seen, "Unmatched/duplicate storage reference")
        seen.add(key)
        path = getattr(info, "relative_path", None)
        _relative(path)
        _require(path.endswith(".distcp"), "Referenced storage is not a DCP shard")
        start, length = getattr(info, "offset", None), getattr(info, "length", None)
        _require(type(start) is int and start >= 0 and type(length) is int and length > 0,
                 "Invalid shard offset/length")
        records.append({"fqn": fqn, "relative_path": path, "offset": start, "length": length})
    _require(seen == wanted, "Missing storage reference for state metadata")
    return records


def verify_checkpoint(root, *, expected_step=None, hash_shards=True) -> dict:
    """Verify every declared asset/RNG file and every metadata-referenced shard.

    ``hash_shards=False`` still validates metadata coverage, all sizes/ranges,
    and stability; its report explicitly has ``full_hashes=False``. It is not a
    complete content-hash verification. Every failure returns a blocked report,
    never marker-only success. No source authentication or model-readiness is
    claimed even when all checks pass. Only read-only filesystem access is used.
    """
    report = {"schema": "wla.deploy.dcp_verification.v1", "root": str(root),
              "observed_at": datetime.now(timezone.utc).isoformat(), "passed": False,
              "status": "blocked", "step": None, "publication_marker_valid": False,
              "metadata_safely_decoded": False, "all_referenced_shards_verified": False,
              "referenced_shards_verified": False, "full_hashes": False,
              "artifact_integrity": "unverified", "source_provenance_verified": False,
              "gpu_used": False, "model_loaded": False, "complete_content_verification": False,
              "snapshot_stat_stable": False,
              "files": {}, "shards": {}}
    observer = None
    try:
        _require(type(hash_shards) is bool, "hash_shards must be boolean")
        path = Path(root).absolute()
        match = re.fullmatch(r"step-(0|[1-9][0-9]*)", path.name)
        _require(match is not None, "Checkpoint directory must be named step-N")
        step = int(match.group(1))
        report.update(root=str(path), step=step)
        _require(expected_step is None or (type(expected_step) is int and expected_step == step), "Wrong expected step")
        observer = _Observation(path)
        marker_record, marker = observer.read("_SUCCESS", capture=True, limit=128)
        report["files"]["_SUCCESS"] = marker_record
        _require(marker == f"step={step}\n".encode("ascii"), "Invalid _SUCCESS marker")
        report.update(publication_marker_valid=True, artifact_integrity="marker_only")
        checkpoint_record, data = observer.read("checkpoint.json", capture=True)
        report["files"]["checkpoint.json"] = checkpoint_record
        checkpoint = _json(data, "checkpoint.json")
        _require(type(checkpoint) is dict and type(checkpoint.get("format_version")) is int
                 and checkpoint["format_version"] == 1, "Unsupported checkpoint format_version")
        _require(_sequence(checkpoint.get("components"), "components") == _COMPONENTS, "Wrong checkpoint components")
        meta = checkpoint.get("metadata")
        _require(type(meta) is dict and type(meta.get("global_step")) is int and meta["global_step"] == step,
                 "checkpoint metadata/global_step mismatch")
        world = checkpoint.get("saved_world_size")
        _require(type(world) is int and world == 32, "Expected saved_world_size=32")
        rng = _sequence(checkpoint.get("rng_files"), "rng_files")
        _require(rng == {f"rng-rank-{rank}.json" for rank in range(world)}, "Incomplete/wrong RNG rank declaration")
        assets = _sequence(checkpoint.get("asset_files"), "asset_files")
        _require(_JSON_ASSETS | _PROCESSOR_ASSETS <= assets, "Missing JSON or processor asset declaration")
        _require(all(name.startswith("assets/") for name in assets), "Asset declaration outside assets directory")
        actual_assets = {name for name in observer.files if name.startswith("assets/")}
        _require(assets == actual_assets, "Asset inventory differs from complete declared asset_files")
        for name in sorted(rng | assets):
            record, contents = observer.read(name, capture=True) if name in rng | _JSON_ASSETS else (observer.read(name), None)
            _require(record["bytes"] > 0, f"Empty asset/RNG file: {name}")
            report["files"][name] = record
            if contents is not None:
                _require(type(_json(contents, name)) is dict, f"Invalid JSON object: {name}")
        metadata_record, data = observer.read(".metadata", capture=True)
        report["files"][".metadata"] = metadata_record
        metadata = _decode_metadata(data)
        report["metadata_safely_decoded"] = True
        references = _references(metadata)
        paths = {record["relative_path"] for record in references}
        _require(paths == {name for name in observer.files if name.endswith(".distcp")},
                 "DCP shard inventory differs from referenced shards")
        for record in references:
            name = record["relative_path"]
            _require(name in observer.files, f"Missing referenced shard: {name}")
            _require(record["offset"] + record["length"] <= observer.files[name][3], f"Shard range out of bounds: {name}")
        for name in sorted(paths):
            report["shards"][name] = observer.read(name, hash_file=hash_shards)
        observer.finish()
        report.update(passed=True, status="verified", snapshot_stat_stable=True,
                      all_referenced_shards_verified=True,
                      referenced_shards_verified=True, full_hashes=hash_shards,
                      artifact_integrity="full_hashes" if hash_shards else "all_referenced_shards_verified",
                      saved_world_size=world, references=references, referenced_shard_count=len(paths),
                      referenced_shard_bytes=sum(record["bytes"] for record in report["shards"].values()),
                      complete_content_verification=hash_shards)
    except Exception as exc:
        # Parsing errors of any kind are blocked, not permission to retry with
        # pickle.load/torch. KeyboardInterrupt/SystemExit still propagate.
        report.update(error=str(exc), error_type=type(exc).__name__)
    finally:
        if observer is not None:
            observer.close()
    return report
