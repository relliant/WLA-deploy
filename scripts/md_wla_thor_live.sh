#!/usr/bin/env bash
# Minimal Thor live entry: the deployed Revo2 bundle, both actuation permits and
# the pinned hand controller id are fixed here, so the operator only types the
# instruction (and optionally a duration).
#
#   bash tools/md_wla_thor_live.sh '<instruction>'
#   bash tools/md_wla_thor_live.sh '<instruction>' 110
#   bash tools/md_wla_thor_live.sh '<instruction>' 110 --observation-lease-ms 800
#
# The permits are spelled out on purpose: they are the operator's consent for the
# body stream and the hands, so they live in a reviewed file instead of being
# implied by a convenience flag. Anything after the instruction and duration is
# forwarded verbatim to md_wla_thor_start.py. Run it on Thor; it activates the
# bridge environment itself and needs no other setup.
set -euo pipefail
root=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)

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
echo "[live] bundle=releases/md_wla-revo2-job65887-step2200/bundle duration=${duration}s extra=${*:-none}" >&2
exec python tools/run_entry.py md_wla_thor_start.py \
  --bundle releases/md_wla-revo2-job65887-step2200/bundle \
  --instruction "$instruction" \
  --duration-s "$duration" \
  --accept-host-observed-diagnostic \
  --permit-body-actuation \
  --permit-hand-actuation \
  --hand-controller-id pico-revo2-policy-r1 \
  "$@"
