#!/usr/bin/env bash
# Set up the Python environment for Revo2 control on Jetson Orin.
# Creates a venv at repo-root/.venv and installs the BrainCo Stark SDK + deps.
#
#   bash scripts/setup_env.sh
#
# Notes:
# - bc-stark-sdk 2.0.2 is a native wheel (manylinux_2_31_aarch64); needs glibc>=2.31
#   (Orin R36.5 = 2.35 OK). Matches the pinned SDK submodule (771f211 = v2.0.2).
# - OSS host (install_whl.sh) 404s for 2.0.2; PyPI has it, so we use PyPI.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
VENV="$ROOT/.venv"
SDK_REQ="$ROOT/third_party/brainco-hand-sdk/python/requirements.txt"
LOCK="$ROOT/requirements-lock.txt"

[ -d "$VENV" ] || python3 -m venv "$VENV"
# shellcheck disable=SC1091
. "$VENV/bin/activate"
pip install --upgrade pip

if [ -f "$LOCK" ]; then
  echo ">> installing pinned versions from requirements-lock.txt"
  pip install -r "$LOCK"
else
  echo ">> installing from SDK requirements + bc-stark-sdk==2.0.2 (PyPI)"
  [ -f "$SDK_REQ" ] && pip install -r "$SDK_REQ"
  pip install "bc-stark-sdk==2.0.2"
fi

python - <<PY
from bc_stark_sdk import main_mod as m
print(">> bc-stark-sdk version:", m.get_sdk_version())
print(">> modbus_open present:", hasattr(m, "modbus_open"))
PY
echo ">> env ready. Activate with: source .venv/bin/activate"
