#!/usr/bin/env bash
# Install a freshly built protocol-v4 controller into assets/native-controller.
#
# Run this ON THE ROBOT. It refuses to swap anything until the staged binary
# resolves its libraries from its own lib/ directory and still passes both
# no-device checks. The previous controller is kept as
# assets/native-controller-rollback-<UTC date>, so the swap is reversible.
#
#   bash install-native-v4.sh /tmp/md_wla-native-20261026-telemetry
#
# Why the staging step exists: CMake writes the build tree's dependency
# directories into RUNPATH, so a binary copied straight out of /tmp stops
# resolving libddsc once /tmp is cleaned. patchelf rewrites that RUNPATH to
# $ORIGIN/lib, which is the only path that survives relocation.
set -euo pipefail

BUILD_DIR="${1:?usage: install-native-v4.sh <build dir under /tmp/md_wla-native-*>}"
DEPLOY=/home/unitree/lsy/md_wla_deploy
ASSETS="$DEPLOY/assets"
SONIC="$ASSETS/sonic"
STAGE="$ASSETS/native-controller-v4-staging"
BACKUP="$ASSETS/native-controller-rollback-$(date -u +%Y%m%d)"
NEW_BIN="$BUILD_DIR/sonic-controller/target/release/g1_deploy_onnx_ref"

fail() { echo "REFUSED: $*" >&2; exit 1; }

[ -x "$NEW_BIN" ] || fail "no built binary at $NEW_BIN"
[ -f "$SONIC/model_decoder.onnx" ] || fail "missing decoder under $SONIC"
[ -f "$SONIC/model_encoder.onnx" ] || fail "missing encoder under $SONIC"
[ ! -e "$STAGE" ] && [ ! -L "$STAGE" ] || fail "staging already exists; inspect it before retrying"
[ ! -e "$BACKUP" ] && [ ! -L "$BACKUP" ] || fail "rollback directory already exists; preserve it before retrying"
if pgrep -f '[g]1_deploy_onnx_ref' >/dev/null; then
  fail "a controller is running; stop it before replacing the payload"
fi

echo "== staging into $STAGE"
mkdir -p "$STAGE/lib"
cp "$NEW_BIN" "$STAGE/g1_deploy_onnx_ref"
cp -p "$ASSETS"/native-controller/lib/*.so* "$STAGE/lib/"
chmod 755 "$STAGE/g1_deploy_onnx_ref"

# $ORIGIN must reach patchelf verbatim: single quotes, no backslash. An escaped
# \$ORIGIN becomes a literal path and the loader silently falls back to /usr/local.
patchelf --set-rpath '$ORIGIN/lib' "$STAGE/g1_deploy_onnx_ref"

echo "== checking RUNPATH"
readelf -d "$STAGE/g1_deploy_onnx_ref" | grep -E 'RUNPATH|RPATH'
readelf -d "$STAGE/g1_deploy_onnx_ref" | grep -q 'ORIGIN/lib' \
  || fail "RUNPATH does not contain \$ORIGIN/lib; do not install"

echo "== checking library resolution"
ldd "$STAGE/g1_deploy_onnx_ref" | grep -E 'onnxruntime|ddsc|zmq'
if ldd "$STAGE/g1_deploy_onnx_ref" | grep -qE '/tmp/|sonic-build-deps'; then
  fail "binary still resolves libraries from the build tree"
fi
if ldd "$STAGE/g1_deploy_onnx_ref" | grep -q 'not found'; then
  fail "unresolved runtime library"
fi

echo "== checking no-device entry points"
"$STAGE/g1_deploy_onnx_ref" --md-wla-build-info \
  | grep -q '"controller_profile":"native_v4"' \
  || fail "build-info does not report the native_v4 profile"
"$STAGE/g1_deploy_onnx_ref" --md-wla-build-info \
  | grep -q '"body_targets_telemetry":true' \
  || fail "build-info does not report body target telemetry"

echo "== checking engines (loads TensorRT, constructs no controller)"
"$STAGE/g1_deploy_onnx_ref" --local-policy-engine-check \
  "$SONIC/model_decoder.onnx" "$SONIC/model_encoder.onnx" | tail -1

echo "== the staged binary passed every check; swapping in md_wla-g1-controller-native-v4"
# Stable, publishable backup name: a dated suffix here would accumulate one
# directory per install attempt and make rollbacks ambiguous.
mv "$ASSETS/native-controller" "$BACKUP"
if ! mv "$STAGE" "$ASSETS/native-controller"; then
  mv "$BACKUP" "$ASSETS/native-controller"
  fail "install rename failed; previous controller restored"
fi
echo "previous controller kept at $BACKUP"
echo "record the new sha256 in assets/native-controller/manifest.json (binary.sha256/bytes)"
sha256sum "$ASSETS/native-controller/g1_deploy_onnx_ref"
echo "rollback: stop all controllers, preserve the current payload, then restore $BACKUP"
echo
echo "next: sync tools/ from the repository, then"
echo "  python3 -B tools/md_wla_robot_session.py --enable-hands --dry-run"
echo "Physical handover, hands and stop still need a supported robot and the e-stop."
