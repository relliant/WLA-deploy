#!/usr/bin/env bash
# Minimal Thor live entry: the deployed Revo2 bundle and both actuation permits
# are fixed here, so the operator only types the instruction (and optionally a
# duration).
#
#   bash tools/md_wla_thor_live.sh '<instruction>'
#   bash tools/md_wla_thor_live.sh '<instruction>' 110
#   bash tools/md_wla_thor_live.sh '<instruction>' 110 --observation-lease-ms 800
#   MD_WLA_BUNDLE=releases/md_wla-revo2-job76385-step1000/bundle \
#     bash tools/md_wla_thor_live.sh '<instruction>' 0
#
# The permits are spelled out on purpose: they are the operator's consent for the
# body stream and the hands, so they live in a reviewed file instead of being
# implied by a convenience flag. Anything after the instruction and duration is
# forwarded verbatim to md_wla_thor_start.py. Run it on Thor; it activates the
# bridge environment itself and needs no other setup.
#
# The bundle is the one exception: it names which trained model this run drives,
# so it changes whenever the model service changes. It stays a reviewed default
# and is overridden per run with MD_WLA_BUNDLE instead of being edited here. A
# run whose bundle differs from the model service's receipt is refused by the
# bridge before any action is published, so this can never silently pair a
# policy with another model's normalization.
set -euo pipefail
root=${MD_WLA_ROOT:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}

instruction=${1:-}
if [ -z "$instruction" ]; then
  echo "usage: bash tools/md_wla_thor_live.sh '<instruction>' [duration_s] [extra args]" >&2
  exit 2
fi
shift
duration=0
if [ $# -gt 0 ] && [[ $1 =~ ^[0-9]+([.][0-9]+)?$ ]]; then
  duration=$1
  shift
fi

cd "$root"
# shellcheck disable=SC1091
source .venv-md_wla-bridge/bin/activate
bundle=${MD_WLA_BUNDLE:-releases/md_wla-revo2-job76639-step540/bundle}
echo "[live] bundle=${bundle} duration=${duration}s extra=${*:-none}" >&2
exec python tools/run_entry.py md_wla_thor_start.py \
  --bundle "$bundle" \
  --instruction "$instruction" \
  --duration-s "$duration" \
  --accept-host-observed-diagnostic \
  --permit-body-actuation \
  --permit-hand-actuation \
  "$@"
