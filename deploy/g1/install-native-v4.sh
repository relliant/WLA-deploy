#!/usr/bin/env bash
# Install a freshly built SONIC v1.1 controller into assets/native-controller.
#
# Run this ON THE ROBOT. It refuses to swap anything until the staged binary
# resolves its libraries from its own lib/ directory, loads the v1.1 encoder and
# decoder, and accepts the v1.1 observation contract. The previous controller is
# kept as assets/native-controller-rollback-<UTC date>, so the swap is reversible.
#
#   bash install-native-v4.sh /tmp/md_wla-native-20261029-sonic-v11
#
# The v1.1 payload lands in assets/sonic-v1_1 and leaves the v1.0 payload in
# assets/sonic untouched; rolling the models back is then a path change in
# tools/md_wla_controller.py rather than a re-download.
#
# Why the staging step exists: CMake writes the build tree's dependency
# directories into RUNPATH, so a binary copied straight out of /tmp stops
# resolving libddsc once /tmp is cleaned. patchelf rewrites that RUNPATH to
# $ORIGIN/lib, which is the only path that survives relocation.
set -euo pipefail

BUILD_DIR="${1:?usage: install-native-v4.sh <build dir under /tmp/md_wla-native-*>}"
DEPLOY=/home/unitree/lsy/md_wla_deploy
ASSETS="$DEPLOY/assets"
SONIC_SOURCE="${2:-/home/unitree/lsy/sonic/GR00T-WholeBodyControl/gear_sonic_deploy/policy/sonic_v1_1}"
SONIC="$ASSETS/sonic-v1_1"
SONIC_STAGE="$ASSETS/sonic-v1_1-staging"
STAGE="$ASSETS/native-controller-v4-staging"
BACKUP="$ASSETS/native-controller-rollback-$(date -u +%Y%m%d)"
NEW_BIN="$BUILD_DIR/sonic-controller/target/release/g1_deploy_onnx_ref"

# GEAR-SONIC release identity: huggingface.co/nvidia/GEAR-SONIC, revision
# 6733128a3d8a523b1418b06bca3cdf61c8b0987f, directory sonic_v1_1/. The encoder
# and decoder are LFS files, so their digests come from the release; the
# observation config is a plain file and its digest was recorded on install.
EXPECTED_ENCODER_SHA256=fb97de22819b2057b41459802128d91723d91a25f0ad73e7bfc41a9cf8365bae
EXPECTED_DECODER_SHA256=34bae8570d4a4421a5391a5c2befd745d4a02d182ec539e5f9da44c091c67509
EXPECTED_CONFIG_SHA256=4a67713b310932e50aca81f19188c8d76013148e98b15c8b5bbea995f12e59f0

fail() { echo "REFUSED: $*" >&2; exit 1; }

[ -x "$NEW_BIN" ] || fail "no built binary at $NEW_BIN"
[ -f "$SONIC_SOURCE/model_decoder.onnx" ] || fail "missing decoder under $SONIC_SOURCE"
[ -f "$SONIC_SOURCE/model_encoder.onnx" ] || fail "missing encoder under $SONIC_SOURCE"
[ -f "$SONIC_SOURCE/observation_config.yaml" ] || fail "missing config under $SONIC_SOURCE"

echo "== checking the SONIC v1.1 payload identity"
echo "$EXPECTED_ENCODER_SHA256  $SONIC_SOURCE/model_encoder.onnx" | sha256sum -c -
echo "$EXPECTED_DECODER_SHA256  $SONIC_SOURCE/model_decoder.onnx" | sha256sum -c -
echo "$EXPECTED_CONFIG_SHA256  $SONIC_SOURCE/observation_config.yaml" | sha256sum -c -
[ ! -e "$STAGE" ] && [ ! -L "$STAGE" ] || fail "staging already exists; inspect it before retrying"
[ ! -e "$SONIC_STAGE" ] && [ ! -L "$SONIC_STAGE" ] || fail "sonic staging already exists; inspect it before retrying"
[ ! -e "$BACKUP" ] && [ ! -L "$BACKUP" ] || fail "rollback directory already exists; preserve it before retrying"
if pgrep -f '[g]1_deploy_onnx_ref' >/dev/null; then
  fail "a controller is running; stop it before replacing the payload"
fi

echo "== staging into $STAGE"
mkdir -p "$STAGE/lib"
cp "$NEW_BIN" "$STAGE/g1_deploy_onnx_ref"
cp -p "$ASSETS"/native-controller/lib/*.so* "$STAGE/lib/"
chmod 755 "$STAGE/g1_deploy_onnx_ref"

echo "== staging SONIC v1.1 into $SONIC_STAGE"
mkdir -p "$SONIC_STAGE"
cp -p "$SONIC_SOURCE/model_encoder.onnx" "$SONIC_SOURCE/model_decoder.onnx" \
      "$SONIC_SOURCE/observation_config.yaml" "$SONIC_STAGE/"
chmod 644 "$SONIC_STAGE"/*.onnx "$SONIC_STAGE"/*.yaml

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
"$STAGE/g1_deploy_onnx_ref" --md-wla-build-info \
  | grep -q '"sonic_contract":"sonic_v1.1"' \
  || fail "build-info does not report the SONIC v1.1 contract"

echo "== checking the v1.1 observation contract (parses the config, constructs nothing)"
"$STAGE/g1_deploy_onnx_ref" --local-policy-contract-check \
  "$SONIC_STAGE/observation_config.yaml" | tail -1

echo "== checking engines (loads TensorRT, constructs no controller)"
"$STAGE/g1_deploy_onnx_ref" --local-policy-engine-check \
  "$SONIC_STAGE/model_decoder.onnx" "$SONIC_STAGE/model_encoder.onnx" | tail -1

echo "== the staged binary passed every check; swapping in md_wla-g1-controller-native-v4"
# Stable, publishable backup name: a dated suffix here would accumulate one
# directory per install attempt and make rollbacks ambiguous.
mv "$ASSETS/native-controller" "$BACKUP"
if ! mv "$STAGE" "$ASSETS/native-controller"; then
  mv "$BACKUP" "$ASSETS/native-controller"
  fail "install rename failed; previous controller restored"
fi
echo "previous controller kept at $BACKUP"

echo "== installing the SONIC v1.1 payload at $SONIC"
if [ -e "$SONIC" ] || [ -L "$SONIC" ]; then
  # An already-installed v1.1 payload must be byte-identical, otherwise this is
  # another model revision and needs its own review instead of an overwrite.
  for name in model_encoder.onnx model_decoder.onnx observation_config.yaml; do
    cmp -s "$SONIC/$name" "$SONIC_STAGE/$name" \
      || fail "$SONIC/$name differs from the reviewed v1.1 payload"
  done
  rm -rf "$SONIC_STAGE"
  echo "payload already present and identical; staging removed"
else
  mv "$SONIC_STAGE" "$SONIC"
fi
echo "the v1.0 payload remains untouched at $ASSETS/sonic"

echo "record the new sha256 in assets/native-controller/manifest.json (binary.sha256/bytes)"
sha256sum "$ASSETS/native-controller/g1_deploy_onnx_ref"
sha256sum "$SONIC"/*
echo "rollback: stop all controllers, preserve the current payload, then restore $BACKUP"
echo "model rollback: point tools/md_wla_controller.py back at assets/sonic"
echo
echo "next: sync tools/ from the repository, then"
echo "  python3 -B tools/md_wla_robot_session.py --enable-hands --dry-run"
echo "Physical handover, hands and stop still need a supported robot and the e-stop."
