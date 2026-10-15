#!/usr/bin/env python3
"""Reconstruct dependency wheels from verified installed RECORDs; never import payloads.

Run using the source interpreter with -I -S. Only stdlib and the explicitly
allowed packaging metadata parser execute. The old environment is read-only;
all outputs are new artifacts. These are NOT original PyPI wheel artifacts.
"""
from __future__ import annotations

import argparse
import base64
import configparser
import csv
import email.parser
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
import subprocess
import sys
import tomllib
import zipfile

METHOD = "reconstructed_from_verified_installed_RECORD"
COMMIT = "95cfdf86194a148684fb8971d4c12a112b26c655"
FORBIDDEN_NAMES = {"md-wla", "mdwla", "md-wla-deploy"}
CHUNK = 4 * 1024 * 1024


class Blocked(ValueError):
    pass


def canonical(name):
    return re.sub(r"[-_.]+", "-", name).lower()


def digest(path):
    h = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(CHUNK), b""):
            h.update(chunk)
    return h.hexdigest()


def json_bytes(value):
    return (json.dumps(value, sort_keys=True, indent=2) + "\n").encode()


def save_new(path, value):
    with path.open("xb") as handle:
        handle.write(json_bytes(value))


def stat_signature(info):
    return (info.st_dev, info.st_ino, info.st_mode, info.st_nlink, info.st_size,
            info.st_mtime_ns, info.st_ctime_ns)


def stat_receipt(info):
    return {"device": info.st_dev, "inode": info.st_ino, "mode": info.st_mode,
            "nlink": info.st_nlink, "bytes": info.st_size,
            "mtime_ns": info.st_mtime_ns, "ctime_ns": info.st_ctime_ns}


def open_regular(root, path):
    """Open source regular files read-only, including cache hardlinks, never symlinks."""
    root = Path(os.path.abspath(root))
    path = Path(os.path.abspath(path))
    try:
        relative = path.relative_to(root)
    except ValueError:
        raise Blocked("path escapes source environment") from None
    if not relative.parts:
        raise Blocked("expected regular file")
    fd = os.open(root.anchor, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        for part in root.parts[1:] + relative.parts[:-1]:
            next_fd = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = next_fd
        file_fd = os.open(relative.parts[-1], os.O_RDONLY | os.O_NOFOLLOW, dir_fd=fd)
        info = os.fstat(file_fd)
        if not stat.S_ISREG(info.st_mode):
            os.close(file_fd)
            raise Blocked(f"nonregular file rejected: {relative.as_posix()}")
        return os.fdopen(file_fd, "rb"), info
    except OSError as exc:
        raise Blocked("missing file, symlink, or unsafe file component") from exc
    finally:
        os.close(fd)


def require_stable_path(root, path, before, after):
    if stat_signature(before) != stat_signature(after):
        raise Blocked("source file modified during verification")
    current_handle, current = open_regular(root, path)
    with current_handle:
        if stat_signature(before) != stat_signature(current):
            raise Blocked("source path replaced or modified during verification")


def read_regular(root, path):
    handle, before = open_regular(root, path)
    with handle:
        data = handle.read()
        after = os.fstat(handle.fileno())
        require_stable_path(root, path, before, after)
    return data


def parse_record(root, site, dist_info):
    raw = read_regular(root, dist_info / "RECORD")
    rows = list(csv.reader(io.StringIO(raw.decode("utf8"))))
    result = []
    seen = set()
    for row in rows:
        if len(row) != 3:
            raise Blocked("malformed RECORD row")
        name, hash_text, size_text = row
        p = PurePosixPath(name)
        if not name or p.is_absolute() or "\\" in name or "\x00" in name:
            raise Blocked("absolute or invalid RECORD path")
        if any(part in {"md_wla", "mdwla", "training-source"} or part.startswith("__editable__")
               for part in p.parts) or name.endswith((".pth", ".egg-link")):
            raise Blocked("editable/source-link/pth payload rejected")
        target = Path(os.path.abspath(site / name))
        try:
            relative = target.relative_to(root)
        except ValueError:
            raise Blocked("RECORD path escapes source environment") from None
        data_path = None
        try:
            installed = target.relative_to(site).as_posix()
            if ".." in p.parts or str(p) != name:
                raise Blocked("noncanonical site-packages RECORD path")
        except ValueError:
            package_name = canonical(dist_info.name.removesuffix(".dist-info").rsplit("-", 1)[0])
            if relative.parts[:1] == ("bin",) and len(relative.parts) == 2:
                installed = None
            elif (package_name == "sympy" and relative.parts[:3] == ("share", "man", "man1")
                  and len(relative.parts) >= 4 and relative.name.endswith(".1")):
                installed = None
                data_path = relative.as_posix()
            else:
                raise Blocked("RECORD outside site-packages is not a bin script or approved Sympy man1 document") from None
        if target in seen:
            raise Blocked("duplicate RECORD path")
        seen.add(target)
        if hash_text:
            try:
                algorithm, encoded = hash_text.split("=", 1)
                if algorithm not in {"sha256", "sha384", "sha512"}:
                    raise ValueError()
                expected = base64.b64decode(encoded + "=" * (-len(encoded) % 4), altchars=b"-_", validate=True)
                if len(expected) != hashlib.new(algorithm).digest_size or not size_text.isdecimal():
                    raise ValueError()
            except ValueError:
                raise Blocked("invalid or weak RECORD hash/size") from None
        else:
            algorithm, expected = None, None
            if size_text and not size_text.isdecimal():
                raise Blocked("invalid unhashed RECORD size")
        result.append({"original_path": name, "path": target, "installed_path": installed,
                       "data_path": data_path, "require_non_executable": data_path is not None,
                       "record_hash": hash_text, "record_bytes": int(size_text) if size_text else None,
                       "algorithm": algorithm, "expected": expected})
    self_name = dist_info.name + "/RECORD"
    if not any(r["installed_path"] == self_name for r in result):
        raise Blocked("RECORD must list itself")
    return raw, result


def verify_stream(root, row, sink=None, rewrite_script=False):
    handle, before = open_regular(root, row["path"])
    if row.get("require_non_executable") and before.st_mode & 0o111:
        handle.close()
        raise Blocked("approved man1 document has executable permission bits")
    original_sha = hashlib.sha256()
    recorded_hash = hashlib.new(row["algorithm"]) if row["algorithm"] else None
    emitted_sha = hashlib.sha256()
    count = emitted = 0
    with handle:
        first = True
        for data in iter(lambda: handle.read(CHUNK), b""):
            count += len(data)
            original_sha.update(data)
            if recorded_hash:
                recorded_hash.update(data)
            output = data
            if first and rewrite_script and output.startswith(b"#!"):
                end = output.find(b"\n")
                if end == -1:
                    raise Blocked("script shebang exceeds stream chunk")
                if b"python" in output[:end].lower():
                    output = b"#!python\n" + output[end + 1:]
            first = False
            emitted_sha.update(output)
            emitted += len(output)
            if sink is not None:
                sink.write(output)
        after = os.fstat(handle.fileno())
        require_stable_path(root, row["path"], before, after)
    if row["record_bytes"] is not None and count != row["record_bytes"]:
        raise Blocked("original RECORD byte size mismatch: " + row["original_path"])
    if recorded_hash and recorded_hash.digest() != row["expected"]:
        raise Blocked("original RECORD hash mismatch: " + row["original_path"])
    return {"original_path": row["original_path"], "original_bytes": count,
            "original_sha256": original_sha.hexdigest(), "original_record_hash": row["record_hash"],
            "wheel_bytes": emitted, "wheel_sha256": emitted_sha.hexdigest(),
            "original_hash_verified": bool(recorded_hash), "source_stat": stat_receipt(before),
            "source_hardlink_count": before.st_nlink, "source_open_mode": "O_RDONLY_O_NOFOLLOW",
            "source_fstat_and_path_stat_stable": True}


def verified_metadata(root, site, dist_info):
    record, rows = parse_record(root, site, dist_info)
    core = {}
    for filename in ("METADATA", "WHEEL", "entry_points.txt", "direct_url.json"):
        matching = [r for r in rows if r["installed_path"] == dist_info.name + "/" + filename]
        exists = (dist_info / filename).exists() or (dist_info / filename).is_symlink()
        if not matching:
            if filename in {"METADATA", "WHEEL"} or exists:
                raise Blocked("metadata file absent from RECORD: " + filename)
            continue
        row = matching[0]
        if not row["record_hash"]:
            if filename != "direct_url.json":
                raise Blocked("unhashed package metadata: " + filename)
            data = read_regular(root, row["path"])
            if json.loads(data).get("dir_info", {}).get("editable"):
                raise Blocked("editable distribution rejected")
            continue
        stream = io.BytesIO()
        verify_stream(root, row, stream)
        core[filename] = stream.getvalue()
    if "direct_url.json" in core and json.loads(core["direct_url.json"]).get("dir_info", {}).get("editable"):
        raise Blocked("editable distribution rejected")
    meta = email.parser.BytesParser().parsebytes(core["METADATA"])
    name, version = meta.get("Name"), meta.get("Version")
    if not name or not version or canonical(name) in FORBIDDEN_NAMES:
        raise Blocked("missing metadata or forbidden training distribution")
    expected_info = canonical(dist_info.name.removesuffix(".dist-info").rsplit("-", 1)[0])
    if canonical(name) != expected_info:
        raise Blocked("distribution name differs from dist-info directory")
    return {"name": canonical(name), "version": version, "dist_info": dist_info,
            "record": record, "rows": rows, "core": core, "metadata": meta}


def wheel_filename(package):
    from packaging.tags import parse_tag
    from packaging.version import Version
    wheel = email.parser.BytesParser().parsebytes(package["core"]["WHEEL"])
    if wheel.get("Wheel-Version") != "1.0" or wheel.get("Root-Is-Purelib", "").lower() not in {"true", "false"}:
        raise Blocked("unsupported WHEEL version or scheme")
    tags = set()
    for text in wheel.get_all("Tag", []):
        tags.update(parse_tag(text))
    if not tags:
        raise Blocked("missing original WHEEL tags")
    tag_string = "-".join(".".join(sorted({getattr(t, attr) for t in tags}))
                          for attr in ("interpreter", "abi", "platform"))
    if parse_tag(tag_string) != tags:
        raise Blocked("WHEEL tags cannot be losslessly expressed in filename")
    distribution = package["name"].replace("-", "_")
    version = str(Version(package["version"])).replace("-", "_")
    if not re.fullmatch(r"[A-Za-z0-9_.+]+", version):
        raise Blocked("unsafe wheel version")
    build = wheel.get("Build")
    if build and not re.fullmatch(r"[0-9][A-Za-z0-9_]*", build):
        raise Blocked("invalid WHEEL build tag")
    filename = f"{distribution}-{version}-" + (build + "-" if build else "") + tag_string + ".whl"
    return filename, sorted(map(str, tags)), distribution + "-" + version + ".data"


def content_tree_digest(files):
    rows = [{"path": f["wheel_path"], "bytes": f["wheel_bytes"], "sha256": f["wheel_sha256"]}
            for f in files if f.get("wheel_path")]
    return hashlib.sha256(json.dumps(sorted(rows, key=lambda x: x["path"]),
                                     sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def reconstruct(root, site, package, output):
    filename, tags, data_dir = wheel_filename(package)
    final = output / filename
    temporary = output / ("." + filename + ".partial")
    if final.exists() or temporary.exists():
        raise Blocked("immutable wheel output already exists")
    entry_names = set()
    if "entry_points.txt" in package["core"]:
        config = configparser.ConfigParser(interpolation=None)
        config.optionxform = str
        config.read_string(package["core"]["entry_points.txt"].decode())
        for section in ("console_scripts", "gui_scripts"):
            if config.has_section(section):
                entry_names.update(config[section])
    files, archive_rows, names = [], [], set()
    info_name = package["dist_info"].name
    try:
        with zipfile.ZipFile(temporary, "x", compression=zipfile.ZIP_DEFLATED, compresslevel=1, allowZip64=True) as archive:
            for row in sorted(package["rows"], key=lambda r: r["original_path"]):
                installed = row["installed_path"]
                data_path = row.get("data_path")
                basename = row["path"].name
                reason = None
                if installed == info_name + "/RECORD":
                    reason = "installed_RECORD_regenerated"
                elif installed in {info_name + "/INSTALLER", info_name + "/REQUESTED", info_name + "/direct_url.json"}:
                    reason = "installer_metadata_omitted_no_original_URL_credentials_emitted"
                elif not row["record_hash"] and installed and installed.endswith((".pyc", ".pyo")):
                    reason = "unhashed_generated_bytecode_omitted"
                elif installed is None and not data_path and basename in entry_names:
                    reason = "script_regenerated_by_installer_from_verified_entry_points"
                if not row["record_hash"] and reason is None:
                    raise Blocked("unhashed nongenerated payload: " + row["original_path"])
                if reason:
                    observation = verify_stream(root, row)
                    observation["omitted"] = reason
                    files.append(observation)
                    continue
                wheel_path = (data_dir + "/data/" + data_path if data_path else
                              installed if installed else data_dir + "/scripts/" + basename)
                if wheel_path in names or wheel_path.endswith("/RECOVERED_DEPENDENCY.json"):
                    raise Blocked("duplicate or reserved wheel path")
                names.add(wheel_path)
                info = zipfile.ZipInfo(wheel_path, date_time=(1980, 1, 1, 0, 0, 0))
                info.compress_type = zipfile.ZIP_DEFLATED
                info.external_attr = (0o100755 if installed is None and not data_path else 0o100644) << 16
                with archive.open(info, "w", force_zip64=True) as sink:
                    observation = verify_stream(root, row, sink, rewrite_script=installed is None and not data_path)
                observation["wheel_path"] = wheel_path
                if data_path:
                    observation["transformation"] = "verified_non_executable_Sympy_man1_document_relocated_to_wheel_data_data"
                    observation["data_mapping"] = {"source_environment_relative": data_path,
                                                   "wheel_path": wheel_path,
                                                   "target_environment_relative": data_path}
                elif installed is None:
                    observation["transformation"] = "verified_script_relocated_shebang_python_rebound"
                files.append(observation)
                encoded = base64.urlsafe_b64encode(bytes.fromhex(observation["wheel_sha256"])).rstrip(b"=").decode()
                archive_rows.append((wheel_path, "sha256=" + encoded, str(observation["wheel_bytes"])))
            tree_digest = content_tree_digest(files)
            provenance = {"method": METHOD, "name": package["name"], "original_version": package["version"],
                          "content_tree_digest": tree_digest, "content_tree_digest_scope": "retained_or_transformed_verified_payload_excludes_generated_RECORD_and_receipt",
                          "original_artifact_hash_known": False, "original_RECORD_sha256": hashlib.sha256(package["record"]).hexdigest(),
                          "original_direct_url_present": any(r["path"].name == "direct_url.json" for r in package["rows"]),
                          "source_hardlink_policy": "allow_read_only_regular_files_verify_RECORD_and_copy_bytes_to_independent_artifacts",
                          "verified_external_document_mappings": [f["data_mapping"] for f in files if f.get("data_mapping")],
                          "source_hardlinked_files_verified": sum(f["source_hardlink_count"] > 1 for f in files),
                          "source_hardlink_count_histogram": {str(n): sum(f["source_hardlink_count"] == n for f in files)
                                                              for n in sorted({f["source_hardlink_count"] for f in files})}}
            provenance_path = info_name + "/RECOVERED_DEPENDENCY.json"
            data = json_bytes(provenance)
            archive.writestr(provenance_path, data)
            archive_rows.append((provenance_path, "sha256=" + base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode(), str(len(data))))
            record_path = info_name + "/RECORD"
            archive_rows.append((record_path, "", ""))
            record = io.StringIO(newline="")
            csv.writer(record, lineterminator="\n").writerows(sorted(archive_rows))
            archive.writestr(record_path, record.getvalue().encode())
        final_hash = digest(temporary)
        os.rename(temporary, final)
        final_stat = final.stat()
        if final_stat.st_nlink != 1 or any((f["source_stat"]["device"], f["source_stat"]["inode"]) == (final_stat.st_dev, final_stat.st_ino) for f in files):
            final.unlink()
            raise Blocked("reconstructed wheel must be independent of all source files")
        return {**provenance, "status": "reconstructed_verified", "wheel": str(final),
                "wheel_sha256": final_hash, "wheel_bytes": final_stat.st_size,
                "wheel_stat": stat_receipt(final_stat), "wheel_independent_of_source": True,
                "source_site_packages": str(site), "original_WHEEL_tags": tags, "files": files}
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise


def resolve_closure(root, site, requirements):
    from packaging.markers import default_environment
    from packaging.requirements import Requirement
    from packaging.version import Version
    environment = default_environment()
    candidates = {}
    discovery_blocked = {}
    for info in sorted(site.glob("*.dist-info")):
        # Index names without trusting or executing package metadata. The selected
        # package's METADATA is subsequently validated against its RECORD.
        stem = info.name.removesuffix(".dist-info")
        if "-" not in stem:
            discovery_blocked[info.name] = "malformed_dist_info_directory_name"
            continue
        name = canonical(stem.rsplit("-", 1)[0])
        if name:
            candidates.setdefault(name, []).append(info)
    selected, extras, blocked, edges = {}, {}, [], []
    pending = [(text, "authenticated_project", {""}) for text in requirements]
    expanded = {}
    while pending:
        text, parent, parent_extras = pending.pop(0)
        req = Requirement(text)
        if req.marker and not any(req.marker.evaluate({**environment, "extra": e}) for e in parent_extras):
            continue
        name = canonical(req.name)
        # Only parsed specifier/name/marker; never persist a direct URL or credentials.
        safe_requirement = name + ("[" + ",".join(sorted(req.extras)) + "]" if req.extras else "") + str(req.specifier)
        edges.append({"parent": parent, "dependency": name, "requirement": safe_requirement})
        if req.url:
            blocked.append({"name": name, "parent": parent, "reason": "direct_URL_requirement_blocked"})
            continue
        if name in FORBIDDEN_NAMES:
            blocked.append({"name": name, "parent": parent, "reason": "training_or_editable_distribution_rejected"})
            continue
        if name not in selected:
            options = candidates.get(name, [])
            if len(options) != 1:
                blocked.append({"name": name, "parent": parent, "reason": "missing_distribution" if not options else "ambiguous_installed_distributions"})
                continue
            try:
                package = verified_metadata(root, site, options[0])
                python_req = package["metadata"].get("Requires-Python")
                if python_req:
                    from packaging.specifiers import SpecifierSet
                    if not SpecifierSet(python_req).contains(environment["python_full_version"]):
                        raise Blocked("Requires-Python mismatch")
                selected[name] = package
            except (Blocked, ValueError, OSError) as exc:
                blocked.append({"name": name, "parent": parent, "reason": str(exc)})
                continue
        package = selected[name]
        if not req.specifier.contains(Version(package["version"]), prereleases=True):
            blocked.append({"name": name, "parent": parent, "reason": "installed_version_mismatch",
                            "requirement": safe_requirement, "installed_version": package["version"]})
        extras.setdefault(name, {""}).update(req.extras)
        if expanded.get(name) != extras[name]:
            expanded[name] = set(extras[name])
            pending.extend((dependency, name, set(extras[name]))
                           for dependency in package["metadata"].get_all("Requires-Dist", []))
    return selected, blocked, edges, environment, discovery_blocked


def inspect_environment(env):
    config = read_regular(env, env / "pyvenv.cfg").decode()
    cfg = dict(line.split("=", 1) for line in config.splitlines() if "=" in line)
    cfg = {k.strip(): v.strip() for k, v in cfg.items()}
    if cfg.get("include-system-site-packages", "").lower() != "false":
        raise Blocked("environment permits system site-packages")
    sites = sorted((env / "lib").glob("python*/site-packages"))
    if len(sites) != 1 or sites[0].is_symlink():
        raise Blocked("ambiguous or linked site-packages")
    return {"root": str(env), "site_packages": str(sites[0]), "include_system_site_packages": False,
            "python_cfg_version": cfg.get("version", cfg.get("version_info")),
            "python_interpreter": str(env / "bin/python"), "interpreter_resolved": str((env / "bin/python").resolve())}


def authenticate_requirements(path, receipt_path):
    receipt = json.loads(receipt_path.read_bytes())
    root = Path(receipt["authenticated_source_root"])
    if (receipt.get("commit") != COMMIT or not receipt.get("authenticated_source_provenance_verified")
            or not receipt.get("authenticated_source_includes_all_tracked_regular_files") or receipt.get("tracked_files") != 1736):
        raise Blocked("source authentication receipt differs from required commit/scope")
    if path != root / "pyproject.toml":
        raise Blocked("requirements file differs from authenticated source root")
    evidence = [f for f in receipt["files"] if f["path"] == "pyproject.toml"]
    data = read_regular(root, path)
    if len(evidence) != 1 or len(data) != evidence[0]["bytes"] or hashlib.sha256(data).hexdigest() != evidence[0]["sha256"]:
        raise Blocked("authenticated pyproject content differs")
    return tomllib.loads(data.decode())["project"]["dependencies"], {
        "commit": COMMIT, "receipt": str(receipt_path), "receipt_sha256": digest(receipt_path),
        "pyproject_sha256": hashlib.sha256(data).hexdigest(), "tracked_regular_files": 1736}


def verify_wheel_artifact(path, expected_hash):
    if path.is_symlink() or path.stat().st_nlink != 1 or digest(path) != expected_hash:
        raise Blocked("reconstructed wheel artifact changed or not independent")
    with zipfile.ZipFile(path) as wheel:
        records = [name for name in wheel.namelist() if name.endswith(".dist-info/RECORD")]
        if len(records) != 1 or len(wheel.namelist()) != len(set(wheel.namelist())):
            raise Blocked("invalid reconstructed wheel inventory")
        rows = list(csv.reader(io.StringIO(wheel.read(records[0]).decode())))
        if set(wheel.namelist()) != {r[0] for r in rows} or len(rows) != len(wheel.namelist()):
            raise Blocked("wheel inventory differs from generated RECORD")
        for name, recorded_hash, size in rows:
            p = PurePosixPath(name)
            if p.is_absolute() or ".." in p.parts or "\\" in name:
                raise Blocked("unsafe wheel member")
            if name == records[0]:
                continue
            h, count = hashlib.sha256(), 0
            with wheel.open(name) as handle:
                for data in iter(lambda: handle.read(CHUNK), b""):
                    count += len(data)
                    h.update(data)
            actual = "sha256=" + base64.urlsafe_b64encode(h.digest()).rstrip(b"=").decode()
            if recorded_hash != actual or int(size) != count:
                raise Blocked("generated wheel RECORD mismatch")


def audit_installed_files(source, source_site, target, target_site, artifacts):
    """Verify copied payload hashes and inode independence without importing them."""
    source_ids = {(f["source_stat"]["device"], f["source_stat"]["inode"])
                  for artifact in artifacts for f in artifact["files"]}
    failures, source_checked, payload_checked = [], 0, 0
    for artifact in artifacts:
        for file in artifact["files"]:
            original_path = Path(os.path.abspath(source_site / file["original_path"]))
            try:
                handle, source_info = open_regular(source, original_path)
                with handle:
                    if stat_receipt(source_info) != file["source_stat"]:
                        raise Blocked("source file stat changed since reconstruction")
                source_checked += 1
                wheel_path = file.get("wheel_path")
                if wheel_path and ".data/scripts/" not in wheel_path:
                    target_path = (target / file["data_mapping"]["target_environment_relative"]
                                   if file.get("data_mapping") else target_site / wheel_path)
                    row = {"path": target_path, "original_path": wheel_path,
                           "record_bytes": file["wheel_bytes"], "algorithm": "sha256",
                           "expected": bytes.fromhex(file["wheel_sha256"]),
                           "record_hash": "sha256=" + base64.urlsafe_b64encode(bytes.fromhex(file["wheel_sha256"])).rstrip(b"=").decode()}
                    observation = verify_stream(target, row)
                    observed_id = (observation["source_stat"]["device"], observation["source_stat"]["inode"])
                    if observed_id in source_ids or observation["source_hardlink_count"] != 1:
                        raise Blocked("installed target payload not independent of source")
                    payload_checked += 1
            except (Blocked, OSError) as exc:
                failures.append({"name": artifact["name"], "path": file["original_path"], "reason": str(exc)})
    target_files_checked = 0
    # Include regenerated RECORD/INSTALLER/entrypoint scripts and other new files.
    paths = list(target_site.rglob("*"))
    expected_scripts = {Path(f["original_path"]).name for a in artifacts for f in a["files"]
                        if f.get("transformation") == "verified_script_relocated_shebang_python_rebound"
                        or f.get("omitted") == "script_regenerated_by_installer_from_verified_entry_points"}
    paths.extend(target / "bin" / name for name in sorted(expected_scripts))
    paths.extend(target / f["data_mapping"]["target_environment_relative"] for a in artifacts
                 for f in a["files"] if f.get("data_mapping"))
    for path in paths:
        if path.is_dir() and not path.is_symlink():
            continue
        try:
            handle, info = open_regular(target, path)
            with handle:
                if info.st_nlink != 1 or (info.st_dev, info.st_ino) in source_ids:
                    raise Blocked("target file hardlinked or shares source inode")
            target_files_checked += 1
        except (Blocked, OSError) as exc:
            failures.append({"path": str(path.relative_to(target)), "reason": str(exc)})
    return {"source_verified_file_stats_rechecked": source_checked,
            "installed_payload_bytes_and_sha256_verified": payload_checked,
            "target_file_inodes_checked": target_files_checked, "failures": failures,
            "all_target_files_independent_of_source": not failures,
            "target_files_required_nlink": 1, "source_hardlinks_opened_read_only": True,
            "source_file_payloads_not_imported": True}


def installed_metadata_inventory(target, site):
    installed = {}
    for metadata in sorted(site.glob("*.dist-info/METADATA")):
        parsed = email.parser.BytesParser().parsebytes(read_regular(target, metadata))
        name, version = canonical(parsed["Name"]), parsed["Version"]
        if name in installed:
            raise Blocked("duplicate installed target distribution")
        installed[name] = version
    return installed


def incremental_baseline(receipt_path, source, target, source_site, target_site, provenance, includes):
    previous = json.loads(read_regular(receipt_path.parent, receipt_path))
    if (previous.get("schema") != "wla.deploy.recovered_dependencies.v1"
            or previous.get("method") != METHOD
            or previous.get("status") != "recovered_and_installed_dependency_subset"
            or previous.get("installation", {}).get("status") != "installed_verified_metadata"
            or previous.get("source_authentication", {}).get("commit") != provenance["commit"]
            or previous.get("source_authentication", {}).get("pyproject_sha256") != provenance["pyproject_sha256"]
            or previous.get("isolation", {}).get("source", {}).get("root") != str(source)
            or previous.get("isolation", {}).get("target_after", {}).get("root") != str(target)):
        raise Blocked("incremental baseline receipt identity or verification differs")
    requested = {canonical(name) for name in includes}
    if requested != {"sympy"}:
        raise Blocked("incremental include is limited to the reviewed Sympy dependency branch")
    roots = sorted({edge["requirement"] for edge in previous["dependency_edges"]
                    if edge["dependency"] in requested})
    if not roots:
        raise Blocked("incremental include is not a dependency in the authenticated prior closure")
    previous_expected = previous["installation"]["installed_distributions"]
    actual = installed_metadata_inventory(target, target_site)
    parent_managed = {"causal-conv1d", "fla-core", "flash-linear-attention", "md-wla", "triton"}
    deltas = {name: {"prior_version": previous_expected.get(name), "current_version": actual.get(name)}
              for name in set(previous_expected) | set(actual) if previous_expected.get(name) != actual.get(name)}
    if any(name not in parent_managed or change["current_version"] is None for name, change in deltas.items()):
        raise Blocked("existing target metadata differs from the verified baseline receipt outside parent-managed runtime/kernel packages")
    expected = actual
    if source_metadata_snapshot(source, source_site) != previous["source_environment_after"]:
        raise Blocked("source metadata/RECORD snapshot differs from verified baseline")
    return roots, expected, {
        "receipt": str(receipt_path), "receipt_sha256": digest(receipt_path),
        "verified_existing_distributions_from_prior_receipt": previous_expected,
        "preexisting_target_distributions_observed_and_preserved": expected,
        "parent_managed_runtime_kernel_delta_observed_not_authenticated_by_this_recovery": deltas,
        "include": sorted(requested),
        "root_requirements_from_prior_authenticated_dependency_edges": roots,
        "existing_wheels_reconstructed_or_reinstalled": False,
        "prior_wheel_payload_hashes_reused_from_verified_receipt_not_recomputed": True,
        "prior_blockers": previous["blocked"],
    }


def install_verified(uv, target, source, results, expected_preexisting=None):
    if not uv.is_absolute() or uv.is_symlink() or not uv.is_file() or not os.access(uv, os.X_OK):
        raise Blocked("trusted uv must be an explicit regular executable")
    uv_hash = digest(uv)
    expected_preexisting = expected_preexisting or {}
    site = Path(inspect_environment(target)["site_packages"])
    for path in site.rglob("*"):
        if (path.is_symlink() or path.suffix in {".pth", ".egg-link"}
                or path.name.startswith("__editable__") or path.name in {"mdwla", "sitecustomize.py", "usercustomize.py"}
                or path.name == "md_wla" and "md-wla" not in expected_preexisting):
            raise Blocked("target pre-install isolation check failed")
    if installed_metadata_inventory(target, site) != expected_preexisting:
        raise Blocked("target metadata inventory differs from declared preexisting baseline")
    target_before = source_metadata_snapshot(target, site)
    artifacts = [r for r in results if r.get("status") == "reconstructed_verified"]
    if not artifacts:
        return {"status": "blocked", "reason": "no_verified_wheels_available", "uv": str(uv),
                "uv_sha256": uv_hash, "command_executed": False, "installed_distributions": {}}
    for artifact in artifacts:
        verify_wheel_artifact(Path(artifact["wheel"]), artifact["wheel_sha256"])
        for file in artifact["files"]:
            if file.get("data_mapping"):
                data_path = target / file["data_mapping"]["target_environment_relative"]
                for parent in reversed(data_path.parents):
                    if parent == target or target in parent.parents:
                        if parent.is_symlink() or (parent.exists() and not parent.is_dir()):
                            raise Blocked("target manpage destination has unsafe parent")
                if data_path.exists() or data_path.is_symlink():
                    raise Blocked("target manpage destination already exists")
    env = {"PATH": "/usr/bin:/bin", "HOME": str(Path.home()), "UV_OFFLINE": "1",
           "UV_NO_CONFIG": "1", "UV_PYTHON_DOWNLOADS": "never", "PYTHONNOUSERSITE": "1"}
    command = [str(uv), "--no-config", "--offline", "pip", "install", "--python", str(target / "bin/python"),
               "--no-index", "--no-deps", "--no-build", "--no-cache", "--link-mode", "copy",
               "--no-sources", *[r["wheel"] for r in artifacts]]
    run = subprocess.run(command, env=env, cwd=target, capture_output=True, text=True, check=False)
    site = Path(inspect_environment(target)["site_packages"])
    installed = installed_metadata_inventory(target, site)
    target_after = source_metadata_snapshot(target, site)
    existing_unchanged = (target_before["pyvenv_cfg_sha256"] == target_after["pyvenv_cfg_sha256"]
                          and all(target_after["distributions"].get(name) == witness
                                  for name, witness in target_before["distributions"].items()))
    mismatches = [{"name": r["name"], "expected": r["original_version"], "observed": installed.get(r["name"])}
                  for r in artifacts if installed.get(r["name"]) != r["original_version"]]
    bad_pth = [str(p.relative_to(target)) for p in site.rglob("*.pth")]
    bad_links = [str(p.relative_to(target)) for p in site.rglob("*") if p.is_symlink()]
    unexpected = sorted(set(installed) - {r["name"] for r in artifacts} - set(expected_preexisting))
    preexisting_version_mismatches = [{"name": name, "expected": version, "observed": installed.get(name)}
                                      for name, version in expected_preexisting.items() if installed.get(name) != version]
    source_sites = {a["source_site_packages"] for a in artifacts}
    if len(source_sites) != 1:
        raise Blocked("artifact receipts refer to multiple source sites")
    file_audit = audit_installed_files(source, Path(next(iter(source_sites))), target, site, artifacts)
    forbidden_installed = sorted((set(installed) & FORBIDDEN_NAMES) - set(expected_preexisting))
    editable_files = [str(p.relative_to(target)) for p in site.rglob("*")
                      if p.name.startswith("__editable__") or p.name.endswith(".egg-link") or p.name == "mdwla"
                      or p.name == "md_wla" and "md-wla" not in expected_preexisting]
    return {"status": "installed_verified_metadata" if run.returncode == 0 and not mismatches and not bad_pth and not bad_links and not unexpected and not forbidden_installed and not editable_files and not file_audit["failures"] and existing_unchanged and not preexisting_version_mismatches else "blocked",
            "uv": str(uv), "uv_sha256": uv_hash, "command": command, "exit_code": run.returncode,
            "stdout": run.stdout, "stderr": run.stderr, "installed_distributions": installed,
            "metadata_mismatches": mismatches, "unexpected_distributions": unexpected,
            "preexisting_distributions": expected_preexisting,
            "preexisting_metadata_and_RECORD_snapshot_unchanged": existing_unchanged,
            "preexisting_version_mismatches": preexisting_version_mismatches,
            "newly_installed_distributions": {r["name"]: installed.get(r["name"]) for r in artifacts},
            "target_pth_files": bad_pth, "target_site_symlinks": bad_links,
            "forbidden_installed_distributions": forbidden_installed, "target_editable_or_mdwla_files": editable_files,
            "file_isolation_audit": file_audit,
            "source_site_not_referenced": not bad_pth and not bad_links and not editable_files,
            "package_imports_executed": False, "source_environment_writes_requested": False}


def prepare_empty_target(target_env, target_site):
    entries = {p.name for p in target_site.iterdir()}
    removed = []
    if entries == {"_virtualenv.pth", "_virtualenv.py"}:
        # Remove uv's bootstrap from only the NEW target without executing it.
        pth = read_regular(target_env, target_site / "_virtualenv.pth")
        if pth not in {b"import _virtualenv", b"import _virtualenv\n"}:
            raise Blocked("unrecognized target virtualenv bootstrap")
        for filename in ("_virtualenv.pth", "_virtualenv.py"):
            data = read_regular(target_env, target_site / filename)
            removed.append({"path": filename, "bytes": len(data),
                            "sha256": hashlib.sha256(data).hexdigest(),
                            "action": "new_target_bootstrap_removed_without_execution"})
        for filename in ("_virtualenv.pth", "_virtualenv.py"):
            (target_site / filename).unlink()
    elif entries:
        raise Blocked("reference site-packages contains preexisting packages or unknown files")
    return removed


def source_metadata_snapshot(env, site):
    """Content/stat witness, read-only; no payload imports or URL values exposed."""
    witness = {"pyvenv_cfg_sha256": hashlib.sha256(read_regular(env, env / "pyvenv.cfg")).hexdigest(),
               "scope": "pyvenv_cfg_and_distribution_METADATA_WHEEL_RECORD_stat_and_RECORD_bytes", "distributions": {}}
    for info in sorted(site.glob("*.dist-info")):
        values = {}
        for name in ("METADATA", "WHEEL", "RECORD"):
            path = info / name
            try:
                observed = path.lstat()
                values[name] = {"bytes": observed.st_size, "mtime_ns": observed.st_mtime_ns,
                                "ctime_ns": observed.st_ctime_ns, "inode": observed.st_ino,
                                "nlink": observed.st_nlink, "mode": observed.st_mode}
                if name == "RECORD":
                    try:
                        values[name]["sha256"] = hashlib.sha256(read_regular(env, path)).hexdigest()
                    except Blocked:
                        values[name]["hash_status"] = "unsafe_record_not_read"
            except FileNotFoundError:
                values[name] = {"missing": True}
        witness["distributions"][info.name] = values
    return witness


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-env", type=Path, required=True)
    parser.add_argument("--target-env", type=Path, required=True)
    parser.add_argument("--pyproject", type=Path, required=True)
    parser.add_argument("--source-receipt", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--install", action="store_true")
    parser.add_argument("--trusted-uv", type=Path)
    parser.add_argument("--include", action="append", default=[], help="Incremental reviewed dependency branch (sympy only)")
    parser.add_argument("--reuse-receipt", type=Path, help="Verified prior installation receipt; avoids rebuilding existing wheels")
    args = parser.parse_args()
    if bool(args.include) != bool(args.reuse_receipt):
        parser.error("--include and --reuse-receipt must be supplied together")
    for key in ("source_env", "target_env", "pyproject", "source_receipt", "output") + (("reuse_receipt",) if args.reuse_receipt else ()):
        value = getattr(args, key)
        if not value.is_absolute() or value != value.resolve():
            parser.error(key + " must be a canonical absolute path")
    if not sys.flags.isolated or not sys.flags.no_site or not sys.dont_write_bytecode:
        parser.error("run with the source interpreter using -I -S -B")
    if Path(sys.executable) != args.source_env / "bin/python":
        parser.error("use the declared source environment interpreter")
    if args.source_env == args.target_env or args.source_env in args.target_env.parents or args.target_env in args.source_env.parents:
        parser.error("source and target environments must be independent")
    if args.source_env in args.output.parents or args.target_env in args.output.parents:
        parser.error("artifact output must be outside both environments")
    if args.output.exists():
        parser.error("immutable recovery output already exists")
    args.output.mkdir(parents=True)
    receipt = {"schema": "wla.deploy.recovered_dependencies.v1", "method": METHOD,
               "original_artifact_hash_known": False, "inference_ready": False,
               "kernel_blockers": [{"name": n, "reason": "known_missing_not_resolved"} for n in ("causal-conv1d", "fla-core", "flash-linear-attention")],
               "deployment_kernel_requirement": "triton==3.7.1",
               "policy": {"network": False, "GPU_allocation": False, "torch_import": False, "md_wla_import": False,
                          "copy_entire_venv": False, "package_entrypoints_executed": False,
                          "source_training_files_modified": False, "runtime_started_with_no_site": True,
                          "source_hardlinks": "allowed_read_only_regular_files_with_original_RECORD_hash_and_bytes_validation",
                          "source_symlinks": "rejected_at_all_path_components",
                          "source_fstat_and_path_stat_stability": "required_before_after_each_read",
                          "artifact_and_target_hardlinks": "forbidden_require_nlink_1_and_source_inode_independence",
                          "PyPI_official_artifact_authentication_claimed": False,
                          "external_document_allowlist": "Sympy only: non-executable .1 files strictly beneath source_env/share/man/man1 mapped to wheel .data/data/share/man/man1",
                          "other_external_paths": "rejected_except_preexisting_bin_script_rule",
                          "pth_payloads": "remain_blocked"}}
    try:
        source = inspect_environment(args.source_env)
        target = inspect_environment(args.target_env)
        if source["site_packages"] == target["site_packages"]:
            raise Blocked("source and target share site-packages")
        site = Path(source["site_packages"])
        source_snapshot_before = source_metadata_snapshot(args.source_env, site)
        receipt["source_environment_before"] = source_snapshot_before
        target_site = Path(target["site_packages"])
        receipt["target_bootstrap_removed"] = [] if args.reuse_receipt else prepare_empty_target(args.target_env, target_site)
        if target_site.parent.name != site.parent.name:
            raise Blocked("source and target Python versions differ")
        receipt["isolation"] = {"source": source, "target_before": target,
                                "target_initially_empty": not bool(args.reuse_receipt), "source_site_absent_from_initial_sys_path": str(site) not in sys.path,
                                "runtime_sys_path_before_packaging": list(sys.path)}
        requirements, provenance = authenticate_requirements(args.pyproject, args.source_receipt)
        receipt["source_authentication"] = provenance
        receipt["root_requirements"] = requirements
        expected_preexisting = {}
        if args.reuse_receipt:
            requirements, expected_preexisting, baseline = incremental_baseline(
                args.reuse_receipt, args.source_env, args.target_env, site, target_site, provenance, args.include)
            receipt["incremental_baseline"] = baseline
            receipt["incremental_root_requirements"] = requirements
        # Explicit exception allowed by the workflow: execute only packaging parsers.
        if "packaging" in sys.modules:
            raise Blocked("packaging was imported before isolated setup")
        sys.path.insert(0, str(site))
        try:
            import packaging.markers
            import packaging.requirements
            import packaging.specifiers
            import packaging.tags
            import packaging.version
            receipt["packaging_parser"] = {"path": packaging.__file__, "version": packaging.__version__,
                                           "explicit_allowlisted_metadata_parser": True}
        finally:
            sys.path.remove(str(site))
        selected, blocked, edges, marker_env, discovery = resolve_closure(args.source_env, site, requirements)
        if args.reuse_receipt and not set(selected).issubset({"sympy", "mpmath"}):
            raise Blocked("incremental branch expanded outside the reviewed Sympy/mpmath scope")
        receipt.update(dependency_edges=edges, marker_environment=marker_env, discovery_rejected=discovery,
                       selected_distributions={name: p["version"] for name, p in selected.items()}, blocked=blocked)
        packages = []
        wheels = args.output / "wheels"
        wheels.mkdir()
        for name, package in sorted(selected.items()):
            print("VERIFY_AND_RECONSTRUCT " + name + "==" + package["version"], flush=True)
            try:
                result = reconstruct(args.source_env, site, package, wheels)
            except (Blocked, OSError, ValueError) as exc:
                result = {"name": name, "original_version": package["version"], "status": "blocked", "reason": str(exc)}
                blocked.append({"name": name, "reason": str(exc)})
            packages.append(result)
            save_new(args.output / (name + ".receipt.json"), result)
        receipt["packages"] = [{k: v for k, v in p.items() if k != "files"} for p in packages]
        triton = selected.get("triton")
        triton_directory_hints = [p.name.removesuffix(".dist-info").split("-", 1)[1] for p in site.glob("triton-*.dist-info")]
        receipt["kernel_blockers"].append({"name": "triton", "required": "3.7.1",
                                          "verified_observed_version": triton["version"] if triton else None,
                                          "unverified_source_dist_info_version_hints": triton_directory_hints,
                                          "reason": "deployment_required_version_unavailable"})
        receipt["dependency_closure_status"] = "blocked" if blocked else "complete_verified"
        if args.reuse_receipt:
            receipt["incremental_dependency_closure_status"] = receipt["dependency_closure_status"]
            residual = [blocker for blocker in receipt["incremental_baseline"]["prior_blockers"]
                        if blocker["name"] not in selected or any(b["name"] == blocker["name"] for b in blocked)]
            receipt["remaining_prior_dependency_blockers"] = residual
            receipt["dependency_closure_status"] = "blocked" if blocked or residual else "complete_verified"
        if args.install:
            if args.trusted_uv is None:
                raise Blocked("--install requires --trusted-uv")
            receipt["installation"] = install_verified(args.trusted_uv, args.target_env, args.source_env, packages,
                                                         expected_preexisting=expected_preexisting)
        else:
            receipt["installation"] = {"status": "not_requested"}
        source_snapshot_after = source_metadata_snapshot(args.source_env, site)
        source_unchanged = source_snapshot_before == source_snapshot_after
        receipt["source_environment_after"] = source_snapshot_after
        target_pth = sorted(str(p.relative_to(args.target_env)) for p in target_site.rglob("*.pth"))
        target_links = sorted(str(p.relative_to(args.target_env)) for p in target_site.rglob("*") if p.is_symlink())
        receipt["isolation"].update({"source_metadata_and_RECORD_snapshot_unchanged": source_unchanged,
                                     "snapshot_does_not_claim_all_source_payload_hashes_verified": True,
                                     "target_after": inspect_environment(args.target_env),
                                     "target_pth_files_after": target_pth, "target_site_links_after": target_links,
                                     "target_distribution_count_after": len(list(target_site.glob("*.dist-info"))),
                                     "target_site_not_referencing_source": not target_pth and not target_links,
                                     "source_site_absent_from_final_sys_path": str(site) not in sys.path,
                                     "both_venvs_share_only_base_interpreter_not_site_packages": source["interpreter_resolved"] == target["interpreter_resolved"]})
        if not source_unchanged or target_pth or target_links:
            raise Blocked("source environment changed or target isolation failed")
        receipt["status"] = ("recovered_and_installed_dependency_subset" if receipt["installation"]["status"] == "installed_verified_metadata"
                             else "recovery_completed_installation_not_verified")
    except (Blocked, OSError, ValueError, KeyError) as exc:
        receipt["status"] = "blocked"
        receipt["fatal_error"] = str(exc)
    receipt_path = args.output / "recovery.receipt.json"
    save_new(receipt_path, receipt)
    print(json.dumps({"status": receipt["status"], "receipt": str(receipt_path),
                      "installation_status": receipt.get("installation", {}).get("status"),
                      "verified_wheels": len([p for p in receipt.get("packages", []) if p["status"] == "reconstructed_verified"]),
                      "blocked": receipt.get("blocked", []), "fatal_error": receipt.get("fatal_error"),
                      "inference_ready": False}, sort_keys=True), flush=True)
    return 0 if receipt["status"] == "recovered_and_installed_dependency_subset" else 1


if __name__ == "__main__":
    raise SystemExit(main())
