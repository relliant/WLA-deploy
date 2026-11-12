# GR00T N1.7 recorded replay

This document covers the official SONIC/GR00T adapter and the older offline HTTP replay tool. The official adapter has recorded-memory and opt-in live entry points; only recorded-memory/GPU and simulated lifecycle tests have been run here. No physical robot validation has been performed. The user has confirmed the physical SONIC decoder version as 1.1; older HTTP reports are preserved unchanged.

## Official PolicyClient loop

`scripts/gr00t_official_client.py` is the thin State44/Revo2 adapter for SONIC's official
`gear_sonic/scripts/run_vla_inference.py` loop. It does not implement another scheduler:
inference remains completion-based at 2.5 Hz, publication is 50 Hz, latency compensation
starts at `round(inference_seconds * 50)` clipped to rows 0–39, and row 39 is repeated until
a newer chunk replaces it. Pause suppresses publication while inference continues.

For recorded, non-actuating integration, import:

```python
from gr00t_official_client import run_recorded_official_loop

result = run_recorded_official_loop(sample, policy_client, publish_steps=8)
```

`sample` may be `gr00t_adapter.Observation` or a mapping containing `video.ego_view`,
`state.body`, `state.left_revo2`, `state.right_revo2`, `state.projected_gravity`, and
`prompt`. The returned body packets and hand rows are memory captures. No body or hand
command socket is constructed. The same official selected row is used for the native-v4
64D token and both six-channel Revo2 SDK targets, without hand rescaling.

The runnable CLI is opt-in and leaves existing entries unchanged. Recorded mode is:

```bash
python scripts/run_entry.py gr00t_official_client.py \
  --recorded-sample /path/to/sample_00.npz \
  --prompt 'Pick up the white block and place it on the blue plate.' \
  --policy-host 127.0.0.1 --policy-port 5550 --publish-steps 8
```

Thor uses an independent ordinary-wheel environment and does not use `PYTHONPATH`. Ordinary users
install the formal private Release
[`gr00t-client-v1.0.0-0bacead0d0c3`](https://github.com/relliant/mondo-wla-deploy/releases/tag/gr00t-client-v1.0.0-0bacead0d0c3),
which contains five wheels, `requirements.txt`, and `wheel-receipt.json`; they do not need the four
build source trees. The repository must be checked out at the matching tag/source
`9ecc8823eb99df89abec19934d959fd248821c09` for the packaged code-identity check; the identity covers
`md_wla_common`/`md_wla_thor` runtime content only, so unrelated tracked edits elsewhere do not
change it. The superseded `gr00t-client-v1.0.0-834472eaa071` left the runtime package directory first
on `sys.path`; the `gr00t` package inside it then shadowed the installed NVIDIA `gr00t` and made
`from gr00t.policy.server_client import PolicyClient` fail with `ModuleNotFoundError: No module named
'gr00t.policy'`. Use the current release.

Follow [Thor GR00T client installation](install.md#6-thor-gr00t-client) for the guarded authenticated
download, external checksum verification, extraction to `runtime-deps/wheels/gr00t-client`, and
installation. GitHub CLI comes from [cli.github.com](https://cli.github.com/) and requires access to
the private repository. Do not copy credentials to Thor; downloading and verifying on an authorized
workstation and then transferring the two assets is supported. Existing archives, extracted output,
venvs, or dirty checkouts must not be overwritten.

The installer verifies the v2 receipt, its bound requirements, and every wheel before creating the
new environment, then runs `uv pip check`. A v1 delivery is accepted only with an explicit reviewed
`--requirements` file and remains dependency-unbound. Third-party dependencies are normally
resolved online; this is not a complete offline mirror. Do not install this repository package into
the client venv because its namespaces overlap the runtime wheel.

Earlier Thor aarch64 installation, isolated-import, startup-help, and loopback tests used historical
v1 wheel sets (`1.0.0+58caa12d7336` on 2026-11-05 and `1.0.0+a36bbb962b9e` on 2026-11-06).
Those archived results remain evidence only of those runs. The formal v2 release separately passed
aarch64 client acceptance with Python 3.12.3, uv 0.11.28, 22 distributions, `uv pip check`, 12
isolated imports, the documented `PolicyClient` plus `run_inference_loop` smoke import, entrypoint
`--help`, and 24 focused tests. This recorded evidence does not assert current Thor connectivity;
no GPU inference or hardware/robot validation was performed. The historical fake loopback policy produced eight matching body/hand rows without robot
subscriptions or action sockets; see `docs/archive_index.md`.

The wheels contain the original Isaac PolicyClient modules, SONIC shared loop, camera wire
schema, md_wla flat runtime modules, and Revo2 protocol modules. They intentionally exclude
model weights, CUDA, FlashAttention, training dependencies, and another scheduler.

Live use is opt-in through the existing Thor startup and its normal discovery, clock,
identity, and actuation checks. The following is a deployment command, **not part of the
non-actuating validation performed here**:

```bash
bash entrypoints/thor/gr00t_thor_live.sh \
  'Pick up the white block and place it on the blue plate.' 60
```

No bundle or separate observation-layout file is needed. Neither `MD_WLA_BUNDLE` nor
`GR00T_OBSERVATION_CONFIG` is used. The wrapper defaults to `127.0.0.1:5550`;
pass `--gr00t-policy-host` and `--gr00t-policy-port` only to override them.

Environment installation and this manual live command are separate steps. Installing or
checking `.venv-gr00t` never starts a controller, driver, service, model server, or robot
connection. The live wrapper resolves the deployment root from its own location and directly
executes `.venv-gr00t/bin/python -I -m md_wla_thor_start`; it does not activate or modify
the old bridge. The installed module imports the installed adapter, not an older adapter
in `tools/`. The wrapper passes the existing `tools/md_wla_brainco_hand_mapping.json`
explicitly via `--hand-mapping`; this site-owned mapping is not copied into the wheel.

The wrapper explicitly passes both `--permit-body-actuation` and `--permit-hand-actuation`;
resuming publication therefore permits both body tokens and hand targets. This GR00T
integration uses the live branch selected by `--permit-body-actuation`; the lower-level
legacy capture branch without that flag is not a supported GR00T capture entry. For
non-actuating GR00T validation, use the recorded-memory entry above instead.
The live branch constructs one
observation source, one native-v4 body sink, and at most one `Revo2HandCommandSender`, then
injects those objects into SONIC `main(..., runtime=runtime)`. It does not start a robot
controller or the persistent hand executor. The robot console continues to own controller start/stop and
initial pose; typing `i` or `k` on this Thor console sends no controller command. Fresh hand targets publish
directly under the explicit hand permit, without body-heartbeat or arm/enable interlock; explicit `hold`,
`disarm`, and `stop` retain the sender's current semantics. `p` pauses/resumes official-loop action
publication. Cleanup stops hand publication, clears the source state, and closes the single source/senders
before closing the PolicyClient.

The lower-level `--live-runtime-factory module:callable` entry remains available for a
deployment that already owns all of those objects. Its factory receives `policy=` and
`prompt=` and must return `LiveOfficialRevo2Runtime`; it must not create a second controller
or Revo2 session.

The GR00T branch bypasses the legacy WLA bundle loader and HTTP receipt/model worker.
It reuses the existing camera (`ego_view`), body (`g1_debug`) and hand feedback interfaces.
The generated site profile takes the body-joint names from the existing body telemetry;
the hardware order agrees with SONIC's G1 indices and the training dataset's body29 layout.
No WLA weights, tokenizer, normalization, or additional layout config is read. The official
server loads the GR00T checkpoint and owns its preprocessing. Legacy WLA startup continues
to use its original bundle loader. Existing clock renewal is reused for long runs,
and a positive `--duration-s` bounds the run. The loop starts paused; `p` resumes publishing.

Recorded GPU acceptance: `official-loop-v3/report.json` in the Isaac release artifacts
contains four samples with exact direct-inference agreement, 32 matched native-v4 body
packets and paired hand rows, normal server shutdown, and zero robot commands.

## Historical HTTP replay contract

- Request: `gr00t.g1.revo2.request.v1`
- Response: `gr00t.g1.revo2.response.v1`
- State44: `body[29]`, `left_revo2[6]`, `right_revo2[6]`, `projected_gravity[3]`
- Action76: `motion_token[64]`, `left_revo2[6]`, `right_revo2[6]`
- One RGB image and the original recorded prompt
- 40 action rows at 50 Hz, anchored to the observation capture timestamp
- Request-level seed for direct/service equivalence

The current official adapter reads projected gravity added to the native body observation
from the LowState quaternion, using SONIC's inverse-rotation convention. It does not add
provenance, timestamp-proof, or extra observation-validation gates. The old State41
interface remains compatible with packets that do not include the additive gravity field.

## Start the service

Use the Python environment that can import Isaac-GR00T and its CUDA dependencies:

```bash
source /home/sia_luo/Project/Isaac-GR00T/examples/g1_revo2/activate_local.sh
python scripts/gr00t_model_service.py \
  --model-path /home/sia_luo/Project/Isaac-GR00T/artifacts/g1_gr00t_white_block_1101/checkpoint-2342 \
  --backbone-model-path /home/sia_luo/Project/Isaac-GR00T/pretrained_models/Cosmos-Reason2-2B \
  --isaac-root /home/sia_luo/Project/Isaac-GR00T \
  --host 127.0.0.1 --port 18078 --no-robot
```

The service loads the policy with local-files-only runtime overrides, executes one inference at a time, and exposes only:

- `GET /ready`
- `POST /infer`

The process is shut down with SIGINT or SIGTERM. It refuses non-loopback binding. Readiness and every response include the source transfer-manifest identity, `decoder_identity: "unknown"`, and `physical_control_ready: false`.

## Replay and compare

First run Isaac-GR00T's `export_inference_samples.py` and `inference_smoke.py`. Then compare service output against the direct `actions.npz` using the same base seed:

```bash
python scripts/gr00t_recorded_replay.py \
  --samples-dir /path/to/exported-samples \
  --direct-actions /path/to/direct-smoke/actions.npz \
  --model-path /home/sia_luo/Project/Isaac-GR00T/artifacts/g1_gr00t_white_block_1101/checkpoint-2342 \
  --service-url http://127.0.0.1:18078 \
  --seed 123 --output /tmp/gr00t-replay.json \
  --skip-checkpoint-hashes
```

Omit `--skip-checkpoint-hashes` for a full release validation. The selector always checks strict manifest structure, paths, sizes, safetensors index membership, and the processor contract; the option only avoids hashing the multi-gigabyte files again after prior verification.

Replay uses separate offline memory sinks: body packets contain only the 64-dimensional motion token, while left and right hand arrays remain separate. Scheduling never reanchors a plan after inference. It drops rows whose 20 ms validity interval has ended and rejects a plan after its original 0.8-second window expires. A slow real inference can therefore produce zero executable rows while still providing a valid direct/service numerical comparison.

The recorded samples are training-source interface smoke fixtures, not a held-out evaluation or evidence of task generalization. Successful replay is not evidence of robot deployment readiness.

## Verified local run — 2026-11-03

Job 82055 checkpoint2342 was tested on the local RTX5880-Ada-48Q using Python3.12.13,
Torch2.9.0+cu128, Transformers4.57.3 and BF16 inference. Evidence is under
`/home/sia_luo/Project/Isaac-GR00T/artifacts/g1_gr00t_white_block_1101/`:

- `environment-check-v3/report.json`: CUDA matmul, FlashAttention, Torchvision NMS and actual
  TorchCodec/FFmpeg decoding passed. NVML warning remains; no driver changes were made.
- `direct-inference-v1/report.json`: all four real samples passed; warm latency145–162ms,
  model load29.07s, initial warmup1.74s, peak allocated GPU memory6,369,149,952bytes.
- `service-replay-cold-v1.json`: all outputs exactly matched direct inference. The first
  request took0.954s and was correctly rejected as expired; no packets were captured for it.
- `service-replay-warm-v1.json`: both comparison and timing passed for all four samples.
  Service inference147–164ms, maximum absolute difference0 in every named action field,
  8–9expired prefix rows dropped, 31–32body/hand rows captured per chunk.

Readiness means the model loaded, not that first-call kernels are warmed. Perform a recorded,
non-actuating warmup before measuring latency; never hide a cold-call timeout by changing the
observation anchor. The validation service was stopped after testing. No production process,
robot controller, robot command socket, Thor runtime, or OSS release was changed.

Focused tests:24new GR00T tests plus75legacy regression tests passed in the local environment.
