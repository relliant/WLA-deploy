# Installation

This document installs one repository checkout into separate role environments. It does not
start a controller, connect to a robot, or grant actuation permission. Run all build output and
caches under `/tmp`; never install into system Python.

## 1. Platform and Python matrix

| Role | Environment | Python/ABI | What `uv` manages |
|---|---|---|---|
| Development/tests | `.venv-md-wla-dev` | CPython 3.12 | pytest and this repository |
| G1 system/camera | `.venv-md-wla-g1-system` | device CPython 3.8 | pure-Python transport plus this repository |
| G1 Revo2 hand | `.venv-md-wla-g1-hand` | exactly CPython 3.10 | pure-Python transport plus this repository |
| Thor WLA bridge | `.venv-md-wla-thor-bridge` | CPython 3.12 | CPU client dependencies, authorized `md_wla`, this repository |
| Thor WLA model | site-selected environment | Python/CUDA/JetPack must match wheel set | model stack and this repository |
| Thor GR00T client | `.venv-md-wla-gr00t-client` | CPython 3.12 | five reduced client wheels and CPU dependencies |
| GR00T model server | upstream environment | platform-specific CPython 3.12/CUDA | full Isaac-GR00T stack |

Python compatibility and device ABI are different constraints. The G1 camera binding is a
CPython 3.8 native module, the Revo2 runtime is CPython 3.10, and current GR00T is CPython 3.12.
They cannot be combined into one 3.12 environment. CUDA, JetPack, TensorRT, DDS, USB rules and
kernel drivers are system prerequisites; `uv` does not replace them.

## 2. Network and `uv`

Install `uv` from its [official instructions](https://docs.astral.sh/uv/getting-started/installation/).
Configure only the proxy approved for this machine; leave the proxy variables unset for an approved
direct connection. Fail before any install if the selected route cannot reach the required hosts:

```bash
set -euo pipefail
# For a site proxy, set its real URL; do not copy a loopback address from another machine.
# export HTTP_PROXY=http://proxy.example:port
# export HTTPS_PROXY="$HTTP_PROXY"
export UV_CACHE_DIR=/tmp/md-wla-uv-cache
curl -fsSIL --max-time 20 https://pypi.org/simple/ >/dev/null
curl -fsSIL --max-time 20 https://github.com/ >/dev/null
uv --version
```

Do not silently unset a failed proxy or bypass site policy. `uv` may inherit a user or site index
(for example an internal mirror), so inspect `UV_DEFAULT_INDEX`, `UV_INDEX` and `uv` configuration
before resolving. Where direct PyPI is approved, use `--default-index
https://pypi.org/simple`; otherwise use the approved mirror. Do not change global configuration and
do not run these commands against an existing venv.

Set the checkout explicitly and use it as the site/asset root:

```bash
export MD_WLA_SOURCE_ROOT=/absolute/path/to/md_wla_brainco
export MD_WLA_ROOT=/absolute/path/to/site-assets-and-state
cd "$MD_WLA_SOURCE_ROOT"
```

`MD_WLA_SOURCE_ROOT` is the complete checkout containing `entrypoints/` and `web/viewer`;
`MD_WLA_ROOT` is the asset/site/state root containing `assets/`, `deploy/site.json`, `runtime/`
and `service/`. They may be the same checkout, but a non-editable wheel cannot contain every
helper/static resource, so set both explicitly. Keep the source checkout at the same revision as
the installed wheel; mixing a wheel receipt with a different helper checkout is unsupported.

## 3. Install this repository

The root package is intentionally minimal and does not pull model, GPU or hardware SDK
packages. Editable and ordinary installs are both supported:

```bash
uv venv --python 3.12 .venv-md-wla-dev
uv pip install --python .venv-md-wla-dev/bin/python \
  -r deploy/environments/dev-test.txt
uv pip install --python .venv-md-wla-dev/bin/python -e .
uv pip check --python .venv-md-wla-dev/bin/python
```

For a non-editable release-style check, build and install only under `/tmp`:

```bash
PACKAGE_CHECK=$(mktemp -d /tmp/md-wla-package-check.XXXXXX)
uv build --out-dir "$PACKAGE_CHECK/dist" .
uv venv --python 3.12 "$PACKAGE_CHECK/venv"
uv pip install --python "$PACKAGE_CHECK/venv/bin/python" \
  "$PACKAGE_CHECK"/dist/md_wla_deployment-*.whl
uv pip check --python "$PACKAGE_CHECK/venv/bin/python"
```

Do not install this source package over an old `md-wla-gr00t-runtime` wheel: both own
`md_wla_common` and `md_wla_thor`. Create a fresh role venv. The GR00T client environment below
owns its hash-receipted runtime wheel and must not also receive `pip install -e .`.

## 4. G1 roles

### System, Unitree and camera (CPython 3.8)

Use the G1 image's exact `/usr/bin/python3` and verify it before creating the venv:

```bash
/usr/bin/python3 -c 'import sys; assert sys.version_info[:2] == (3, 8); print(sys.version)'
uv venv --python /usr/bin/python3 --system-site-packages .venv-md-wla-g1-system
uv pip install --python .venv-md-wla-g1-system/bin/python \
  -r deploy/environments/g1-system.txt
uv pip install --python .venv-md-wla-g1-system/bin/python .
uv pip check --python .venv-md-wla-g1-system/bin/python
.venv-md-wla-g1-system/bin/python -c \
  'import unitree_sdk2py, pyrealsense2, md_wla_robot; print("G1 ABI imports OK")'
```

`unitree_sdk2py` comes from [Unitree SDK2 Python](https://github.com/unitreerobotics/unitree_sdk2_python)
and RealSense from [librealsense](https://github.com/realsenseai/librealsense), but use the revisions
and native bindings approved for the robot image. A successful x86 PyPI resolution is not an ARM
camera validation. The runtime also requires the site's port-5555 composed camera publisher with
`host_boot_id` and `stream_id`; this repository does not provide a clean-clone installation source
for that service. Missing that publisher, `unitree_sdk2py`, or `pyrealsense2` blocks a new G1
installation—installing the camera ABI alone is insufficient.

### Revo2 hand executor (CPython 3.10)

The repository tracks the complete Revo2 source bundle at
`deploy/components/revo2-source.bundle`. It contains commit
`895d45a7f8945dc398b280cdee9ce4040f3bd8ff`; the bundle SHA-256 is
`69ec34286f496c29d3e8ec04063ae31c44b55447b722a2fc057ca944a331e95e`. The official
`bc-stark-sdk==2.0.2` aarch64 wheel is available from PyPI through the source lock. On a networked
G1 matching CPython 3.10, aarch64 and glibc 2.31 or newer, use the complete guarded build/install
recipe in the [README](../README.md#3-在-g1-上安装系统环境--手部环境两者都要). It performs these real steps:

1. verifies and clones the tracked bundle into `runtime-deps/sources/revo2_control` and checks its
   commit;
2. builds the immutable `revo2_control` wheel in a temporary build venv;
3. downloads and verifies the four hash-locked CPython 3.10/aarch64 wheels (`bc-stark-sdk`,
   `msgpack`, `pyzmq`, and pip 26.1.1) into `runtime-deps/wheels/revo2-g1`;
4. installs that wheelhouse, the local Revo2 wheel, and this repository into a fresh
   `.venv-md-wla-g1-hand`; and
5. checks the embedded source commit, release-wheel hash and physical-runtime compatibility without
   opening a serial adapter.

The build source's `docs/RELEASE_WHEEL.md`, lock and helper scripts are part of that pinned bundle.
Do not substitute its generic developer lock, an editable Revo2 install, or a wheel renamed to add a
commit suffix. The pinned pip is required because the physical-agent preflight verifies the local
wheel archive hash recorded in `direct_url.json`.

Copy the provided service template only after setting its user, checkout root, venv and serial
identities. Discover and record both adapters; never guess `/dev/ttyUSB*`. First run the launcher
with `--print-argv` and follow the commissioning/stop procedure in the operations documentation.
Do not enable or start a service as an installation smoke test.

## 5. Thor WLA environments

Use [wla_environment.py](../src/md_wla_deploy_kit/wla_environment.py) to build a delivery,
then use the [README install commands](../README.md#a-wla桥接发送端--gpu-模型) on the target.
The builder reads source trees without editing them. Each delivery contains two project wheels,
its pinned requirements, and `wla-receipt.json`; the model delivery also contains six native wheels
and a bound resolver override. Keep the matching deployment checkout: verification compares its
runtime source content with the receipt. Do not install this repository editable over those wheels.

### Maintainer inputs

- **mondo_wla:** use the authorized project workspace or an authorized content-verified snapshot.
  Its private origin is `https://github.com/relliant/mondo_wla.git`. The source used for this repair
  contains required dirty/untracked files on top of `5bd680a81a2cd2c85a0f6049390af455db740d39`;
  cloning that revision alone does **not** reproduce it. The builder records selected file hashes
  and the actual dirty/unknown Git identity rather than claiming a clean upstream release.
- **Bridge transport sources:** obtain the fixed public Sonic tree and the tracked Revo2 bundle
  with the commands below. No GPU dependency is installed into the bridge environment.
- **Model native inputs:** use the six-wheel receipt-backed Thor input described below. These
  custom CUDA/FLA artifacts are not downloaded from an invented public wheel URL.

### Build the CPU bridge delivery

Run on an authorized maintainer workstation with the complete `mondo_wla` workspace in the sibling
project directory. If it is elsewhere, set `MONDO_WLA_SOURCE` to that existing authorized root first.
These commands create transport source directories; use fresh paths if those names already exist.

```bash
cd "$MD_WLA_SOURCE_ROOT" || exit 1
(
set -euo pipefail
MONDO_WLA_SOURCE="${MONDO_WLA_SOURCE:-$(dirname "$PWD")/mondo_wla}"
test -d "$MONDO_WLA_SOURCE/src/md_wla"
SONIC=runtime-deps/sources/wla-sonic
REVO2=runtime-deps/sources/wla-revo2
for target in "$SONIC" "$REVO2" runtime-deps/wheels/wla-bridge; do
  test ! -e "$target" && test ! -L "$target"
done
mkdir -p runtime-deps/sources
git clone https://github.com/NVlabs/GR00T-WholeBodyControl.git "$SONIC"
git -C "$SONIC" checkout --detach 3503bc2603cd63b45680889c36601f1bf8bdeaed
test "$(git -C "$SONIC" rev-parse HEAD)" = 3503bc2603cd63b45680889c36601f1bf8bdeaed
printf '%s\n' '69ec34286f496c29d3e8ec04063ae31c44b55447b722a2fc057ca944a331e95e  deploy/components/revo2-source.bundle' | sha256sum -c -
git clone deploy/components/revo2-source.bundle "$REVO2"
test "$(git -C "$REVO2" rev-parse HEAD)" = 895d45a7f8945dc398b280cdee9ce4040f3bd8ff
uv run --no-project --python 3.12 python src/md_wla_deploy_kit/wla_environment.py \
  --role bridge --mondo-wla "$MONDO_WLA_SOURCE" --sonic "$SONIC" \
  --revo2 "$REVO2/src/revo2_control" --output runtime-deps/wheels/wla-bridge
uv run --no-project --python 3.12 python src/md_wla_deploy_kit/wla_environment.py \
  --role bridge --output runtime-deps/wheels/wla-bridge --verify-only
)
```

The bridge selects the BrainCo/Revo2 observation, transport and RTC import closure. Sonic and Revo2
selected source hashes are recorded alongside mondo_wla; this is not a generic training-package
wheel. Runtime asset lookup still uses `MD_WLA_ROOT` and `MD_WLA_SOURCE_ROOT`, as in the README.

### Build the Thor model delivery

The model role uses [wla-model.txt](../deploy/environments/wla-model.txt), not the historical
[thor-runtime.txt](../deploy/environments/thor-runtime.txt) freeze. The current service imports
`md_wla.deploy.serving`; the retired `md-wla-deploy` distribution is not required.

`WLA_NATIVE_INPUT` must point to a directory containing `native-wheel-receipt.json` and
`native-wheels/`. The receipt binds exactly these distributions:

| Distribution | Version |
| --- | --- |
| torch | 2.11.0 (CUDA 13 build) |
| torchvision | 0.26.0+cu130 |
| triton | 3.7.1 |
| causal-conv1d | 1.6.2.post1+cu13torch2.11cxx11abitrue |
| fla-core | 0.5.2, patched |
| flash-linear-attention | 0.5.2 |

For the current authorized Thor deployment, the verified input is already staged under
`~/lsy/mondo-wla-deploy/runtime-deps/20261110-thor-inputs-yDWFAc`. It was copied from the retained
CUDA wheelhouse and fast-kernel capsule, not an old venv or uv cache. Its receipt preserves the
original artifact hashes and unavailable-source-revision statements. The source snapshot is under
`~/lsy/mondo-wla-deploy/runtime-deps/20261110-wla-install-check.tHdlmY/mondo_wla`.
On that Thor, select those real inputs before running the build:

```bash
export WLA_NATIVE_INPUT="$HOME/lsy/mondo-wla-deploy/runtime-deps/20261110-thor-inputs-yDWFAc"
export MONDO_WLA_SOURCE="$HOME/lsy/mondo-wla-deploy/runtime-deps/20261110-wla-install-check.tHdlmY/mondo_wla"
```

On another authorized build host, transfer the complete verified input directory and source
snapshot from the maintainer, then set the two variables to their destination paths. No new WLA
Release is published by this repair. Ordinary installers receive the built delivery and do not
need the source snapshots or original native-input directory.

```bash
cd "$MD_WLA_SOURCE_ROOT" || exit 1
(
set -euo pipefail
: "${MONDO_WLA_SOURCE:?Set the authorized source snapshot path}"
: "${WLA_NATIVE_INPUT:?Set the verified native input directory}"
test -d "$MONDO_WLA_SOURCE/src/md_wla"
test -f "$WLA_NATIVE_INPUT/native-wheel-receipt.json"
uv run --no-project --python 3.12 python src/md_wla_deploy_kit/wla_environment.py \
  --role model --mondo-wla "$MONDO_WLA_SOURCE" --native-wheel-dir "$WLA_NATIVE_INPUT" \
  --output runtime-deps/wheels/wla-model
uv run --no-project --python 3.12 python src/md_wla_deploy_kit/wla_environment.py \
  --role model --output runtime-deps/wheels/wla-model --verify-only
)
```

The builder checks actual wheel tags and the patched FLA cumsum content hash
`1fca8a60ea2620c24374dfac98b9c2cc4b102e499fc757455ea979adde82ebd0`.
The receipt's manylinux 2.27 target is nominal: Torch/Torchvision actually require manylinux 2.28,
causal-conv1d is Linux aarch64, and FLA wheels are pure Python.

For installation on this Thor, append `--find-links "$WLA_NATIVE_INPUT/wheels"` to the README's
model install command to reuse the separately staged CUDA dependency wheelhouse. Normal dependency
resolution remains enabled; other dependencies are fetched from the approved index.
Torch's metadata declares Triton 3.6.0 while the retained matched binary set uses 3.7.1. The dedicated
[wla-model-overrides.txt](../deploy/environments/wla-model-overrides.txt) scopes the resolver override;
`wla-pip-check.json` preserves the actual dependency-check result rather than claiming a clean check.
No model construction, checkpoint loading, GPU execution or hardware acceptance follows from an
installation/import check.

### Installation checks performed

On 2026-11-10, a new local Python 3.12.13 environment installed the bridge delivery and its public
dependencies (11 distributions). Both `uv pip check` and the structured metadata check were clean.
Thirteen isolated BrainCo/Revo2 and deployment-runtime imports resolved inside that venv; Torch
was absent. The source included the tracked Revo2 bundle, not a retained assets directory.
A separate fresh development environment also passed installation, dependency checking and imports.
The final WLA/GR00T installer regression run passed 44 tests. The final native-input verifier also
passed against all six actual staged Thor wheels after the exact artifact hashes were bound.

The first fresh Thor model environment installed successfully and imported Torch, Torchvision,
causal-conv1d, FLA, serving, and both BrainCo/Revo2 model modules without constructing a model.
Its dependency check did **not** pass: in addition to the known Triton requirement, uv reported a
platform mismatch for `nvidia-cusparselt-cu13`. This extra issue is not covered by the Triton exception.
Torch requires exactly `nvidia-cusparselt-cu13==0.8.0`; the official Arm wheel's filename ends in
`manylinux2014_aarch64.whl`, but its internal WHEEL tag is `py3-none-manylinux2014_sbsa`.
The retained wheel and the official PyPI download have the same SHA-256:
`400c6ed1cf6780fc6efedd64ec9f1345871767e6a1a0a552a1ea0578117ea77c`.
Newer official Arm releases do not satisfy Torch's exact constraint. Neither metadata nor version
constraints were modified to work around it.

The corrected checker was rerun against the existing v4 environment and returned `REJECT`, with
`accepted_exception=false`. Evidence remains on Thor at
`~/lsy/mondo-wla-deploy/runtime-deps/20261110-wla-install-check.tHdlmY/FRESHmodelvenv-v4/corrected-v5-checker-recheck.json`.
The model dependency environment is therefore **not accepted**. It needs a correctly tagged matching
official wheel or a separately validated upstream-compatible stack before this check can pass.

## 6. Thor GR00T client

The ordinary-user input is the formal private GitHub Release
[`gr00t-client-v1.0.0-834472eaa071`](https://github.com/relliant/mondo-wla-deploy/releases/tag/gr00t-client-v1.0.0-834472eaa071),
built from deployment source `ca958ceef0a0e222252a649b7c9eaa609f08d645`. Its archive contains
exactly five client/runtime wheels, the dependency `requirements.txt`, and a v2
`wheel-receipt.json`. Install [GitHub CLI](https://cli.github.com/) and authenticate an account with
access to the private repository. Do not copy credentials to Thor: an authorized workstation may
download and verify both assets and prepare a verified source bundle containing the release tag,
then transfer those files to Thor instead.

Keep the repository checkout because the entrypoints, helpers and viewer still run from it. The
installer verifies the delivery files and the packaged `md_wla_common`/`md_wla_thor` source identity
against the matching tag. Refuse dirty checkouts and existing output rather than overwriting them:

```bash
cd "$MD_WLA_SOURCE_ROOT"
test -z "$(git status --porcelain)" || {
  echo 'REFUSED: checkout has uncommitted changes' >&2; exit 1;
}
git rev-parse --verify refs/tags/gr00t-client-v1.0.0-834472eaa071 >/dev/null 2>&1 || \
  git fetch origin tag gr00t-client-v1.0.0-834472eaa071
git checkout --detach gr00t-client-v1.0.0-834472eaa071
test "$(git rev-parse HEAD)" = ca958ceef0a0e222252a649b7c9eaa609f08d645 || {
  echo 'REFUSED: deployment source commit does not match release' >&2; exit 1;
}

test ! -e runtime-deps/wheels/gr00t-client && \
  test ! -L runtime-deps/wheels/gr00t-client || {
  echo 'REFUSED: extracted GR00T delivery already exists' >&2; exit 1;
}
mkdir -p runtime-deps/wheels
ARCHIVE=runtime-deps/wheels/gr00t-client-1.0.0-834472eaa071.tar.gz
CHECKSUM="$ARCHIVE.sha256"
test ! -L "$ARCHIVE" && test ! -L "$CHECKSUM" || {
  echo 'REFUSED: archive paths must not be symbolic links' >&2; exit 1;
}
if test -e "$ARCHIVE" && test -e "$CHECKSUM"; then
  echo 'Using archive and checksum transferred from an authorized workstation'
elif test -e "$ARCHIVE" || test -e "$CHECKSUM"; then
  echo 'REFUSED: archive/checksum pair is incomplete' >&2; exit 1
else
  gh auth status --hostname github.com
  gh release download gr00t-client-v1.0.0-834472eaa071 \
    --repo relliant/mondo-wla-deploy \
    --pattern 'gr00t-client-1.0.0-834472eaa071.tar.gz' \
    --pattern 'gr00t-client-1.0.0-834472eaa071.tar.gz.sha256' \
    --dir runtime-deps/wheels
fi
(cd runtime-deps/wheels && sha256sum -c gr00t-client-1.0.0-834472eaa071.tar.gz.sha256) || exit 1
tar -xzf runtime-deps/wheels/gr00t-client-1.0.0-834472eaa071.tar.gz \
  -C runtime-deps/wheels || exit 1

uv python install 3.12 || exit 1
uv run --no-project --python 3.12 python \
  src/md_wla_deploy_kit/gr00t_client_environment.py \
  --output runtime-deps/wheels/gr00t-client --verify-only || exit 1

test ! -e .venv-md-wla-gr00t-client || {
  echo 'REFUSED: GR00T venv already exists' >&2; exit 1;
}
uv run --no-project --python 3.12 python \
  src/md_wla_deploy_kit/gr00t_client_environment.py \
  --output runtime-deps/wheels/gr00t-client --install-only \
  --venv .venv-md-wla-gr00t-client --python "$(uv python find 3.12)" || exit 1
source .venv-md-wla-gr00t-client/bin/activate || exit 1
uv pip check || exit 1
python -I -c \
  'from gr00t.policy.server_client import PolicyClient; from gear_sonic.scripts.run_vla_inference import run_inference_loop; import md_wla_thor, revo2_control; print("GR00T client imports OK")' || exit 1
deactivate
```

`--verify-only` itself performs no network or environment operation; `uv run --no-project` above
only supplies the interpreter. The v2 receipt binds the included
requirements, so `--requirements` cannot replace them. A legacy v1 receipt is supported only when
an independently reviewed requirements file is supplied explicitly with `--requirements`; its
dependencies remain unbound and the installer warns accordingly. Do not reuse packages without a
supported receipt, and do not install this repository package into the GR00T client venv because it
would overlap `md_wla_common` and `md_wla_thor`. Third-party dependencies are normally resolved by
`uv` from the approved index, so this is not a complete offline dependency mirror.

Ordinary users install the published archive and do not need the four pinned build source trees.
Maintainer build and release checks are documented in
[GR00T client release](gr00t_client_release.md).

The published archive also passed aarch64 acceptance with Python 3.12.3 and uv 0.11.28: 22
installed distributions, `uv pip check`, 12 isolated imports, the documented `PolicyClient` plus
`run_inference_loop` smoke import, and entrypoint `--help` passed. Separately, 24 focused installer
tests passed on the build host. This is recorded client acceptance only; it does not assert current Thor connectivity, GPU inference, or
hardware/robot validation.

## 7. GR00T model server

The released client was developed against the official NVIDIA repository at source reference
`865292ad82b985c02c06f5c4c65a4deaa21e88f2`. Acquire that exact tree under this repository without
overwriting an existing path:

```bash
cd "$MD_WLA_SOURCE_ROOT" || exit 1
(
set -euo pipefail
TARGET=runtime-deps/sources/Isaac-GR00T
test ! -e "$TARGET" && test ! -L "$TARGET" || {
  echo "REFUSED: $TARGET already exists" >&2; exit 1;
}
mkdir -p runtime-deps/sources
git clone --recurse-submodules https://github.com/NVIDIA/Isaac-GR00T.git "$TARGET"
git -C "$TARGET" checkout --detach 865292ad82b985c02c06f5c4c65a4deaa21e88f2
git -C "$TARGET" submodule update --init --recursive
test "$(git -C "$TARGET" rev-parse HEAD)" = 865292ad82b985c02c06f5c4c65a4deaa21e88f2
test -z "$(git -C "$TARGET" status --porcelain)"
)
```

This pins a reproducible **source reference**, not an approved project checkpoint or a claim that
this commit has passed the project's CUDA/model acceptance. Review the platform guide at
`runtime-deps/sources/Isaac-GR00T/scripts/deployment/README.md` before its install scripts, which may
install system packages. At this revision the tracked `scripts/deployment/thor` symlink resolves to
`scripts/deployment/jetson`, and the Thor installer and activation script are present.

For an x86 NVIDIA dGPU satisfying the pinned guide's CUDA and FFmpeg requirements, the official
source install is:

```bash
cd "$MD_WLA_SOURCE_ROOT/runtime-deps/sources/Isaac-GR00T" || exit 1
test "$(git rev-parse HEAD)" = 865292ad82b985c02c06f5c4c65a4deaa21e88f2 || exit 1
test -z "$(git status --porcelain)" || exit 1
uv sync --python 3.12 || exit 1
source .venv/bin/activate || exit 1
python -c 'import gr00t; print("GR00T server import OK")' || exit 1
deactivate
```

On Jetson Thor, use the pinned platform procedure instead of the x86 root lock. The upstream guide
requires JetPack 7.2 / Jetson Linux 39.2, CUDA 13.2 and Python 3.12 at this revision:

```bash
cd "$MD_WLA_SOURCE_ROOT/runtime-deps/sources/Isaac-GR00T" || exit 1
test "$(git rev-parse HEAD)" = 865292ad82b985c02c06f5c4c65a4deaa21e88f2 || exit 1
test -z "$(git status --porcelain)" || exit 1
bash scripts/deployment/thor/install_deps.sh
source .venv/bin/activate
source scripts/activate_thor.sh
python -c 'import gr00t; print("GR00T Thor server import OK")'
```

Never use `uv run` after the Thor install: upstream warns that it re-syncs the x86 root lock and
replaces the platform-specific environment. A project-specific G1/Revo2 checkpoint, processor
configuration, normalization files and embodiment identity still require project-owner delivery and
hash verification; public GR00T weights are not substitutes. Model loading also requires access to
NVIDIA's gated Cosmos backbone as documented by the pinned upstream README.

After those project assets are approved, the non-actuating dGPU server form is:

```bash
cd "$MD_WLA_SOURCE_ROOT/runtime-deps/sources/Isaac-GR00T" || exit 1
uv run python gr00t/eval/run_gr00t_server.py \
  --model-path /absolute/path/to/APPROVED_CHECKPOINT \
  --embodiment-tag NEW_EMBODIMENT \
  --host 127.0.0.1 --port 5550
```

On Thor, after the activation above, run the same script with plain `python` and the same reviewed
arguments. Starting a server is operational work, not an installation smoke test.

## 8. Assets and site configuration

Public SONIC v1.1 assets are documented at
[Hugging Face nvidia/GEAR-SONIC](https://huggingface.co/nvidia/GEAR-SONIC). Existing reviewed
hashes for encoder, decoder and observation config are recorded in
`deploy/environments/install-native-v4.sh`; verify all three before use. The native generator also
requires the ignored historical baseline under `assets/agx-sonic-source-20261012-r1/`, including
`sonic-controller/src/g1/g1_deploy_onnx_ref`; a clean clone does not provide it. No formal approved
baseline revision/patch identity is supplied, and `config/brainco_g1_b1_shadow.source-lock.json`
is explicitly non-formal. Therefore a new native controller build is blocked until the project
owner supplies and approves that source identity. The preparation scripts preserve build-info and
hash receipts, but do not make a local patched tree equivalent to upstream.

The WLA runtime consumes JSON at `$MD_WLA_ROOT/deploy/site.json`; it does not read the shadow YAML
as its general path configuration. Do not overwrite an existing file. On a new site only, create a
private file from this redacted shape and replace every example with measured values:

```bash
mkdir -p "$MD_WLA_ROOT/deploy"
test ! -e "$MD_WLA_ROOT/deploy/site.json" || {
  echo 'REFUSED: preserve existing deploy/site.json' >&2; exit 1;
}
umask 077
cat >"$MD_WLA_ROOT/deploy/site.json" <<'JSON'
{
  "robot_address": "192.0.2.10",
  "thor_address": "192.0.2.20",
  "dds_interface": "REPLACE_WITH_MEASURED_INTERFACE",
  "token_max_age_ms": 250,
  "motor_kp_scale": "REPLACE_WITH_REVIEWED_MOTOR_LIST=FACTOR",
  "motor_kd_scale": "REPLACE_WITH_REVIEWED_MOTOR_LIST=FACTOR",
  "left_port": "/dev/serial/by-path/REPLACE_LEFT",
  "left_adapter_id_path": "REPLACE_LEFT_ID_PATH",
  "left_adapter_vid": "REPLACE_LEFT_VID",
  "left_adapter_pid": "REPLACE_LEFT_PID",
  "left_hand_serial": "REPLACE_LEFT_HAND_SERIAL",
  "left_hand_hardware_type": "Revo2Touch",
  "left_baudrate": 460800,
  "left_slave_id": 127,
  "left_tactile_kind": "auto",
  "right_port": "/dev/serial/by-path/REPLACE_RIGHT",
  "right_adapter_id_path": "REPLACE_RIGHT_ID_PATH",
  "right_adapter_vid": "REPLACE_RIGHT_VID",
  "right_adapter_pid": "REPLACE_RIGHT_PID",
  "right_hand_serial": "REPLACE_RIGHT_HAND_SERIAL",
  "right_hand_hardware_type": "Revo2Touch",
  "right_baudrate": 460800,
  "right_slave_id": 127,
  "right_tactile_kind": "auto"
}
JSON
python3 -m json.tool "$MD_WLA_ROOT/deploy/site.json" >/dev/null
```

`robot_address`, `thor_address`, `dds_interface`, token/gain settings and the `left_*`/`right_*`
hand identity fields above are the fields consumed by the current runtime. Omit optional gain fields
rather than inventing them. `config/thor_g1_brainco_site.example.yaml` is a separate shadow/bundle
profile for policy, observations, commands and clock evidence; copy it to an ignored private YAML
only when that workflow is used. Fill its bundle/checkpoint, calibration, endpoints, body joint
order and role argv from evidence. Replace `/home/nvidia` or `/home/unitree` examples with this
machine's paths. Null calibration or unknown device identities must remain blocking.

## 9. No-device verification

These checks parse/import only and must not open serial devices or start controllers:

```bash
PYTHONDONTWRITEBYTECODE=1 .venv-md-wla-dev/bin/python -m pytest \
  -p no:cacheprovider tests/deploy_kit/test_gr00t_client_environment.py -q
.venv-md-wla-dev/bin/python -c \
  'import md_wla_common, md_wla_deploy_kit, md_wla_robot, md_wla_thor; print("source package OK")'
```

A passed import, `--help`, build-info or `uv pip check` does not validate ARM native bindings,
GPU kernels, cameras, DDS networking, serial hands, model semantics or physical safety. Those need
the target G1/Thor, approved assets, an e-stop and the project's staged acceptance procedure.
