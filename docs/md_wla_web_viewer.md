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
  --permit-body-actuation --permit-hand-actuation --auto-hand-sequence \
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

## What the page shows

| Panel | Content | Source |
| --- | --- | --- |
| 3D body | measured 29 joint angles | `source.sensors.body[-1][1].body_q` |
| 3D hands | three overlaid poses per hand | see below |
| camera | newest `ego_view` frame | `last_camera_jpeg` on the observation layer |
| streams | body heartbeat, hand agent mode, packet counters | the sender's own status |
| token | frame index, L2 norm, first 8 of 64 values, age | the emitted plan row |
| inference | latency per plan, plan rate, publish rate | the pump's own worker timings |
| hand channels | measured / model / published per channel | the three hand sources |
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

## The hand overlay, and the one real limitation

Hands can be compared three ways because all three are six-channel vectors of the
same shape:

| Stream | Colour | Meaning |
| --- | --- | --- |
| measured | green | what the hand agent reports back |
| model target | blue | the plan row the model emitted |
| published | amber | what the sender last put on the wire |

The body **cannot** be compared the same way. The model emits a 64-dimensional
latent token, and the joint targets are produced by the decoder **on the robot**,
so Thor never sees them. The page therefore shows measured body angles plus token
telemetry, not a model-vs-measured body overlay. Adding that would need a new
robot-side channel publishing decoded targets, which means rebuilding the
accepted native binary — a separate decision, not part of this viewer.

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

`sync_deployment.py` transfers flat `.py` files only, so it delivers
`scripts/md_wla_viewer.py` but **not** `scripts/viewer_static/` or
`assets/viewer/`. Copy those two trees by hand:

```bash
rsync -av scripts/viewer_static/ <thor>:<tools>/viewer_static/
rsync -av assets/viewer/ <thor>:<repo>/assets/viewer/
```

Then start the sender with `--viewer` (add `--viewer-assets` if the payload is
not at `<repo>/assets/viewer`).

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
