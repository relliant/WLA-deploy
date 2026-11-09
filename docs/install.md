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
If this site provides the local proxy used for the installation review, check it with a small
request first. A different network must use its administrator-provided proxy or no proxy; do not
copy `127.0.0.1:7897` unless it actually exists on that machine.

```bash
export HTTP_PROXY=http://127.0.0.1:7897
export HTTPS_PROXY=http://127.0.0.1:7897
export UV_CACHE_DIR=/tmp/md-wla-uv-cache
curl -fsSIL --max-time 20 https://docs.astral.sh/uv/ | sed -n '1,5p'
uv --version
```

Stop if the configured proxy check fails; do not silently bypass site policy. `uv` may inherit a
user or site index (for example an internal mirror), so inspect `UV_DEFAULT_INDEX`, `UV_INDEX` and
`uv` configuration before resolving. Where direct PyPI is approved, add
`--default-index https://pypi.org/simple`; otherwise use the approved mirror. Do not change global
configuration and do not run these commands against an existing venv.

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

The hand SDK and project-specific `revo2_control` runtime are proprietary/authorization-gated;
no public compatible wheel source is known. Obtain the approved source/bundle and its checksum
from the hardware/project owner. After installing that SDK into a fresh 3.10 venv:

```bash
python3.10 -c 'import sys; assert sys.version_info[:2] == (3, 10)'
uv venv --python python3.10 .venv-md-wla-g1-hand
uv pip install --python .venv-md-wla-g1-hand/bin/python \
  -r deploy/environments/g1-hand.txt
# Install the authorized, checksum-verified Revo2 distribution here.
uv pip install --python .venv-md-wla-g1-hand/bin/python /path/to/authorized-revo2.whl
uv pip install --python .venv-md-wla-g1-hand/bin/python .
uv pip check --python .venv-md-wla-g1-hand/bin/python
.venv-md-wla-g1-hand/bin/python -c 'import revo2_control, md_wla_robot'
```

Copy the provided service template only after setting its user, checkout root, venv and serial
identities. Discover and record both adapters; never guess `/dev/ttyUSB*`. First run the launcher
with `--print-argv` and follow the commissioning/stop procedure in the operations documentation.
Do not enable or start a service as an installation smoke test.

## 5. Thor WLA environments

### CPU bridge

```bash
uv venv --python 3.12 .venv-md-wla-thor-bridge
uv pip install --python .venv-md-wla-thor-bridge/bin/python \
  -r deploy/environments/thor-bridge.txt
```

The bridge also imports selected `md_wla` client modules. Its recorded source remote is
`https://github.com/relliant/mondo_wla.git`, but anonymous HTTPS returned 404 during this
installation review. Obtain authorized access, an approved commit, redistribution terms and a
project-provided reduced-client build procedure/wheel from the project owner. Local dirty files are
not an upstream release. Do **not** run a generic `uv build` of full `mondo_wla`: its wheel metadata
may pull training/GPU dependencies and is not equivalent to the reduced deployment client. Verify
the supplied wheel's SHA-256, dependencies and ownership of only the intended `md_wla` namespace,
then install it and this repository:

```bash
sha256sum -c /path/to/authorized-md-wla-client.sha256
uv pip install --python .venv-md-wla-thor-bridge/bin/python \
  /path/to/authorized-md-wla-client.whl .
uv pip check --python .venv-md-wla-thor-bridge/bin/python
```

Until that procedure/wheel and its source revision, permission and hash are supplied, a new-machine
WLA bridge installation is blocked. The old `bridge-runtime.txt` freeze relies on removed local
wheels, `--no-deps`, and unsafe index selection; it is historical evidence, not this default.

### GPU model runtime

Use an environment matching the actual JetPack/CUDA/TensorRT platform and the authorized model
wheel's metadata, then install this repository into that same `MODEL_PYTHON` environment. The
old `thor-runtime.txt` freeze includes private/custom CUDA wheels and is not a portable spec.
Project WLA checkpoints, normalization data and the `md-wla-deploy` wheel have no verified public
source in this repository, so obtaining their approved versions and hashes is blocking.

Official system references: [JetPack](https://developer.nvidia.com/embedded/jetpack),
[TensorRT](https://docs.nvidia.com/deeplearning/tensorrt/latest/installing-tensorrt/overview.html),
[ONNX Runtime](https://onnxruntime.ai/docs/install/), and
[CycloneDDS](https://github.com/eclipse-cyclonedds/cyclonedds). Platform packages must match the
device; do not infer an aarch64 wheel from an x86 installation.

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
  --venv .venv-md-wla-gr00t-client --python "$(uv python find 3.12)"
source .venv-md-wla-gr00t-client/bin/activate
uv pip check
python -I -c \
  'from gr00t.policy.server_client import PolicyClient; from gear_sonic.scripts.run_vla_inference import run_inference_loop; import md_wla_thor, revo2_control; print("GR00T client imports OK")'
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

Install the full server in its own GPU checkout using the selected upstream revision and its
platform guide. Current upstream uses Python 3.12 and has separate dGPU and Jetson Thor procedures. Do not run a
generic x86 lock on aarch64. For a supported dGPU:

```bash
cd /path/to/Isaac-GR00T
# Verify `git rev-parse HEAD` equals the approved revision first.
uv sync --python 3.12
uv run python -c 'import gr00t; print("GR00T server import OK")'
```

On Jetson Thor, follow the pinned upstream platform guide instead. Upstream explicitly warns that
`uv run` will re-sync the x86 root lock and destroy the platform-specific environment; activate it
and use plain `python`:

```bash
cd /path/to/Isaac-GR00T
bash scripts/deployment/thor/install_deps.sh
source .venv/bin/activate
source scripts/activate_thor.sh
python -c 'import gr00t; print("GR00T Thor server import OK")'
```

A project-specific G1/Revo2 checkpoint, processor configuration and normalization files are not
publicly identified. They must be supplied with hashes by the project owner; public base GR00T or
SONIC weights are not substitutes. Isaac-GR00T also documents gated Hugging Face access for its
Cosmos backbone. Once approved assets exist, a non-actuating server command is:

On dGPU, the corresponding command is:

```bash
uv run python gr00t/eval/run_gr00t_server.py \
  --model-path /absolute/path/to/APPROVED_CHECKPOINT \
  --embodiment-tag NEW_EMBODIMENT \
  --host 127.0.0.1 --port 5550
```

On Jetson Thor, after the activation shown above, run the same script with plain `python` (never
`uv run`) and the same reviewed arguments.

Starting that server is operational work, not an install check; it was not done during this change.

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
