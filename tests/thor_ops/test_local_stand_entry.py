"""Local standing entry must preserve foreground gates and never select Thor."""
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[2]


def load_entry():
    specification = importlib.util.spec_from_file_location(
        'local_stand_entry_test', ROOT / 'scripts/md_wla_local_stand.py')
    module = importlib.util.module_from_spec(specification)
    specification.loader.exec_module(module)
    return module


def test_local_standing_selects_persistent_encoder_and_no_planner(tmp_path):
    module = load_entry()
    argv = module.local_native_argv(None, tmp_path, module.entry.DEFAULT_BODY_CONTROL_RUN_ID)
    assert argv[0] == str(module.BINARY)
    assert '/tmp/' not in argv[0]
    assert argv[argv.index('--input-type') + 1] == 'local_standing'
    assert argv[argv.index('--encoder-file') + 1] == str(module.ENCODER)
    assert '--planner-file' not in argv
    assert argv[argv.index('--hand-backend') + 1] == 'none'
    with pytest.raises(ValueError, match='external sessions'):
        module.local_native_argv('a' * 32, tmp_path)


def test_local_standing_cli_retains_existing_explicit_permission_gate():
    module = load_entry()
    parser = module.entry.build_parser()
    assert parser.parse_args([]).permit_controller_start is False
    assert parser.parse_args(['--dry-run']).dry_run is True


def test_native_parser_validation_is_required_before_returning_startup_argv(monkeypatch, tmp_path):
    module = load_entry()
    calls = []

    def validate(argv, **kwargs):
        calls.append(argv)
        assert argv[-1] == '--local-policy-validate-argv'
        return SimpleNamespace(returncode=0, stderr='', stdout=json.dumps({
            'schema': 'md_wla.local_policy_argv.v1', 'passed': True,
            'controller_constructed': False, 'hardware_io': False,
        }))

    monkeypatch.setattr(module.subprocess, 'run', validate)
    argv = module.checked_local_native_argv(None, tmp_path)
    assert len(calls) == 1 and calls[0] == argv + ['--local-policy-validate-argv']
    assert '--local-policy-validate-argv' not in argv
    monkeypatch.setattr(module.subprocess, 'run', lambda *args, **kwargs: SimpleNamespace(
        returncode=1, stdout='', stderr='unsupported input type'))
    with pytest.raises(ValueError, match='unsupported input type'):
        module.checked_local_native_argv(None, tmp_path)
