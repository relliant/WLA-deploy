"""Thor follow must be explicit and preserve the independently pinned baseline."""
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[2]


def load_entry():
    specification = importlib.util.spec_from_file_location('thor_follow_test', ROOT / 'scripts/md_wla_thor_follow.py')
    module = importlib.util.module_from_spec(specification)
    specification.loader.exec_module(module)
    return module


def test_thor_argv_is_distinct_and_preserves_model_and_hand_boundaries(tmp_path):
    module = load_entry()
    argv = module.thor_native_argv(None, tmp_path, module.entry.DEFAULT_BODY_CONTROL_RUN_ID, thor_address='10.42.0.1')
    assert argv[0] == str(module.BINARY)
    assert module.BINARY != module.baseline.BINARY
    assert argv[argv.index('--input-type') + 1] == 'thor_standing'
    assert argv[argv.index('--zmq-host') + 1] == '10.42.0.1'
    assert argv[argv.index('--encoder-file') + 1] == str(module.baseline.ENCODER)
    assert argv[argv.index('--hand-backend') + 1] == 'none'
    with pytest.raises(ValueError):
        module.thor_native_argv('a' * 32, tmp_path)


def test_thor_requires_operator_process_permission_before_model_access(monkeypatch):
    module = load_entry()
    monkeypatch.setattr(module, 'verify_candidate', lambda: pytest.fail('permission check must come first'))
    with pytest.raises(SystemExit) as error:
        module.main([])
    assert error.value.code == 2


def test_thor_native_argument_check_is_full_argv_and_non_actuating(monkeypatch, tmp_path):
    module = load_entry()
    calls = []

    def validate(argv, **kwargs):
        calls.append(argv)
        return SimpleNamespace(returncode=0, stderr='', stdout=json.dumps({
            'schema': 'md_wla.local_policy_argv.v1', 'passed': True,
            'input_type': 'thor_standing', 'controller_constructed': False, 'hardware_io': False,
        }))

    monkeypatch.setattr(module.subprocess, 'run', validate)
    argv = module.checked_thor_native_argv(None, tmp_path)
    assert calls == [argv + ['--local-policy-validate-argv']]
    monkeypatch.setattr(module.subprocess, 'run', lambda *args, **kwargs: SimpleNamespace(
        returncode=1, stderr='unsupported input type', stdout=''))
    with pytest.raises(ValueError, match='unsupported input'):
        module.checked_thor_native_argv(None, tmp_path)
