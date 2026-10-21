"""Synthetic, local-only fixtures for the portable deployment tool.

Nothing here contacts a network, opens a device, imports torch or installs a
dependency. Every test builds its own throwaway trees under tmp_path.
"""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import platform
import subprocess
import sys
import tarfile

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "src" / "md_wla_deploy_kit" / "portable_deployment.py"
spec = importlib.util.spec_from_file_location("portable_deployment", SCRIPT)
deployment = importlib.util.module_from_spec(spec)
spec.loader.exec_module(deployment)

DeploymentError = deployment.DeploymentError


def write(path, data, mode=0o644):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data if isinstance(data, bytes) else data.encode())
    os.chmod(path, mode)
    return path


def make_tar(archive, entries, mode=0o644):
    """entries: mapping of member name -> bytes, or (bytes, kind) for symlinks."""
    with tarfile.open(archive, "w:gz") as handle:
        for name, payload in entries.items():
            if isinstance(payload, tuple):
                info = tarfile.TarInfo(name)
                info.type = tarfile.SYMTYPE
                info.linkname = payload[1]
                info.mode = mode
                handle.addfile(info)
                continue
            data = payload if isinstance(payload, bytes) else payload.encode()
            info = tarfile.TarInfo(name)
            info.size = len(data)
            info.mode = mode
            import io
            handle.addfile(info, io.BytesIO(data))
    return archive


def json_file(path, value):
    write(path, json.dumps(value, indent=2, sort_keys=True) + "\n")
    return path


def entry(source, destination, **flags):
    return {"source": str(source), "destination": destination, **flags}


def run(spec_path, output, **kwargs):
    return deployment.build(str(spec_path), str(output), **kwargs)


@pytest.fixture
def tree(tmp_path):
    root = tmp_path / "source"
    write(root / "code" / "tool.py", "print('hello')\n", mode=0o755)
    write(root / "code" / "nested" / "data.json", "{}\n")
    write(root / "config" / "site.json", '{"robot_host": "configure"}\n')
    (root / "code" / "empty").mkdir(parents=True)
    return root


def basic_spec(tmp_path, tree, output, **extra):
    value = {"name": "demo-package", "platform": {"machine": platform.machine()},
             "entries": [entry(tree / "code", "code"),
                         entry(tree / "config", "config/site")],
             "requirements": {"system": ["matching driver"]},
             "site_config": {"robot_host": "configure-on-target"}}
    value.update(extra)
    return json_file(tmp_path / f"spec-{output.name}.json", value)


def test_build_and_verify_roundtrip(tmp_path, tree):
    output = tmp_path / "package"
    run(basic_spec(tmp_path, tree, output), output)
    manifest = deployment.verify(output)
    assert manifest["name"] == "demo-package"
    assert manifest["format"] == "portable-deployment-v1"
    paths = {record["path"] for record in manifest["files"]}
    assert {"code/tool.py", "code/nested/data.json", "code/empty", "config/site/site.json"} <= paths
    assert (output / "code" / "tool.py").stat().st_mode & 0o777 == 0o755
    assert (output / "manifest.json").is_file()


def test_build_preserves_relative_symlink_inside_selection(tmp_path, tree):
    os.symlink("nested/data.json", tree / "code" / "link.json")
    output = tmp_path / "package"
    run(basic_spec(tmp_path, tree, output), output)
    deployment.verify(output)
    link = output / "code" / "link.json"
    assert link.is_symlink()
    assert os.readlink(link) == "nested/data.json"


def test_build_rejects_symlink_outside_selection_unless_dereferenced(tmp_path, tree):
    outside = write(tmp_path / "outside.txt", "external\n")
    os.symlink(outside, tree / "code" / "external.txt")
    output = tmp_path / "package"
    with pytest.raises(DeploymentError, match="external/unselected source symlink"):
        run(basic_spec(tmp_path, tree, output), output)
    assert not output.exists()
    spec = basic_spec(tmp_path, tree, tmp_path / "package2",
                      entries=[entry(tree / "code", "code", dereference=True)])
    run(spec, tmp_path / "package2")
    deployment.verify(tmp_path / "package2")
    assert (tmp_path / "package2" / "code" / "external.txt").read_text() == "external\n"


def test_build_hardlinks_only_immutable_large_files(tmp_path, tree):
    write(tree / "code" / "large.bin", b"x" * 4096)
    write(tree / "code" / "small.bin", b"y" * 16)
    output = tmp_path / "package"
    run(basic_spec(tmp_path, tree, output), output, hardlink_min_bytes=1024)
    large = output / "code" / "large.bin"
    small = output / "code" / "small.bin"
    assert os.stat(large).st_ino != os.stat(tree / "code" / "large.bin").st_ino
    assert os.stat(small).st_ino != os.stat(tree / "code" / "small.bin").st_ino
    assert large.read_bytes() == (tree / "code" / "large.bin").read_bytes()
    spec = basic_spec(tmp_path, tree, tmp_path / "package2", entries=[
        entry(tree / "code", "code", immutable=True)])
    run(spec, tmp_path / "package2", hardlink_min_bytes=1024)
    deployment.verify(tmp_path / "package2")
    assert os.stat(tmp_path / "package2" / "code" / "large.bin").st_ino == \
        os.stat(tree / "code" / "large.bin").st_ino
    assert os.stat(tmp_path / "package2" / "code" / "small.bin").st_ino != \
        os.stat(tree / "code" / "small.bin").st_ino
    assert (tree / "code" / "large.bin").stat().st_mode & 0o777 == 0o644


def test_build_keeps_public_certificate_and_drops_private_key_names(tmp_path, tree):
    write(tree / "code" / "ca.pem", "-----BEGIN CERTIFICATE-----\nMIIB\n-----END CERTIFICATE-----\n")
    write(tree / "code" / "server-private.pem", b"irrelevant")
    write(tree / "code" / "id_ed25519", b"irrelevant")
    output = tmp_path / "package"
    run(basic_spec(tmp_path, tree, output), output)
    manifest = deployment.verify(output)
    paths = {record["path"] for record in manifest["files"]}
    assert "code/ca.pem" in paths
    assert "code/server-private.pem" not in paths
    assert "code/id_ed25519" not in paths


def test_build_rejects_private_key_material_in_named_certificate(tmp_path, tree):
    write(tree / "code" / "bundle.pem", "-----BEGIN PRIVATE KEY-----\nMIIB\n-----END PRIVATE KEY-----\n")
    output = tmp_path / "package"
    with pytest.raises(DeploymentError, match="private key material"):
        run(basic_spec(tmp_path, tree, output), output)
    assert not output.exists()


def test_build_rejects_secret_metadata_keys(tmp_path, tree):
    output = tmp_path / "package"
    spec = json_file(tmp_path / "secret.json",
                     {"name": "demo", "entries": [entry(tree / "code", "code")],
                      "site_config": {"robot_password": "nope"}})
    with pytest.raises(DeploymentError, match="credential metadata key"):
        run(spec, output)
    assert not output.exists()


def test_build_rejects_private_key_text_in_metadata(tmp_path, tree):
    output = tmp_path / "package"
    spec = json_file(tmp_path / "secret2.json",
                     {"name": "demo", "entries": [entry(tree / "code", "code")],
                      "requirements": {"note": "-----BEGIN PRIVATE KEY-----"}})
    with pytest.raises(DeploymentError, match="private key material"):
        run(spec, output)


def test_build_rejects_duplicate_json_keys(tmp_path, tree):
    spec = tmp_path / "duplicate.json"
    write(spec, '{"name": "a", "name": "b", "entries": []}\n')
    with pytest.raises(DeploymentError, match="duplicate JSON key"):
        run(spec, tmp_path / "package")


def test_build_rejects_overlapping_and_missing_selections(tmp_path, tree):
    output = tmp_path / "package"
    spec = json_file(tmp_path / "overlap.json", {"name": "demo", "entries": [
        entry(tree / "code", "code"), entry(tree / "code" / "nested", "code/nested")]})
    with pytest.raises(DeploymentError, match="overlapping destinations"):
        run(spec, output)
    assert not output.exists()
    missing = json_file(tmp_path / "missing.json", {"name": "demo", "entries": [
        entry(tree / "does-not-exist", "code")]})
    with pytest.raises(DeploymentError, match="missing source"):
        run(missing, output)
    empty = json_file(tmp_path / "empty.json", {"name": "demo"})
    with pytest.raises(DeploymentError, match="at least one entry or component"):
        run(empty, output)


def test_build_rejects_output_inside_selected_source(tmp_path, tree):
    output = tree / "code" / "package"
    with pytest.raises(DeploymentError, match="output cannot be inside a selected source"):
        run(basic_spec(tmp_path, tree, output), output)
    assert not output.exists()


def test_build_rejects_existing_output_and_reserved_paths(tmp_path, tree):
    output = tmp_path / "package"
    output.mkdir()
    with pytest.raises(DeploymentError, match="output already exists"):
        run(basic_spec(tmp_path, tree, output), output)
    spec = json_file(tmp_path / "reserved.json", {"name": "demo", "entries": [
        entry(tree / "code", "manifest.json")]})
    with pytest.raises(DeploymentError, match="reserved/excluded mapping"):
        run(spec, tmp_path / "package2")


def test_build_copies_components_without_extracting(tmp_path, tree):
    archive = make_tar(tmp_path / "component.tar.gz", {"payload/data.bin": b"payload"})
    output = tmp_path / "package"
    spec = json_file(tmp_path / "component.json", {"name": "demo", "components": [
        {"path": str(archive), "destination": "components/component.tar.gz"}]})
    run(spec, output)
    deployment.verify(output)
    assert (output / "components" / "component.tar.gz").read_bytes() == archive.read_bytes()
    assert not (output / "components" / "payload").exists()


def test_build_rejects_component_with_excluded_member(tmp_path):
    archive = make_tar(tmp_path / "dirty.tar.gz",
                       {"runtime/pyvenv.cfg": "version = 3.12.3\n", "runtime/.cache/creds": b"x"})
    spec = json_file(tmp_path / "dirty.json", {"name": "demo", "components": [
        {"path": str(archive), "destination": "components/dirty.tar.gz"}]})
    with pytest.raises(DeploymentError, match="excluded cache/credential path"):
        run(spec, tmp_path / "package")
    assert not (tmp_path / "package").exists()


def test_build_rejects_non_archive_component(tmp_path, tree):
    spec = json_file(tmp_path / "notar.json", {"name": "demo", "components": [
        {"path": str(tree / "code" / "tool.py"), "destination": "components/tool.py"}]})
    with pytest.raises((DeploymentError, tarfile.TarError)):
        run(spec, tmp_path / "package")


def test_verify_detects_tampering(tmp_path, tree):
    output = tmp_path / "package"
    run(basic_spec(tmp_path, tree, output), output)
    deployment.verify(output)
    (output / "code" / "nested" / "data.json").write_text('{"changed": true}\n')
    with pytest.raises(DeploymentError, match="integrity mismatch"):
        deployment.verify(output)
    (output / "code" / "nested" / "data.json").write_text("{}\n")
    deployment.verify(output)
    write(output / "code" / "extra.txt", "unlisted\n")
    with pytest.raises(DeploymentError, match="integrity mismatch"):
        deployment.verify(output)
    (output / "code" / "extra.txt").unlink()
    os.chmod(output / "code" / "tool.py", 0o600)
    with pytest.raises(DeploymentError, match="integrity mismatch"):
        deployment.verify(output)


def test_verify_rejects_non_package_and_unsafe_manifest(tmp_path, tree):
    output = tmp_path / "package"
    run(basic_spec(tmp_path, tree, output), output)
    with pytest.raises(DeploymentError, match="package must be a real directory"):
        deployment.verify(tmp_path / "absent")
    manifest = json.loads((output / "manifest.json").read_text())
    manifest["site_config"] = {"robot_token": "leak"}
    (output / "manifest.json").write_text(json.dumps(manifest, indent=2, sort_keys=True))
    with pytest.raises(DeploymentError, match="credential metadata key"):
        deployment.verify(output)
    manifest["site_config"] = {}
    manifest["files"] = manifest["files"][:-1]
    (output / "manifest.json").write_text(json.dumps(manifest, indent=2, sort_keys=True))
    with pytest.raises(DeploymentError, match="integrity mismatch"):
        deployment.verify(output)


def test_extract_files_restores_a_plain_selected_tree(tmp_path):
    archive = make_tar(tmp_path / "runtime.tar.gz", {
        "home/user/native/bin/controller": b"#!/bin/sh\nexit 0\n",
        "home/user/native/README": b"native\n",
        "home/user/native/link": (None, "README"),
        "home/other/ignored": b"nope\n",
    })
    destination = tmp_path / "restored"
    deployment.extract_files(str(archive), "home/user/native", str(destination))
    assert (destination / "README").read_text() == "native\n"
    assert (destination / "bin" / "controller").read_text() == "#!/bin/sh\nexit 0\n"
    assert os.readlink(destination / "link") == "README"
    assert not (destination / "ignored").exists()
    assert not (destination / "manifest.json").exists()
    with pytest.raises(DeploymentError, match="destination already exists"):
        deployment.extract_files(str(archive), "home/user/native", str(destination))


def test_extract_files_rejects_missing_prefix_and_escaping_links(tmp_path):
    archive = make_tar(tmp_path / "runtime.tar.gz", {"home/user/native/README": b"x\n"})
    with pytest.raises(DeploymentError, match="no files under source-prefix"):
        deployment.extract_files(str(archive), "home/user/absent", str(tmp_path / "one"))
    escaping = make_tar(tmp_path / "escaping.tar.gz", {
        "home/user/native/escape": (None, "../../../../etc/passwd")})
    with pytest.raises(DeploymentError, match="escaping archive symlink"):
        deployment.extract_files(str(escaping), "home/user/native", str(tmp_path / "two"))
    setuid = make_tar(tmp_path / "setuid.tar.gz", {"home/user/native/suid": b"x"}, mode=0o4755)
    with pytest.raises(DeploymentError, match="setuid/setgid archive entry"):
        deployment.extract_files(str(setuid), "home/user/native", str(tmp_path / "three"))


def test_extract_files_rejects_private_key_material(tmp_path):
    private = make_tar(tmp_path / "private.tar.gz", {
        "home/user/native/key.pem": "-----BEGIN PRIVATE KEY-----\nMIIB\n-----END PRIVATE KEY-----\n"})
    with pytest.raises(DeploymentError, match="private key material"):
        deployment.extract_files(str(private), "home/user/native", str(tmp_path / "out"))


def captured_venv(tmp_path, name="runtime.tar.gz", version_key="version"):
    """A minimal same-interpreter venv snapshot with a relocated .pth reference."""
    version = f"{sys.version_info[0]}.{sys.version_info[1]}.{sys.version_info[2]}"
    directory = f"python{sys.version_info[0]}.{sys.version_info[1]}"
    prefix = "home/user/.venv"
    payload = {
        f"{prefix}/pyvenv.cfg":
            f"home = /usr/bin\ninclude-system-site-packages = false\n"
            f"{version_key} = {version}\nexecutable = /usr/bin/python{version[:3]}\n",
        f"{prefix}/lib/{directory}/site-packages/extra/__init__.py": b"VALUE = 1\n",
        f"{prefix}/lib/{directory}/site-packages/demo.pth":
            f"/home/user/.venv/lib/{directory}/site-packages/extra\n",
        f"{prefix}/bin/demo-tool":
            f"#!/home/user/.venv/bin/python\nimport sys\nsys.exit(0)\n",
    }
    archive = make_tar(tmp_path / name, payload)
    return archive, prefix, directory


def test_restore_runtime_relocates_and_validates(tmp_path):
    archive, prefix, directory = captured_venv(tmp_path)
    destination = tmp_path / "new" / ".venv"
    info = deployment.restore_runtime(archive, prefix, destination, sys.executable,
                                      sys.implementation.cache_tag,
                                      expected_machine=platform.machine())
    assert info["machine"] == platform.machine()
    assert (destination / "pyvenv.cfg").is_file()
    assert str(destination) in (destination / "pyvenv.cfg").read_text()
    assert ".venv.restore-" not in (destination / "pyvenv.cfg").read_text()
    assert "/home/user/.venv" not in (destination / "pyvenv.cfg").read_text()
    site = destination / "lib" / directory / "site-packages"
    assert (site / "extra" / "__init__.py").read_text() == "VALUE = 1\n"
    assert (site / "demo.pth").read_text().strip() == str(site / "extra")
    tool = destination / "bin" / "demo-tool"
    assert tool.read_text().startswith(f"#!{destination}/bin/python\n")
    assert (destination / "bin" / "python").exists()
    with pytest.raises(DeploymentError, match="destination already exists"):
        deployment.restore_runtime(archive, prefix, destination, sys.executable,
                                   sys.implementation.cache_tag,
                                   expected_machine=platform.machine())


def test_restore_runtime_rejects_wrong_abi_machine_and_dirty_site_packages(tmp_path):
    archive, prefix, _ = captured_venv(tmp_path)
    with pytest.raises(DeploymentError, match="architecture mismatch"):
        deployment.restore_runtime(archive, prefix, tmp_path / "abi", sys.executable,
                                   sys.implementation.cache_tag, expected_machine="aarch64")
    with pytest.raises(DeploymentError, match="Python ABI mismatch"):
        deployment.restore_runtime(archive, prefix, tmp_path / "tag", sys.executable,
                                   "cpython-999", expected_machine=platform.machine())
    system_site = make_tar(tmp_path / "system.tar.gz", {
        "home/user/.venv/pyvenv.cfg":
            "home = /usr/bin\ninclude-system-site-packages = true\n"
            f"version = {sys.version_info[0]}.{sys.version_info[1]}.{sys.version_info[2]}\n"})
    with pytest.raises(DeploymentError, match="uncaptured system site-packages"):
        deployment.restore_runtime(system_site, prefix, tmp_path / "system", sys.executable,
                                   sys.implementation.cache_tag, expected_machine=platform.machine())


def test_restore_runtime_accepts_uv_version_info_and_rejects_a_wrong_one(tmp_path):
    archive, prefix, _ = captured_venv(tmp_path, name="uv.tar.gz", version_key="version_info")
    deployment.restore_runtime(archive, prefix, tmp_path / "uv", sys.executable,
                               sys.implementation.cache_tag, expected_machine=platform.machine())
    assert (tmp_path / "uv" / "pyvenv.cfg").is_file()
    stale = make_tar(tmp_path / "stale.tar.gz", {
        "home/user/.venv/pyvenv.cfg":
            "home = /usr/bin\ninclude-system-site-packages = false\nversion_info = 1.2.3\n"})
    with pytest.raises(DeploymentError, match="captured Python version mismatch"):
        deployment.restore_runtime(stale, prefix, tmp_path / "stale", sys.executable,
                                   sys.implementation.cache_tag, expected_machine=platform.machine())


def test_restore_runtime_requires_explicit_relocation_for_external_pth(tmp_path):
    archive, prefix, directory = captured_venv(tmp_path, name="external.tar.gz")
    external = tmp_path / "external-site"
    external.mkdir()
    with tarfile.open(archive, "r:gz") as known:
        members = known.getmembers()
    rewritten = tmp_path / "rewritten.tar.gz"
    with tarfile.open(rewritten, "w:gz") as handle, tarfile.open(archive, "r:gz") as source:
        for member in members:
            stream = source.extractfile(member) if member.isfile() else None
            data = stream.read() if stream is not None else None
            if member.name.endswith("demo.pth"):
                data = b"/external/site-packages\n"
                member.size = len(data)
            handle.addfile(member, __import__("io").BytesIO(data) if data is not None else None)
    with pytest.raises(DeploymentError, match="explicit existing relocation"):
        deployment.restore_runtime(rewritten, prefix, tmp_path / "blocked", sys.executable,
                                   sys.implementation.cache_tag, expected_machine=platform.machine())
    relocations = json_file(tmp_path / "relocations.json", {"/external/site-packages": str(external)})
    deployment.restore_runtime(rewritten, prefix, tmp_path / "allowed", sys.executable,
                               sys.implementation.cache_tag, expected_machine=platform.machine(),
                               relocations_path=relocations)
    assert (tmp_path / "allowed" / "lib" / directory / "site-packages" / "demo.pth").exists()


def git_repository(tmp_path):
    repository = tmp_path / "repo"
    repository.mkdir()
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env.update(GIT_AUTHOR_NAME="test", GIT_AUTHOR_EMAIL="test@example.invalid",
               GIT_COMMITTER_NAME="test", GIT_COMMITTER_EMAIL="test@example.invalid")
    for command in (["init", "--quiet", "--initial-branch=main"],
                    ["add", "-A"], ["commit", "--quiet", "-m", "one"]):
        if command[0] == "add":
            write(repository / "file.txt", "one\n")
        subprocess.run(["git", "-C", str(repository), *command], check=True, env=env,
                       capture_output=True)
    head = subprocess.run(["git", "-C", str(repository), "rev-parse", "HEAD"], check=True,
                          capture_output=True, text=True).stdout.strip()
    return repository, head, env


def test_validate_git_bundle_accepts_full_head_bundle(tmp_path):
    repository, head, env = git_repository(tmp_path)
    bundle = tmp_path / "control.bundle"
    subprocess.run(["git", "-C", str(repository), "bundle", "create", str(bundle), "HEAD"],
                   check=True, env=env, capture_output=True)
    assert bundle.read_bytes().startswith(b"# v2 git bundle\n")
    assert deployment.validate_git_bundle(bundle) == head
    assert deployment.validate_git_bundle(bundle, head) == head
    with pytest.raises(DeploymentError, match="differs from requested source revision"):
        deployment.validate_git_bundle(bundle, "0" * 40)
    with pytest.raises(DeploymentError, match="full 40- or 64-character object ID"):
        deployment.validate_git_bundle(bundle, "abc")


def test_validate_git_bundle_rejects_thin_and_damaged_payloads(tmp_path):
    repository, _, env = git_repository(tmp_path)
    write(repository / "file.txt", "two\n")
    subprocess.run(["git", "-C", str(repository), "commit", "--quiet", "-am", "two"],
                   check=True, env=env, capture_output=True)
    thin = tmp_path / "thin.bundle"
    subprocess.run(["git", "-C", str(repository), "bundle", "create", str(thin), "HEAD~1..HEAD"],
                   check=True, env=env, capture_output=True)
    with pytest.raises(DeploymentError, match="requires external prerequisite commits"):
        deployment.validate_git_bundle(thin)
    full = tmp_path / "full.bundle"
    subprocess.run(["git", "-C", str(repository), "bundle", "create", str(full), "HEAD"],
                   check=True, env=env, capture_output=True)
    truncated = tmp_path / "truncated.bundle"
    truncated.write_bytes(full.read_bytes()[:9])
    with pytest.raises(DeploymentError):
        deployment.validate_git_bundle(truncated)
    header_only = tmp_path / "header.bundle"
    header_only.write_bytes(b"# v2 git bundle\n")
    with pytest.raises(DeploymentError, match="incomplete or requires external prerequisite"):
        deployment.validate_git_bundle(header_only)
    not_a_bundle = write(tmp_path / "plain.txt", "not a bundle\n")
    with pytest.raises(DeploymentError, match="Invalid Git bundle header"):
        deployment.validate_git_bundle(not_a_bundle)


def test_capture_spec_is_validated_before_any_connection(tmp_path):
    output = tmp_path / "component.tar.gz"
    overlapping = json_file(tmp_path / "overlap.json", {"paths": ["/home/user", "/home/user/a"]})
    with pytest.raises(DeploymentError, match="overlapping capture root"):
        deployment.capture("host", str(overlapping), str(output))
    excluded = json_file(tmp_path / "excluded.json", {"paths": ["/home/user/.ssh"]})
    with pytest.raises(DeploymentError, match="excluded capture root"):
        deployment.capture("host", str(excluded), str(output))
    relative_root = json_file(tmp_path / "relative.json", {"paths": ["home/user"]})
    with pytest.raises(DeploymentError, match="expected an absolute path"):
        deployment.capture("host", str(relative_root), str(output))
    unsorted = json_file(tmp_path / "unsorted.json", {"paths": ["/tmp/x"], "host": "y"})
    with pytest.raises(DeploymentError, match="nonempty paths list"):
        deployment.capture("host", str(unsorted), str(output))
    unsafe_host = json_file(tmp_path / "host.json", {"paths": ["/tmp/x"]})
    with pytest.raises(DeploymentError, match="safe SSH alias"):
        deployment.capture("host; rm -rf /", str(unsafe_host), str(output))
    assert not output.exists()


def test_relative_and_absolute_path_guards():
    for bad in ("", "/absolute", "a/../b", "a//b", "a/./b", "a\\b"):
        with pytest.raises(DeploymentError):
            deployment.relative(bad)
    assert deployment.relative("a/b").as_posix() == "a/b"
    for bad in ("relative/path", "/a/../b", "/a\0b"):
        with pytest.raises(DeploymentError):
            deployment.absolute(bad)
    assert str(deployment.absolute("/a/b")) == "/a/b"


def test_scan_is_stable_and_records_hashes(tmp_path, tree):
    output = tmp_path / "package"
    run(basic_spec(tmp_path, tree, output), output)
    first = deployment.scan(output)
    second = deployment.scan(output)
    assert first == second
    record = next(item for item in first if item["path"] == "code/nested/data.json")
    assert record["type"] == "file"
    assert record["sha256"] == hashlib.sha256(b"{}\n").hexdigest()
    assert record["size"] == 3
