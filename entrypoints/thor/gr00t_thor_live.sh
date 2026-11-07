#!/usr/bin/env bash
# GR00T Thor entry using the independently installed client environment.
set -euo pipefail
root=${MD_WLA_ROOT:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}

instruction=${1:-}
if [ -z "$instruction" ]; then
  echo "usage: bash tools/gr00t_thor_live.sh '<instruction>' [duration_s] [extra args]" >&2
  exit 2
fi
shift
duration=0
if [ $# -gt 0 ] && [[ $1 =~ ^[0-9]+([.][0-9]+)?$ ]]; then
  duration=$1
  shift
fi
python="$root/.venv-gr00t/bin/python"
if [ ! -x "$python" ]; then
  echo "missing GR00T client environment: $python" >&2
  exit 1
fi
cd "$root"
exec "$python" -I -m md_wla_thor.md_wla_thor_start \
  --hand-mapping "$root/tools/md_wla_brainco_hand_mapping.json" \
  --instruction "$instruction" \
  --duration-s "$duration" \
  --accept-host-observed-diagnostic \
  --gr00t-policy-host 127.0.0.1 \
  --gr00t-policy-port 5550 \
  --permit-body-actuation \
  --permit-hand-actuation \
  "$@"
