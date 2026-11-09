# Read-only web viewer

A monitoring page for one running Thor sender. It shows the measured 29-DOF body
pose, both hands, the camera frame, the token telemetry and the per-joint curves.

**It cannot control the robot.** There is no arm, enable, stop, mode or plan
endpoint, and every mutating HTTP verb is answered with `405`. The page reads
four URLs; nothing else exists.

## Why it lives on Thor

The sender already subscribes to the camera, the body observation feed and the
hand feedback, and it already holds the model plan. Mounting the page inside that
process adds **no socket and no robot-side traffic**. A separate process would
have to subscribe a second time to the same topics, which the robot would then
serve twice.

```
G1 camera 5555 ─┐
G1 body   5557 ─┤
G1 hands  5561 ─┴─> ShadowSource (existing) ─┐
                                             ├─> bounded store ─> HTTP ─> browser
model plan row ─────> InferencePump (existing)┘
```

### GR00T live sender

The GR00T live branch uses the same store, HTTP server and page. Its official
SONIC loop replaces the WLA `InferencePump` in the diagram above: the source-owner
loop samples existing sensor caches at up to 20 Hz, including while publication
is paused. It does not add camera/body/hand subscriptions. Camera rendering in
the browser remains approximately 5 Hz.

The selected GR00T row supplies token telemetry and the six model-target channels
per hand, without additional normalization or scaling. Body poses come from
measured joints and optional robot-side decoded/DDS-commanded telemetry, **not**
from the 64-dimensional motion token. The hand published stream comes from the
sender's held targets, not a copy of the model-target stream. Missing or expired
telemetry remains unavailable. Body target telemetry requires a compatible G1
controller publishing `body_targets`; DDS write acceptance is not actuator acknowledgement.

GR00T does not supply WLA canonical-body diagnostics or WLA pump timing, so those
panels remain unavailable. Viewer sampling errors do not interrupt action
publication; an explicitly requested viewer that cannot start prevents live
startup. The page never changes the control enable, pause or hand-mode decisions.

Add `--viewer` to the existing GR00T live command after installing a client
containing this integration. The already-published older client release is not
updated by changing the checkout. GR00T starts paused: follow the existing Thor
`p` / G1 handover procedure, not WLA's `BODY_STREAM_PUBLISHING` log. Starting the
viewer is not permission to start actuation.

### Assets in an installed-client deployment

The client wheel contains Python modules, **not** `web/viewer` or generated
`assets/viewer`. Prepare and synchronize both resource directories separately,
including the vendor bundle and licenses described below. A complete source
checkout can resolve the page through `MD_WLA_SOURCE_ROOT`; an installed-client
layout can set `MD_WLA_VIEWER_STATIC` to the absolute path of the synchronized
`web/viewer` directory and pass `--viewer-assets` for the generated payload. The default payload is
`MD_WLA_ROOT/assets/viewer`. Do not assume installing a wheel also installs these
resources, or that a source change has updated an existing Thor installation.

## Generating the assets

The payload is not committed. `assets/` is git-ignored, exactly like the model
assets. Generate it once, and again whenever a URDF changes:

```bash
python3 src/md_wla_deploy_kit/prepare_viewer_assets.py
```

Inputs (override with `--g1-urdf`, `--revo2-dir`, `--output`, `--joint-contract`):

| Input | Default |
| --- | --- |
| body URDF | `WholeBodyControl-PolicyTraining/data_processing/assets/unitree_g1/g1_custom_collision_29dof.urdf` |
| hand package | `assets/revo2_description` |
| joint contract | `native/md_wla/body_observation.hpp` |
| output | `assets/viewer` |

Output:

| Path | Content |
| --- | --- |
| `assets/viewer/robot.json` | body transform tree, 29 joints, limits, mesh references |
| `assets/viewer/hands.json` | both hands, 11 joints each, six-channel mapping |
| `assets/viewer/asset-manifest.json` | source paths, SHA-256, compression sizes, licences |
| `assets/viewer/meshes/**/*.STL.gz` | losslessly gzipped visual STL |

The generator asserts three things and fails rather than guessing:

1. `robot.json`'s 29 joint names, **in order**, equal `BodyJointNames()` in
   `native/md_wla/body_observation.hpp`. The viewer indexes the published
   `body_q` by that order, so a silent mismatch would draw a plausible but wrong
   robot. This assertion is also a permanent test: reordering the native joints
   breaks the test immediately.
2. Each hand has exactly 11 movable joints, and the six channels cover all of
   them with no gap and no duplicate.
3. Every `visuals[].mesh` reference resolves to a file that was written.

`assets/viewer/vendor/three.bundle.js` (Three.js 0.180 + OrbitControls + STLLoader,
MIT) and `assets/viewer/licenses/` are copied in once; they are not produced by
the generator.

## Starting the page

```bash
python3 scripts/md_wla_thor_start.py \
  ... \
  --permit-body-actuation --permit-hand-actuation \
  --viewer
```

| Flag | Meaning |
| --- | --- |
| `--viewer` | serve the page (default off) |
| `--viewer-port` | page port; default is the policy port plus 1000 (`19077`) |
| `--viewer-bind` | default `0.0.0.0`; pass `127.0.0.1` to require a tunnel |
| `--viewer-assets` | payload root; default `<repo>/assets/viewer` |

The sender prints one line at startup:

```
VIEWER_READ_ONLY http://127.0.0.1:19077/
```

Open `http://<thor-ip>:19077/` from a machine on the same network.

### Over an SSH tunnel

To keep the page off the LAN, bind it to loopback and forward the port:

```bash
# on Thor's side
--viewer --viewer-bind 127.0.0.1

# on the workstation
ssh -N -L 19077:127.0.0.1:19077 <thor-host>
# then open http://127.0.0.1:19077/
```

## Checking the page with no robot

```bash
python3 scripts/md_wla_viewer.py --demo --port 19077
```

That serves the same page from synthetic samples and prints
`SYNTHETIC DEMO`. It loads no model, opens no robot socket and publishes
nothing. Use it to verify the layout and the 3D scene before a hardware run.

### Real inference without robot feedback

Use the existing model service and a real recorded observation history, not the
synthetic demo. On Thor, from the deployment root:

```bash
.venv-md_wla-bridge/bin/python -I -B tools/md_wla_viewer_recorded.py \
  --request assets/inputs/recorded-request.json \
  --bundle releases/md_wla-revo2-job65887-step2200/bundle \
  --port 19078 --duration-s 600
```

This is an independent, bounded preview alongside the demo on 19077. It repeatedly
submits the same recorded history to the real loopback inference service. Only
the diagnostic input clock is translated; response deadlines are not renewed and
expired plan rows are not emitted. It does consume GPU inference capacity, so do
not run it alongside a hardware sender that needs that same model service.

- Blue hands: real model targets from an accepted prediction.
- Amber hands: the current row encoded into `revo2.command.v3`, MessagePack
  round-tripped and contract-validated **locally**, not sent to hardware.
- Green hands: unavailable, because there is no real hand feedback.
- Body and camera: the recorded input context, **not live feedback**. No decoded
  body targets are available on Thor.

The page says `REAL INFERENCE / RECORDED INPUT / NOT SENT`, and relabels the
published overlay as `command preview (NOT SENT)`. These two overlays can coincide
exactly: normalized model hand targets need no additional conversion in this
contract. Disable either overlay to inspect the other. Actual publication rates
and hardware agent state remain unavailable, rather than being fabricated.

`infer ms` is the measured HTTP model-service round trip, including request and
response processing; it is **not isolated GPU kernel time**. This mode does not
construct a robot command publisher, bind ports 5556/5560, arm hands, or start a
controller. The model service itself must already be running.

## What the page shows

| Panel | Content | Source |
| --- | --- | --- |
| 3D body | measured / decoded / DDS-commanded poses | joint array cache plus optional robot `body_targets` |
| 3D hands | three overlaid poses per hand | see below |
| camera | newest `ego_view` frame | `last_camera_jpeg` on the observation layer |
| streams | body heartbeat, hand agent mode, packet counters | the sender's own status |
| token | frame index, L2 norm, first 8 of 64 values, age | the emitted plan row |
| inference | latency per plan, plan rate, publish rate | the pump's own worker timings |
| hand channels | measured / model / published per channel | the three hand sources |
| canonical body | raw slots 78..106 and active masks; not radians | opt-in predictor diagnostic |
| joint curves | 10/30/60 s per-joint history, click a joint to add | `/api/history` |

### Reading the inference panel

| Field | Meaning |
| --- | --- |
| `infer ms` | one call to the model service, measured inside the worker thread |
| `infer avg` | mean of the last 32 calls |
| `prepare` | building the observation request, also worker-side |
| `plan rate` | plans actually accepted per second, not a configured target |
| `publish rate` | token packets put on the wire per second |
| `plans` / `late` | accepted plans, and plans that missed their own 1 s window |

Both latencies are timed in the worker, not by the control loop: the loop runs at
about 2 ms and polling it would quantise every number to that period. The
sparkline carries no axes because the table above it is the source of the exact
values; the canvas only shows whether the trend is flat, drifting or spiking.

A `None` field means the stage has not produced a sample yet, and is shown as
`unavailable` rather than `0`. In `--demo` mode every number here is synthetic.

Each stream carries an age badge. A stream that has not arrived shows
`unavailable` and is never drawn at zero, because zero is a valid joint angle and
a valid hand channel — a plausible-looking zero would be worse than a gap. For
the same reason a curve breaks where samples are missing instead of interpolating
across the gap.

## Body and hand overlays

Hands can be compared three ways because all three are six-channel vectors of the
same shape:

| Stream | Colour | Meaning |
| --- | --- | --- |
| measured | green | what the hand agent reports back |
| model target | blue | the plan row the model emitted |
| published | amber | what the sender last put on the wire |

Body overlays now have separate controls and matching curves:

- **Green / measured**: 29 measured joint angles, hardware order, radians.
- **Blue / decoded target**: robot-side SONIC action after permutation, action
  scaling and default-angle addition, before source-transition blending.
- **Amber / DDS commanded**: the final 29 positions in the DDS payload, copied
  only after `Write` returns true. This is host write acceptance, **not actuator
  acknowledgement** and not proof that the robot reached the target.

The optional `body_targets` extension rides the existing measured observation
socket. It declares `md_wla.body_targets.v1`, exact `BodyJointNames()` order,
`radian` units, source (`thor_token`, `local_reference`, or unattributed), and
original inference/write timestamps and indexes. Thor uses the measured robot
clock mapping; repeated observation envelopes never renew a target's age.
Each target expires independently after 500 ms. Missing, stale or invalid data
stays null rather than becoming a zero pose. Old native binaries still supply
measured body data but cannot supply blue/amber poses.
History retains each stream's mapped source timestamp and index separately from
viewer receipt time. Cached samples are deduplicated, and curves use their own
source times rather than making independently aged measurements look simultaneous.

The 500 Hz writer performs no telemetry JSON serialization or socket IO. Its
fixed-size copy uses a non-waiting mutex attempt and can drop diagnostics under
contention. Serialization happens on the existing control-thread observation
path. None of these fields participates in action selection or hand interlocks.

### Canonical body slots 78 through 106

The separate **canonical body** panel displays 29 raw model numbers and their
per-row training masks. They are captured from the actual `[50,128]` predictor
output before `decode_action`, using the serving policy's `predictor=` extension;
there is no second inference and no global monkeypatch. The optional HTTP field
is `canonical_body` with schema `md_wla.canonical_body.diagnostic.v1`.

Enable capture explicitly in the **model-service process environment**:

```bash
export MD_WLA_CANONICAL_BODY_DIAGNOSTICS=1
# Then start the existing model-service launcher using the selected bundle.
```

For systemd-managed serving, set this environment variable in the service's
approved configuration before a planned restart; exporting it in the sender's
terminal does not change an already running model service.

The panel selects the current 30 Hz row of the accepted one-second plan and
shows its plan row index and age. Expired/mismatched plans are unavailable.
The current Revo2 mapping has **all 29 body slots inactive**. Their real numeric
outputs can be inspected but are not supervised body targets. Normalization,
physical units and joint ordering remain explicitly unknown; canonical values
never enter body FK, token packets, hand commands or motor commands. A future
bundle needs an explicit units/order/denormalization contract before a canonical
pose overlay can safely be added.

### Replaying the controller's own logs

`q.csv` records measured angles. `action.csv` records **raw decoder actions in
policy order**, not absolute joint radians; the earlier assumption that it could
directly drive a target overlay was incorrect. The converter preserves those
values for inspection, but raw/legacy timelines now show measured body only.
Only a timeline explicitly converted with the exact controller mapping and
declaring `body_model_representation=absolute_joint_radians_hardware_order` may
provide a blue pose. The converter does not invent that conversion.

```bash
# 1. on the robot, run the controller with logging on
./g1_deploy_onnx_ref ... --enable-csv-logs --logs-dir logs/run-01

# 2. bring the directory to the host with the viewer assets

# 3. build a compact timeline (recommended: it is ~100 KB per 3 s)
python3 src/md_wla_deploy_kit/prepare_viewer_replay.py \
  --logs logs/run-01 --output assets/viewer/replay-run-01.json

# 4. serve it; no model and no robot are touched
python3 scripts/md_wla_viewer.py --replay assets/viewer/replay-run-01.json --port 19078
```

The page shows `ROBOT LOG REPLAY`. Rows are paired on the CSV `index` column only;
a tick present in one file and absent in the other is dropped, never interpolated.

What each file supplies:

| File | Meaning | Strength |
| --- | --- | --- |
| `q.csv` | measured joint positions written per tick | strong |
| `action.csv` | raw policy-order decoder action, not absolute joint radians | strong |
| `left_hand_q.csv` / `right_hand_q.csv` | measured hand channels | medium |
| `left_hand_act.csv` / `right_hand_act.csv` | hand target the agent was sent | medium |

Live target telemetry is preferred when comparing physical poses: it records
the actual conversion and final write instead of reconstructing them from logs.

### The hand pose is an impression, not a measurement

`hands.json` declares two conventions that the URDF does not fix:

* **direction**: `0 = open, 1 = closed`. The reasoning is that every URDF limit
  runs `0 → positive` and `raw_to_normalized` is monotonic, so a larger
  normalised value is a larger joint angle. This is **not verified on hardware**.
* **coupling**: each joint driven by a channel follows that channel scaled by its
  own URDF limit, the same strategy as the reference
  `inspire-six-channel-proportional-v1`.

So the rendered finger shape is a six-channel impression. It is not a measured
joint angle and not a calibrated mechanical coupling inverse. If the fingers fold
the wrong way on the real robot, tick **flip finger direction** on the page: it
inverts the preview only and changes no commanded value.

### Hand mounting orientation

The fixed Revo2 mount follows `robot_data_quality_web`: left
`Rx(-90°) * Ry(+90°)`, right `Rx(+90°) * Ry(+90°)`. In `wxyz` order these are
`[0.5, -0.5, 0.5, -0.5]` and `[0.5, 0.5, 0.5, 0.5]`. Hand +Z follows the
flange +X (forearm); palm +X points inward (left -Y / right +Y); the thumb side
(left -Y / right +Y) points along flange +Z. A shared `Ry(+90°)` aligns the
fingers but leaves the palms rotated incorrectly.

Hands remain children of the `*_rubber_hand` flange nodes with zero local mount
translation: those nodes already contain the flange offset and wrist motion.
Do not add another flange translation or reverse wrist/channel values. The
**flip finger direction** option changes finger articulation, not this mount.

After changing the generator, run
`python3 src/md_wla_deploy_kit/prepare_viewer_assets.py` to refresh the ignored
local assets. A remote viewer also needs the regenerated `assets/viewer/`
and updated static files copied using the deployment procedure below, followed
by a browser reload. Editing the generator alone does not update a running
page's loaded hand geometry. This display-only correction needs no controller
rebuild or changes to robot commands.

## HTTP surface

| Route | Content |
| --- | --- |
| `GET /` | the page |
| `GET /static/<file>` | page assets from `scripts/viewer_static/` |
| `GET /assets/<file>` | `robot.json`, `hands.json`, gzipped STL |
| `GET /api/snapshot` | newest coherent sample of every stream |
| `GET /api/history?after=N` | bounded joint history (`3000` rows) |
| `GET /api/camera` | newest camera frame, bytes untouched |

`POST`, `PUT`, `PATCH` and `DELETE` all return `405`. A cross-origin `Origin`
header is refused. Path traversal is refused. Only the standard library is used,
and the page loads no CDN resource and needs no Node build.

## Deployment note

2026-10-26 deployment completed: Thor modules/static content match this repository;
the robot's final `assets/native-controller/g1_deploy_onnx_ref` advertises
`body_targets_telemetry=true` and passed no-device engine/argv checks. The formal
release remains `md_wla-g1-controller-native-v4`, SHA-256 `b5ce53a4...8917e9`.
The model user service is now `md_wla-thor.service`, installed from
`deploy/md_wla-thor.service` with canonical diagnostics enabled. A real recorded
inference returned `[50,29]` raw canonical body values with every body mask false.
The historical deployment receipt was removed after verified local archiving; see [the local archive index](archive_index.md).

No robot controller or sender was started during this deployment. Restore the
Thor wired address/route before a live test; management Wi-Fi access is not a
replacement for the configured `.123.222` / `.123.164` action data path. Live
body target telemetry and physical behavior of this updated binary still need
on-site acceptance.

`sync_deployment.py` transfers flat `.py` files only, so it delivers
`scripts/md_wla_viewer.py` but **not** `scripts/viewer_static/` or
`assets/viewer/`. Copy those two trees by hand:

```bash
rsync -av scripts/viewer_static/ <thor>:<tools>/viewer_static/
rsync -av assets/viewer/ <thor>:<repo>/assets/viewer/
```

Then start the sender with `--viewer` (add `--viewer-assets` if the payload is
not at `<repo>/assets/viewer`).

For the new body target streams, a Python/static-file sync is **not sufficient**:
when deploying again, regenerate the `native_v4` controller with this repository, build/test it using
the existing no-device checks, and install the reviewed binary during a planned
robot shutdown. Its `--md-wla-build-info` reports body-target telemetry capability.
For canonical capture, sync `md_wla_canonical_diagnostics.py` and the serving owner,
enable the opt-in environment above, and restart the model service in a planned
window. Restart the Thor sender to load the new observation adapter. No changes
are applied to running services merely by editing this repository.

## Tests

```bash
python3 -B -m pytest tests/thor_ops/test_viewer_assets.py \
                   tests/thor_ops/test_viewer_store.py \
                   tests/thor_ops/test_viewer_server.py \
                   tests/thor_ops/test_viewer_hook.py -q
```

The asset tests read the archived URDF sources and skip when those are absent.
The rest run with no hardware and no camera.

## Rendering pitfalls

Every entry below produced the *same* visible symptom — an empty viewport — while
the backend, the payload and the camera were all correct. Diagnosing that by
guesswork cost several rounds, so each one is now guarded by a test.

### The canvas needs its size from CSS

The renderer is created with `renderer.setSize(width, height, false)`. That
third argument means *do not touch the element style*, so three.js only sets the
backing-store attributes (`canvas.width = width * devicePixelRatio`). With no
CSS size the element lays out at its backing-store size, which on a HiDPI screen
is twice the container. `overflow: hidden` then reveals only the top-left
quarter of the render — and the robot sits in the centre, just outside the
visible area.

```css
#viewport canvas { display: block; width: 100%; height: 100%; touch-action: none; }
```

`setSize(..., false)` and that CSS rule are one inseparable contract. Copying
only the call is what broke this viewer for several rounds.

### `[hidden]` loses to any author rule

The "waiting for the first sample" overlay is hidden with `notice.hidden = true`.
That is only a UA-stylesheet `display: none`, which any author rule beats, and
`.viewport-empty` sets `display: grid`. The overlay therefore stayed visible and
opaque, painting over a perfectly good canvas while the snapshot was complete.

```css
.viewport-empty[hidden] { display: none; }
```

### The world stays Z-up; the camera is what turns

The URDF is Z-up and `robot.json` says `up_axis: "Z"`. Rotating the model into a
Y-up world adds a transform that is easy to get wrong and hard to see. Instead
the world keeps the URDF frame and the camera declares its own up vector:

```js
camera.up.set(0, 0, 1);
grid.rotation.x = Math.PI / 2;   // the ground plane is XY in a Z-up world
```

### Body nodes are flat, because FK returns absolute poses

`forwardKinematics()` returns poses in the model's root frame. Parenting each
body node under its parent and then assigning that same absolute pose as the
child's *local* position applies every ancestor offset twice: the left ankle
landed at z = -2.42 m instead of -0.76 m and the body scattered into a 4.6 m
cloud of parts. Every body node must be a direct child of one group.

### Gzip meshes are parsed from bytes, not loaded by URL

`STLLoader.load()` delegates to `FileLoader` and cannot be told to decompress.
Relying on `Content-Encoding: gzip` makes the geometry path depend on proxy
behaviour that differs between hosts. Fetch the bytes, decompress explicitly when
the gzip magic is present, then parse:

```js
let data = await response.arrayBuffer();
const head = new Uint8Array(data, 0, Math.min(2, data.byteLength));
if (head[0] === 0x1f && head[1] === 0x8b) {           // gzip magic
  data = await new Response(new Blob([data]).stream()
    .pipeThrough(new DecompressionStream('gzip'))).arrayBuffer();
}
const geometry = new STLLoader().parse(data);
```

### An omitted `<mesh scale>` is 1, not 0

This was the bug that kept the robot invisible through several rounds of
diagnosis, and it is worth understanding because every signal looked healthy.

The URDF omits `<scale>` on almost every mesh, where the standard default is 1.
The generator parsed the attribute with a helper that returned zeros for a
missing value, so `robot.json` declared `"scale": [0, 0, 0]` for all 34 meshes.
The viewer then called `geometry.scale(0, 0, 0)`.

The result is deceptive:

| Signal | Value | Why it looks fine |
| --- | --- | --- |
| vertex count | 63648 | untouched by scaling |
| vertex coordinates | all `0.0000` | collapsed onto the origin |
| geometry bounding box | `0,0,0 .. 0,0,0` | correct for the collapsed data |
| node/mesh visibility | `true/true/true` | nothing is hidden |
| material | `MeshLambertMaterial`, opacity 1 | nothing is transparent |

Degenerate triangles at a single point draw no pixels, so the robot vanished
while the line helpers, the ground grid and the diagnostic box all still
rendered. The rule is that a default belongs to the attribute: an omitted origin
is `0,0,0`, but an omitted scale is `1,1,1`. The viewer additionally ignores any
non-positive scale, so a stale payload cannot erase the geometry again.

### Telling a blank viewport apart from a broken one

An empty canvas has several unrelated causes, so the page reports what it knows
instead of leaving the operator to guess:

| Signal | Meaning |
| --- | --- |
| `SYNTHETIC DEMO` / `live` badge | which data mode is being served |
| in-viewport notice | no body sample yet, and why |
| red banner | a failed asset, no mesh loaded, or WebGL unavailable |
| top-left `3D meshes=… size=… cam=…` | what actually loaded and where the camera sits |

The camera and the joint curves are plain DOM, so they keep working when WebGL
is unavailable; only the 3D view degrades.
