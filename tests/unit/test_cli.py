from contextlib import redirect_stderr, redirect_stdout
import io
import json
import subprocess
import sys
import os
from pathlib import Path

TEST_ENV = {**os.environ, "PYTHONPATH": str(Path(__file__).parents[2] / "src")}

import pytest

from md_wla_deploy.cli import main
from md_wla_deploy.io import atomic_json, read_json
from md_wla_deploy.resolve import resolve


def call(argv):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = main(argv)
    return code, out.getvalue(), err.getvalue()


def test_help_and_empty_registry(tmp_path):
    code, out, _ = call(["--root", str(tmp_path), "checkpoints", "list"])
    assert code == 0 and json.loads(out)["result"]["checkpoints"] == []
    result = subprocess.run([sys.executable, "-m", "md_wla_deploy.cli", "--help"], capture_output=True, text=True, env=TEST_ENV)
    assert result.returncode == 0 and "recorded" not in result.stderr


@pytest.mark.parametrize("argv", [[], ["unknown"], ["checkpoints", "register"]])
def test_errors_are_structured(argv):
    code, _, err = call(argv)
    assert code == 2 and json.loads(err)["code"] == 2


def test_missing_asset_error(tmp_path):
    code, _, err = call(["checkpoints", "inspect", "--bundle", str(tmp_path / "missing")])
    assert code == 3 and json.loads(err)["status"] == "error"


def test_inspection_output_is_exclusive(tmp_path, bundle_factory):
    bundle = bundle_factory()
    output = tmp_path / "inspection.json"
    args = ["checkpoints", "inspect", "--bundle", str(bundle), "--output", str(output)]
    code, out, _ = call(args)
    assert code == 0
    assert json.loads(out)["result"]["scope"] == "metadata"
    assert read_json(output)["source_provenance_verified"] is False
    old = output.read_bytes()
    code, _, _ = call(args)
    assert code == 2 and output.read_bytes() == old


def test_gpu_and_switch_capabilities_fail_closed(tmp_path, deployment):
    registry, *_ = deployment
    run = tmp_path / "run"
    resolve(registry.root, "test-a", "runtime-a", "cpu-test", run)
    code, _, err = call(["serve", "--run", str(run), "--no-robot"])
    assert code == 6 and "blocked" in json.loads(err)["reason"]
    assert not (run / "attempts").exists()
    code, _, _ = call(["switch", "--from-run", str(run), "--to-run", str(run), "--no-robot"])
    assert code == 5
    code, _, _ = call(["checkpoints", "import", "--id", "any", "--runtime", "any", "--checkpoint", str(tmp_path)])
    assert code == 5


def test_import_tree_is_cpu_safe():
    script = '''import sys
from md_wla_deploy import cli, schemas, registry, resolve, verify
assert not any(n == 'torch' or n.startswith('torch.') or n == 'md_wla' or n.startswith('md_wla.') for n in sys.modules)
'''
    result = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, env=TEST_ENV)
    assert result.returncode == 0, result.stderr


def test_full_probe_fails_before_execution_for_bad_runtime(tmp_path, deployment):
    from md_wla_deploy.verify import verify
    from md_wla_deploy.errors import DeployError, Code
    registry, *_ = deployment
    run = tmp_path / "run"
    resolve(registry.root, "test-a", "runtime-a", "cpu-test", run)
    with pytest.raises(DeployError) as exc:
        verify(run, scope="full")
    assert exc.value.code == Code.INTEGRITY
    evidence = list((run / "verifications").glob("*/report.json"))
    assert len(evidence) == 1 and read_json(evidence[0])["passed"] is False


def test_legacy_delivery_files_not_modified():
    # Check the known legacy bundle identity, without hashing weights or invoking its venv.
    from md_wla_deploy.io import sha256
    root = Path(__file__).parents[2]
    manifest = root / "bundles/b1-step5000-b21d320938/bundle.json"
    if manifest.exists():
        assert sha256(manifest) == "834186073415f36bd74764b0555f6bc4bb40333e70f302762e86faeac6c6cb8d"
