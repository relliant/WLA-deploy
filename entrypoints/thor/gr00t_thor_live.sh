#!/usr/bin/env bash
# GR00T Thor entry using the independently installed client environment.
set -euo pipefail
script_dir=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
source_layout=false
if [ -d "$script_dir/../../src/md_wla_thor" ]; then
  source_root=$(cd "$script_dir/../.." && pwd)
  source_layout=true
else
  source_root=$(cd "$script_dir/.." && pwd)
fi
root=${MD_WLA_ROOT:-$source_root}
if [ ! -d "$root" ]; then
  echo "MD_WLA_ROOT is not an existing directory: $root" >&2
  exit 1
fi
export MD_WLA_ROOT=$root
if $source_layout && [ -z "${MD_WLA_SOURCE_ROOT:-}" ]; then
  export MD_WLA_SOURCE_ROOT=$source_root
fi

instruction=${1:-}
if [ -z "$instruction" ]; then
  echo "usage: bash gr00t_thor_live.sh '<instruction>' [duration_s] [extra args]" >&2
  exit 2
fi
shift
duration=0
if [ $# -gt 0 ] && [[ $1 =~ ^[0-9]+([.][0-9]+)?$ ]]; then
  duration=$1
  shift
fi
python=${MD_WLA_GR00T_PYTHON:-}
if [ -z "$python" ]; then
  for candidate in "$root/.venv-md-wla-gr00t-client/bin/python" \
                   "$root/.venv-gr00t/bin/python"; do
    if [ -x "$candidate" ]; then python=$candidate; break; fi
  done
fi
if [ -z "$python" ] || [ ! -x "$python" ]; then
  echo "missing GR00T client interpreter; set MD_WLA_GR00T_PYTHON or create $root/.venv-md-wla-gr00t-client" >&2
  exit 1
fi
mapping=${MD_WLA_HAND_MAPPING:-}
if [ -z "$mapping" ]; then
  if [ -f "$source_root/deploy/logs/diagnose/md_wla_brainco_hand_mapping.json" ]; then
    mapping=$source_root/deploy/logs/diagnose/md_wla_brainco_hand_mapping.json
  else
    mapping=$root/tools/md_wla_brainco_hand_mapping.json
  fi
fi
if [ ! -f "$mapping" ]; then
  echo "confirmed hand mapping is missing: $mapping (set MD_WLA_HAND_MAPPING)" >&2
  exit 1
fi
exec "$python" -I -m md_wla_thor.md_wla_thor_start \
  --hand-mapping "$mapping" \
  --instruction "$instruction" \
  --duration-s "$duration" \
  --accept-host-observed-diagnostic \
  --gr00t-policy-host 127.0.0.1 \
  --gr00t-policy-port 5550 \
  --permit-body-actuation \
  --permit-hand-actuation \
  "$@"
