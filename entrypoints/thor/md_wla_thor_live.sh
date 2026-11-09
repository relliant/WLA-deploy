#!/usr/bin/env bash
# Minimal Thor live entry. Safety-relevant permits remain explicit below.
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
  echo "usage: bash md_wla_thor_live.sh '<instruction>' [duration_s] [extra args]" >&2
  exit 2
fi
shift
duration=0
if [ $# -gt 0 ] && [[ $1 =~ ^[0-9]+([.][0-9]+)?$ ]]; then
  duration=$1
  shift
fi

# New checkout environment first; retain the deployed bridge name as fallback.
python=${MD_WLA_THOR_PYTHON:-}
if [ -z "$python" ]; then
  for candidate in "$root/.venv-md-wla-thor-bridge/bin/python" \
                   "$root/.venv-md_wla-bridge/bin/python"; do
    if [ -x "$candidate" ]; then python=$candidate; break; fi
  done
fi
if [ -z "$python" ] || [ ! -x "$python" ]; then
  echo "missing Thor bridge interpreter; set MD_WLA_THOR_PYTHON or create $root/.venv-md-wla-thor-bridge" >&2
  exit 1
fi
bundle=${MD_WLA_BUNDLE:-}
if [ -z "$bundle" ]; then
  echo "MD_WLA_BUNDLE must name the installed model bundle" >&2
  exit 1
fi
echo "[live] bundle=${bundle} duration=${duration}s extra=${*:-none}" >&2
exec "$python" -I -m md_wla_thor.md_wla_thor_start \
  --bundle "$bundle" \
  --instruction "$instruction" \
  --duration-s "$duration" \
  --accept-host-observed-diagnostic \
  --permit-body-actuation \
  --permit-hand-actuation \
  "$@"
