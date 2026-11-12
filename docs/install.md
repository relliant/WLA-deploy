# Installation

For routine installation on the existing G1, use the short [README procedure](../README.md#install)
and reuse its system-level hand service. This document records platform prerequisites, delivery
gaps, and optional maintainer/new-device procedures. None of these installation steps starts a
controller or grants actuation permission. Use fresh paths for builds and environments, `/tmp` for
optional package checks and caches, and never install into system Python.

## 1. Platform and Python matrix

| Role | Environment | Python/ABI | What `uv` manages |
|---|---|---|---|
| Development/tests | `.venv-md-wla-dev` | CPython 3.12 | pytest and this repository |
| G1 system/camera client | `.venv-md-wla-g1-system` | device CPython 3.8 | pure-Python transport plus this repository |
| Existing G1 Revo2 service/runtime | preinstalled system service and `runtime/hand/venv` | deployed CPython 3.10 runtime | not a normal `uv` install target; reuse it |
| Thor WLA bridge | `.venv-md-wla-thor-bridge` | CPython 3.12 | CPU client dependencies, authorized `md_wla`, this repository |
| Thor WLA model | `.venv-md-wla-thor-model-b0efc55e720b` | CPython 3.12 / Linux aarch64 / NVIDIA Thor / CUDA 13 | nine receipt-bound wheels plus approved-index dependencies |
| Thor GR00T client | `.venv-md-wla-gr00t-client` | CPython 3.12 | five reduced client wheels and CPU dependencies |
| GR00T model server | upstream environment | platform-specific CPython 3.12/CUDA | full Isaac-GR00T stack |

Python compatibility and device ABI are different constraints. The G1 camera binding is a
CPython 3.8 native module, the Revo2 runtime is CPython 3.10, and current GR00T is CPython 3.12.
They cannot be combined into one 3.12 environment. CUDA, JetPack, TensorRT, DDS, USB rules and
kernel drivers are system prerequisites; `uv` does not replace them.

## 2. Network and `uv`

Install `uv` from its [official instructions](https://docs.astral.sh/uv/getting-started/installation/).
Use the proxy or package index approved for this machine. The following commands are optional
network diagnostics when downloads fail, not additional steps in the normal installation flow:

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

For the maintainer examples below, set the checkout and existing asset/site/runtime root explicitly:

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
  -r deploy/environments/dev-test.txt -e .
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

On an existing G1, create only the repository's client environment from the image-provided Python
3.8 SDK environment:

```bash
uv venv --python /usr/bin/python3 --system-site-packages .venv-md-wla-g1-system
uv pip install --python .venv-md-wla-g1-system/bin/python \
  -r deploy/environments/g1-system.txt -e .
```

`unitree_sdk2py` comes from [Unitree SDK2 Python](https://github.com/unitreerobotics/unitree_sdk2_python)
and RealSense from [librealsense](https://github.com/realsenseai/librealsense), but use the revisions
and native bindings approved for the robot image. A successful x86 PyPI resolution is not an ARM
camera validation. The runtime also requires the site's port-5555 composed camera publisher with
`host_boot_id` and `stream_id`; this repository does not provide a clean-clone installation source
for that service. Missing that publisher, `unitree_sdk2py`, or `pyrealsense2` blocks a new G1
installation—installing the camera ABI alone is insufficient.

### Existing Revo2 hand service (reuse by default)

The deployed G1 already uses the system unit `revo2-physical-agent.service`; normal installation
must reuse it rather than build another hand environment or alter the unit. The fixed unit runs as
`unitree`, with root and working directory `/home/unitree/lsy/md_wla_deploy`, and interpreter
`/home/unitree/lsy/md_wla_deploy/runtime/hand/venv/bin/python`. This document does not assert that
the service is currently online and does not instruct an installer to start, enable or restart it.
See the checked-in [system unit](../deploy/services/revo2-physical-agent.service) and
[hand operations guide](md_wla_revo2_hand_control.md) for the authoritative deployed behavior.

A checkout elsewhere does not relocate those assets. Set `MD_WLA_ROOT` to the existing
asset/site/runtime root before running a session. The session selects the hand interpreter as
`$MD_WLA_ROOT/.venv-md-wla-g1-hand/bin/python` when that file exists, otherwise
`$MD_WLA_ROOT/runtime/hand/venv/bin/python`; `MD_WLA_G1_HAND_PYTHON` overrides both. Its policy
source subprocess therefore continues to use the existing hand runtime.

Select that path, never the file it links to. A venv's `bin/python` is a symlink to the base
CPython, and CPython looks for `pyvenv.cfg` beside the path it was invoked with, so resolving the
link starts the base interpreter and hides the hand venv's `pyzmq`/`msgpack`/`revo2_control`.
Before the camera check the session now runs `import zmq, msgpack` under the selected interpreter
and names the interpreter, its `sys.prefix` and the missing module if it fails; `--dry-run` prints
the same line. Do not work around such a failure with `PYTHONPATH` — the hand probes run with `-I`.
The standalone health client needs only `msgpack` and `pyzmq`, already
listed in `deploy/environments/g1-system.txt`, so operators can run it from the G1 system client
environment; follow the operations guide rather than turning that check into an installation step.

### New-device Revo2 build (maintainers only)

This subsection is for constructing Python packages on a new CPython 3.10/aarch64 device with
glibc 2.31 or newer. It is **not** an upgrade recipe for the fixed daemon above. It prepares a
Python environment only: it does not provide site identities, serial commissioning, complete
system-service installation, enablement, startup or physical acceptance.

The repository tracks the source-only bundle `deploy/components/revo2-source.bundle` at commit
`636c2eb7d56b66f208be72921bcffbd976005b88` (bundle SHA-256
`2b6b45a1418f52ee149627895ed2324aa255dfdad41e2fee50027897cee6c3b6`). That commit is the robot's
current hand-source baseline: it already carries the lifecycle and ACK-correlation fixes, and the
bundle records its complete history, so the earlier `895d45a7` baseline is still reachable inside
it. The unified executor is not in this HEAD — `src/md_wla_deploy_kit/revo2_unified_executor.py`
derives it from this baseline, and its output matches the robot's deployed working tree byte for
byte. On a networked matching G1, build the Revo2 wheel, download its locked physical wheelhouse,
and install a new hand venv:

```bash
cd "$MD_WLA_SOURCE_ROOT"
mkdir -p runtime-deps/sources runtime-deps/wheels
printf '%s\n' '2b6b45a1418f52ee149627895ed2324aa255dfdad41e2fee50027897cee6c3b6  deploy/components/revo2-source.bundle' | sha256sum -c -
git clone deploy/components/revo2-source.bundle runtime-deps/sources/revo2_control
test "$(git -C runtime-deps/sources/revo2_control rev-parse HEAD)" = \
  636c2eb7d56b66f208be72921bcffbd976005b88
uv venv --python 3.10 --seed .venv-revo2-build
uv pip install --python .venv-revo2-build/bin/python build 'setuptools>=70' wheel
.venv-revo2-build/bin/python runtime-deps/sources/revo2_control/scripts/release_wheel.py build \
  --out-dir "$PWD/runtime-deps/wheels/revo2"
.venv-revo2-build/bin/python -I -B \
  runtime-deps/sources/revo2_control/scripts/g1_physical_wheelhouse.py download \
  --out-dir "$PWD/runtime-deps/wheels/revo2-g1"
.venv-revo2-build/bin/python -I -B \
  runtime-deps/sources/revo2_control/scripts/g1_physical_wheelhouse.py verify \
  "$PWD/runtime-deps/wheels/revo2-g1"

uv venv --python 3.10 --seed .venv-md-wla-g1-hand
.venv-md-wla-g1-hand/bin/python -m pip --isolated install --no-index --require-hashes \
  --find-links runtime-deps/wheels/revo2-g1 \
  -r runtime-deps/wheels/revo2-g1/requirements-g1-physical-cp310-aarch64.lock
.venv-md-wla-g1-hand/bin/python -m pip --isolated install --no-index --no-deps \
  runtime-deps/wheels/revo2/revo2_control-0.0.1-py3-none-any.whl
uv pip install --python .venv-md-wla-g1-hand/bin/python .
```

The wheelhouse lock supplies `bc-stark-sdk==2.0.2`, `msgpack`, `pyzmq`, and pip 26.1.1. Do not
substitute the generic developer lock, an editable Revo2 install, or a renamed wheel. The final
Revo2 install must remain a direct local wheel install because the physical-agent preflight requires
the archive hash in `direct_url.json`; `--no-deps` is valid only after installing the complete
hash-locked wheelhouse. The bundle's `docs/RELEASE_WHEEL.md` is the detailed provenance reference.
Before any later service commissioning, discover both adapters rather than guessing `/dev/ttyUSB*`,
and follow the [hand operations guide](md_wla_revo2_hand_control.md).

## 5. Thor WLA environments

### Published CPU bridge prerelease

The CPU bridge is available from the private prerelease
[`wla-bridge-v1.0.0-1afcd1e4d858`](https://github.com/relliant/mondo-wla-deploy/releases/tag/wla-bridge-v1.0.0-1afcd1e4d858).
Use the short [README download and installation procedure](../README.md#install), or the self-contained
Release notes. Ordinary installers need neither the training workspace nor maintainer build steps.
The matching tag predates this documentation update, so its older README is not the new download record.

| Item | Published identity |
|---|---|
| Deployment checkout | `7c24c715f7552193a7b25cf39191da0c44273f63` |
| Archive | `wla-bridge-1.0.0-1afcd1e4d858.tar.gz` — 558407 bytes |
| Archive SHA-256 | `0e2a55e2184af5706bff8d13d44156606f0ba2873caee263900a985887e3b726` |
| External checksum | `wla-bridge-1.0.0-1afcd1e4d858.tar.gz.sha256` |
| Bridge wheel | `md_wla_bridge_runtime`, `1.0.0+1afcd1e4d858`, `py3-none-any` |
| Deployment wheel | `md_wla_deployment_runtime`, `1.0.0+849957a2245a`, `py3-none-any` |

The archive has one `wla-bridge/` directory with exactly two project wheels, pinned
`requirements.txt`, `wla-receipt.json`, `NOTICE.txt`, `licenses/Sonic-LICENSE.txt`, and
`licenses/Apache-2.0.txt`. The original Sonic notice and complete Apache-2.0 text are preserved.
WLA/Revo2 authorization is for this private internal delivery, not a grant of public redistribution
rights. Model weights, datasets, full source workspaces, machine/site configuration files, credentials,
venvs and third-party wheel caches are excluded. Ordinary dependencies still come from the approved
index; the archive is not an offline mirror and does not install Torch/CUDA or change the G1 hand service.

The WLA input is the authorized **dirty worktree snapshot** on top of
`5bd680a81a2cd2c85a0f6049390af455db740d39`, not that commit alone. Its 86 selected source modules hash to
`4b08cee033fa1c8d452e8b9cb178c7887b22a91948c5d6fe69e1bfda3dd62d0c`.
The three Sonic files match `3503bc2603cd63b45680889c36601f1bf8bdeaed`; unrelated untracked files are
excluded. Revo2 comes from the tracked bundle at `895d45a7f8945dc398b280cdee9ce4040f3bd8ff`, not ignored
assets. Its receipt revision is intentionally null because the selected package directory is not a
repository root; `NOTICE.txt` records the independently verified containing commit and bundle hash.
The receipt retains selected-content hashes and actual dirty/unknown status for all inputs.

Keep the matching checkout for entrypoints and viewer resources: verification binds its runtime
source content to the receipt. Do not install `-e .` over these wheels. This prerelease has x86_64
software acceptance only, not ARM/Thor or hardware acceptance; see the checks below.

### Published Thor GPU model prerelease

The private prerelease is
[`wla-model-v1.0.0-b0efc55e720b`](https://github.com/relliant/mondo-wla-deploy/releases/tag/wla-model-v1.0.0-b0efc55e720b).
Use the short [README download and installation procedure](../README.md#install) to create the fresh
`.venv-md-wla-thor-model-b0efc55e720b` environment.

| Item | Published identity |
|---|---|
| Deployment checkout | `c1bf65d9f370df6c48566f4ef207de020c523b1e` |
| Archive | `wla-model-1.0.0-b0efc55e720b.tar.gz` — 855373864 bytes |
| Archive SHA-256 | `bbf96cc7406cab1bafe4c0d508639cc4789147a549481f0fc2e46c94225b359b` |
| External checksum | `wla-model-1.0.0-b0efc55e720b.tar.gz.sha256` |
| Model wheel | `md_wla`, `1.0.0+b0efc55e720b`, `py3-none-any` |
| Deployment wheel | `md_wla_deployment_runtime`, `1.0.0+849957a2245a`, `py3-none-any` |
| Target | Linux aarch64 / CPython 3.12 / NVIDIA Thor / CUDA 13 |

The 25-file archive contains nine receipt-bound wheels, `requirements.txt`, `overrides.txt`,
`wla-receipt.json`, 12 notice/license files and a sanitized `acceptance-summary.json`. The selected
model software comprises 352 Python files, including training-related modules. It excludes the
complete training workspace, datasets, model weights/bundles, site configuration, credentials, venvs
and dependency caches. Full installation and acceptance reports remain local evidence. Dependencies
not carried in the archive still come from the approved index, so this is not a complete offline
mirror. Keep the matching checkout for entrypoints and viewer resources, and do not install `-e .`
over the delivered wheels.

The accepted dependency result is deliberately `clean=false`: Torch 2.11.0 requires Triton 3.6.0
and `nvidia-cusparselt-cu13==0.8.0`, while the receipt binds Triton 3.7.1 and the official aarch64
cuSPARSELt 0.8.1.post1 wheel. The installer accepts exactly those two metadata exceptions and rejects
any additional conflict or artifact mismatch. No third-party metadata or wheel tag was rewritten,
and installation does not use `--no-deps`.

This model prerelease is independent of the unchanged CPU bridge prerelease above. It does not add
Thor/ARM acceptance for the bridge, provide model assets, connect to a robot, grant actuation, or
install/restart G1 SDK, camera, controller or Revo2 hand services.

### Maintainer inputs

- **mondo_wla:** use the authorized project workspace or an authorized content-verified snapshot.
  Its private origin is `https://github.com/relliant/mondo_wla.git`. The source used for this repair
  contains required dirty/untracked files on top of `5bd680a81a2cd2c85a0f6049390af455db740d39`;
  cloning that revision alone does **not** reproduce it. The builder records selected file hashes
  and the actual dirty/unknown Git identity rather than claiming a clean upstream release.
- **Bridge transport sources:** obtain the fixed public Sonic tree and the tracked Revo2 bundle
  with the commands below. No GPU dependency is installed into the bridge environment.
- **Model native inputs:** use the six-wheel receipt-backed Thor input described below plus the
  official aarch64 cuSPARSELt 0.8.1.post1 compatibility wheel. Its SHA-256 must be
  `a09083b10c1290385107431c834d623580ff53df7dd5acd9b25f724e67fba8bf`; pass it with
  `--compatibility-wheel`. Do not rename/retag it, rewrite its metadata, or substitute an old venv/cache.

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
printf '%s\n' '2b6b45a1418f52ee149627895ed2324aa255dfdad41e2fee50027897cee6c3b6  deploy/components/revo2-source.bundle' | sha256sum -c -
git clone deploy/components/revo2-source.bundle "$REVO2"
test "$(git -C "$REVO2" rev-parse HEAD)" = 636c2eb7d56b66f208be72921bcffbd976005b88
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
original artifact hashes and unavailable-source-revision statements. The final model build used the explicitly authorized 352-file source snapshot whose selected-content
SHA-256 is `fa254d71c820da100c90a4dd3310a5e4ede4f480498f27ff53ba7ffdc4aef9b9`. Its base Git revision
alone is insufficient because approved modified/untracked modules are part of the selected snapshot.
Set `MONDO_WLA_SOURCE` explicitly to the supplied, content-verified authorized snapshot; do not infer
or reuse an older staged source directory. Select all real inputs before running the build:

```bash
export WLA_NATIVE_INPUT="$HOME/lsy/mondo-wla-deploy/runtime-deps/20261110-thor-inputs-yDWFAc"
export WLA_CUSPARSELT_COMPAT_WHEEL=/absolute/path/to/nvidia_cusparselt_cu13-0.8.1.post1-py3-none-manylinux2014_aarch64.whl
export MONDO_WLA_SOURCE=/absolute/path/to/supplied-authorized-352-file-snapshot
printf '%s  %s\n' a09083b10c1290385107431c834d623580ff53df7dd5acd9b25f724e67fba8bf \
  "$WLA_CUSPARSELT_COMPAT_WHEEL" | sha256sum -c -
```

On another authorized build host, transfer the complete verified input directory, official
compatibility wheel and source snapshot from the maintainer, then set the three variables to their
destination paths. The bridge prerelease above does not supply these inputs. Ordinary installers use
the accepted model delivery and do not need the source snapshots or original native-input directory.

```bash
cd "$MD_WLA_SOURCE_ROOT" || exit 1
(
set -euo pipefail
: "${MONDO_WLA_SOURCE:?Set the authorized source snapshot path}"
: "${WLA_NATIVE_INPUT:?Set the verified native input directory}"
: "${WLA_CUSPARSELT_COMPAT_WHEEL:?Set the official cuSPARSELt 0.8.1.post1 wheel path}"
test -d "$MONDO_WLA_SOURCE/src/md_wla"
test -f "$WLA_NATIVE_INPUT/native-wheel-receipt.json"
printf '%s  %s\n' a09083b10c1290385107431c834d623580ff53df7dd5acd9b25f724e67fba8bf \
  "$WLA_CUSPARSELT_COMPAT_WHEEL" | sha256sum -c -
uv run --no-project --python 3.12 python src/md_wla_deploy_kit/wla_environment.py \
  --role model --mondo-wla "$MONDO_WLA_SOURCE" --native-wheel-dir "$WLA_NATIVE_INPUT" \
  --compatibility-wheel "$WLA_CUSPARSELT_COMPAT_WHEEL" \
  --output runtime-deps/wheels/wla-model
uv run --no-project --python 3.12 python src/md_wla_deploy_kit/wla_environment.py \
  --role model --output runtime-deps/wheels/wla-model --verify-only
)
```

The builder checks actual wheel tags and the patched FLA cumsum content hash
`1fca8a60ea2620c24374dfac98b9c2cc4b102e499fc757455ea979adde82ebd0`.
The receipt's manylinux 2.27 target is nominal: Torch/Torchvision actually require manylinux 2.28,
causal-conv1d is Linux aarch64, and FLA wheels are pure Python.

When maintainers test a model delivery on this Thor, pass `--find-links
"$WLA_NATIVE_INPUT/wheels"` to the installer to reuse the separately staged CUDA dependency
wheelhouse. This is build/acceptance input, not an ordinary-user download path. Normal dependency
resolution remains enabled; other dependencies are fetched from the approved index.
Torch's metadata declares Triton 3.6.0 and cuSPARSELt 0.8.0, while the receipt-bound artifacts are
Triton 3.7.1 and official cuSPARSELt 0.8.1.post1. The dedicated
[wla-model-overrides.txt](../deploy/environments/wla-model-overrides.txt) scopes these two exceptions;
the dependency report truthfully remains `clean=false`. Any additional exception rejects the delivery.
The compatibility wheel retains its original filename, tag, metadata and SHA-256; it is not retagged.

### Installation checks performed

**Published bridge prerelease, 2026-11-10:** both wheels were rebuilt from the approved snapshot;
selected source hashes were unchanged before/after build, and the wheel Python bytes matched the
staged selection exactly. The file allowlist and wheel RECORD hashes passed. Normalized tar/gzip
metadata made repeated archiving of this same delivery byte-identical; this is not a claim about
wheel reproducibility across build toolchains. Build tools were Python 3.12.13, uv 0.12.3,
build 1.6.1, setuptools 84.2.1, and wheel 0.48.0.

A fresh Linux x86_64 / CPython 3.12.13 environment installed the relocated archive: 11 distributions,
clean `uv pip check`, no structured metadata violations, and no accepted exception. Seventeen
isolated BrainCo/Revo2, Sonic, viewer and deployment imports resolved inside the new venv; Torch was
neither installed nor imported. Direct module imports used explicit `MD_WLA_ROOT` and
`MD_WLA_SOURCE_ROOT` for the matching checkout. No device connection or service startup occurred.
The WLA/GR00T installer regression suite passed 44 tests. After upload, both the draft and published
prerelease attachments were downloaded again: their bytes, SHA-256, file set and delivery verification
matched the local candidate. The release is non-draft, remains a prerelease, and the repository remains
private. These checks do not establish ARM, Thor, GPU, model inference, camera, DDS or robot acceptance.

**Earlier installation work, 2026-11-10:** a separate local Python 3.12.13 environment installed a
bridge candidate and its public dependencies (11 distributions). Both `uv pip check` and the
structured metadata check were clean.
Thirteen isolated BrainCo/Revo2 and deployment-runtime imports resolved inside that venv; Torch
was absent. The source included the tracked Revo2 bundle, not a retained assets directory.
A separate fresh development environment also passed installation, dependency checking and imports.
That historical WLA/GR00T installer regression run passed 44 tests. The native-input verifier also
passed against all six actual staged Thor wheels after the exact artifact hashes were bound. The
current final delivery's separate 78-test clean-checkout result is recorded below.

**Historical rejected Thor attempt (superseded):** the first fresh Thor model environment installed successfully and imported Torch, Torchvision,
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
That historical v4 environment was therefore **not accepted**. This result is retained as failure
evidence and does not describe the later compatibility-wheel delivery or its final acceptance.

**Final model prerelease acceptance, 2026-11-10:** the exact final archive is 855373864 bytes with
SHA-256 `bbf96cc7406cab1bafe4c0d508639cc4789147a549481f0fc2e46c94225b359b`; deterministic reconstruction
and streamed verification of all 25 regular-file members passed. A fresh Thor environment used
Python 3.12.3, uv 0.11.28, driver 580.00, CUDA 13.0 and NVIDIA Thor compute capability 11.0. Normal
installation resolved 80 packages; all nine delivered distributions had receipt-bound local origins
and approved hashes, and installed payloads were checked file by file. The dependency result retained
exactly the two documented exceptions and `clean=false`. Fourteen import paths and all nine numerical
GPU checks passed, including actual cuSPARSELt FP16 2:4 sparse matmul; the loaded library was the new
environment's cuSPARSELt 0.8.1 runtime (encoded 801).

One offline Revo2 step-790 inference passed with the separately retained approved bundle and fixed
synthetic RGB/state/noise. The installed 352-file source snapshot matched the approved content hash;
raw and decoded outputs were finite and met the recorded shape/range contract. The clean deployment
checkout also passed 78 targeted WLA/GR00T installer regression tests. These are synthetic software
checks, not real-scene quality, task-success, real-time, robot-safety or full-suite claims. Acceptance
did not bind a service port, start an HTTP service, connect to a camera or robot, send actions, switch
the existing model stack, or modify G1 services.

The private draft attachments were downloaded and verified byte-for-byte against the final archive.
A separate fresh Thor installation from that relocated download completed in
`/home/nvidia/wla-model-finalacceptance.OftIWu/venv-final-05`: 80 packages were installed, all nine
delivered distributions had approved hash-bound local origins, the dependency result contained exactly
the two documented exceptions with `clean=false`, and every installed file from all nine wheel payloads
matched. This installation-only rerun did not repeat or claim a new GPU-kernel or model-inference result;
those results are the final04 checks above.

The private prerelease was published. A final post-publication re-download was not completed and was
skipped at the user's request; the verified evidence above is the exact-byte draft download and its
fresh relocated Thor installation, not a post-publication attachment-byte verification.

## 6. Thor GR00T client

Follow the concise [README install flow](../README.md#install) to download, extract and install the
recorded private Release. The current identity is Release
[`gr00t-client-v1.0.0-0bacead0d0c3`](https://github.com/relliant/mondo-wla-deploy/releases/tag/gr00t-client-v1.0.0-0bacead0d0c3),
archive `gr00t-client-1.0.0+0bacead0d0c3.tar.gz` (SHA-256
`072050e2b3fe9da621b13e1c7204881a71201299e91529c3656f06106d8bc9e9`), and deployment source
`9ecc8823eb99df89abec19934d959fd248821c09`. It supersedes
`gr00t-client-v1.0.0-834472eaa071`, whose `md_wla_gr00t_runtime` wheel put its own package directory
first on `sys.path`; that directory contains a regular `gr00t` package, so it shadowed the installed
NVIDIA `gr00t` and `gr00t.policy` could not be imported. Only that wheel changed; the other four are
byte-identical. The archive has a top-level `gr00t-client/` directory containing exactly five
client/runtime wheels, `requirements.txt`, and a v2 `wheel-receipt.json`.

The repository is private and requires an authorized account. The archive, its `.sha256` sidecar and
`thor-acceptance.json` were re-downloaded after publication and matched the built bytes. If an
authorized account cannot see the release, contact the maintainer rather than substituting another
package. An authorized workstation may download the archive and checksum and transfer them to Thor;
do not copy credentials to Thor.

Keep the matching repository checkout because entrypoints, helpers and viewer are not all packaged.
The installer validates the delivery and packaged `md_wla_common`/`md_wla_thor` source identity. The
v2 receipt binds its requirements; a legacy v1 receipt requires a separately reviewed requirements
file and leaves dependencies unbound. Do not install this repository into the GR00T client venv,
because it overlaps those packaged modules. Dependencies still resolve from the approved index, so
the archive is not a complete offline mirror. Maintainer build and receipt details remain in
[GR00T client release](gr00t_client_release.md).

Current release acceptance records a fresh Thor aarch64 installation with Python 3.12.13 and uv
0.11.28: 22 installed distributions, dependency checking, 12 isolated imports, the documented
`PolicyClient` and `run_inference_loop` smoke import, and entrypoint help. Four pre-existing
environments were preserved. Separately, 64 focused tests (installer, import-path and GR00T
client/adapter/viewer/recorded-replay) passed on the build host; the import-path test is the
regression guard for the `gr00t` shadowing this release fixes. This is package/layout acceptance
only; it does not imply GPU inference or hardware/robot operation. The earlier
`1.0.0+834472eaa071` acceptance used Python 3.12.3 and recorded the same distribution count.

## 7. GR00T model server

The released client was developed against the official NVIDIA repository at source reference
`865292ad82b985c02c06f5c4c65a4deaa21e88f2`. Acquire that exact tree under this repository without
overwriting an existing path:

```bash
cd "$MD_WLA_SOURCE_ROOT"
mkdir -p runtime-deps/sources
git clone --recurse-submodules https://github.com/NVIDIA/Isaac-GR00T.git \
  runtime-deps/sources/Isaac-GR00T
git -C runtime-deps/sources/Isaac-GR00T checkout --detach \
  865292ad82b985c02c06f5c4c65a4deaa21e88f2
git -C runtime-deps/sources/Isaac-GR00T submodule update --init --recursive
```

This pins a reproducible **source reference**, not an approved project checkpoint or a claim that
this commit has passed the project's CUDA/model acceptance. Review the platform guide at
`runtime-deps/sources/Isaac-GR00T/scripts/deployment/README.md` before its install scripts, which may
install system packages. At this revision the tracked `scripts/deployment/thor` symlink resolves to
`scripts/deployment/jetson`, and the Thor installer and activation script are present.

For an x86 NVIDIA dGPU satisfying the pinned guide's CUDA and FFmpeg requirements, the official
source install is:

```bash
cd "$MD_WLA_SOURCE_ROOT/runtime-deps/sources/Isaac-GR00T"
uv sync --python 3.12
```

On Jetson Thor, use the pinned platform procedure instead of the x86 root lock. The upstream guide
requires JetPack 7.2 / Jetson Linux 39.2, CUDA 13.2 and Python 3.12 at this revision:

```bash
cd "$MD_WLA_SOURCE_ROOT/runtime-deps/sources/Isaac-GR00T"
bash scripts/deployment/thor/install_deps.sh
source .venv/bin/activate
source scripts/activate_thor.sh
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
