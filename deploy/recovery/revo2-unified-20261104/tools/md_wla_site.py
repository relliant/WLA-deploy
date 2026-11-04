"""Relocatable robot deployment settings; standard library only."""
import json
import os
from pathlib import Path

ROOT = Path(os.environ.get('MD_WLA_ROOT', str(Path(__file__).resolve().parent.parent))).resolve()


def settings():
    path = ROOT / 'deploy/site.json'
    if not path.is_file():
        return {}
    value = json.loads(path.read_text())
    if not isinstance(value, dict):
        raise ValueError('deploy/site.json must be an object')
    return value
