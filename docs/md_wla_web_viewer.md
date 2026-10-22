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
| hand channels | measured / model / published per channel | the three hand sources |
| joint curves | 10/30/60 s per-joint history, click a joint to add | `/api/history` |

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
