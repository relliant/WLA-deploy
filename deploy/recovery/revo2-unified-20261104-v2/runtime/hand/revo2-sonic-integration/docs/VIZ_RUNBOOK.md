# Visualization Runbook

Exact commands to run **on the Orin physical screen** to see each glove visualization.

> Both tools are **READ-ONLY**: they only listen to the glove and draw it. They do **not**
> command the real Revo2 hand and will not move it.
>
> Only **one** process may hold the glove at a time. Close any other glove tool (viz,
> teleop, sniffer) before launching one of these, or the connect will fail.

## 1. Glove skeleton — both hands

```bash
systemctl --user reset-failed glovaviz.service 2>/dev/null || true
systemd-run --user --unit=glovaviz \
  --property=Restart=on-failure --property=RestartSec=2s \
  --setenv=DISPLAY=:1 --setenv=QT_QPA_PLATFORM=xcb \
  --working-directory=/home/nvidia/workspace/revo2 \
  /home/nvidia/workspace/revo2/.venv/bin/python examples/glove_viz.py
```

### Two tabs (keyboard `1` / `2` / `Tab` to switch)

The window now has **two tabs**, sharing one glove connection:
- **Tab 1 「手套 Glove」** — the glove point-line skeleton, described below.
- **Tab 2 「机械手 Revo2」** — the **real Revo2 URDF hand** (solid STL meshes), **both hands**, driven live by the glove → Revo2 mapping. It runs with fallback constants before calibration and applies C/V/B/G when available. See §2.

Switch with `1` (glove), `2` (robot hand), or `Tab` (cycle). Still **READ-ONLY** — neither tab commands the real hand.

### What you see

Tab 1 uses the glove's quaternion stream directly and does not need a Revo2
calibration. Tab 2 can render with global fallback constants immediately, but
the thumb-to-Revo2 mapping is expected to use the C/V/B/G per-user calibration
for a faithful mechanical-hand preview.

1. **Launch** the command above. The window opens on the Orin monitor. With your hand held
   flat and open you immediately see the glove skeleton; the Revo2 HUD shows
   which C/V/B/G anchors are still missing.
2. **Bend your fingers** and they articulate in place exactly as the real hand bends.
3. Move/rotate your whole arm: in the default 正视 (face-forward) mode the rendered hand
   stays anchored facing the camera (only finger curl shows); press `F` to follow the real
   live wrist heading instead.

### Why Tab 1 does not need calibration

The Tab 1 skeleton is laid out from the SDK quaternion stream through the
canonical glove landmark path. It keeps the Studio-style parent chain and
fingertip landmarks as human-hand geometry; it is intentionally separate from
the low-DoF Revo2 motor calibration.

The Revo2 tab is different: Revo2 only has six command channels
`[Thumb, ThumbAux, Index, Middle, Ring, Pinky]`, so C/V/B/G teach the mapping
how this user's hand span should fill the robot's motor travel.

### Keybindings (all in-GUI, keyboard only — never the terminal)

You wear the glove and watch the Orin screen, so every action is a keyboard key with an
always-on HUD legend (top of window) and a full `H` help overlay.

| Key | Action |
| --- | --- |
| `Arrow keys` / `W A S D` | orbit the camera (`Up/W`,`Down/S` = elevation; `Left/A`,`Right/D` = azimuth) |
| `+` / `-` (or `E` / `Q`) | zoom — `+`/`=`/`E` zoom in, `-`/`Q` zoom out |
| `R` | reset camera to the default view |
| `H` | toggle the help overlay listing all keys |
| `F` | (Tab 1) toggle **Studio 场景 (real orientation, default)** vs **摊平五指 (palm-flatten top-down)** |
| `J` | (Tab 1) cycle point-line source: auto canonical (default, SDK position first), SDK `position[20][3]`, quaternion FK, articulated quaternion FK |
| `K` | (Tab 2 / teleop preview) cycle Revo2 solve source: SDK position mapping (default) or quaternion mapping |
| `L` | switch the **current calibration side**; the Revo2 HUD must visibly change between `RIGHT(右手)` and `LEFT(左手)` |
| `C` | capture rest for the current calibration side only |
| `V` | capture the best recent thumb-opposition sweep for the current side only |
| `B` | capture the best recent thumb bend for the current side only |
| `G` | capture the four-long-finger fist for the current side only |
| `N` | optional pinch reference for the current side only; not part of the strict C/V/B/G gate |
| `Shift+R` | reset and delete the calibration file for the current side only |
| `T` | (Tab 1) flip hand facing (palm ↔ back of hand) |
| `[` / `]` | (Tab 1) decrease / increase the gap between the two hands |
| `1` / `2` / `Tab` | switch tab: `1` glove, `2` Revo2 robot hand, `Tab` cycle |

- **Studio 场景 (default):** the hand follows its **real orientation** in a front
  perspective camera over a grid floor. Press `T` if you want to flip palm/back
  facing.
- **Point-line source (`J`):** default is the auto canonical landmark path:
  valid SDK `position[20][3]` is used first, with quaternion FK as fallback.
  `J` can still force SDK position, quaternion FK, or articulated FK for live
  comparison.
- **摊平五指 (`F`):** re-frames each hand so the palm faces a fixed top-down camera and all five
  fingers fan out clearly regardless of wrist heading — a "read the fingers" check view.

Node spheres are colored by sensor_state (green = Well, yellow = BadMag, grey = other); the
two hands (cyan = right, orange = left) are pushed apart horizontally so they never overlap.
The 5 fingertip End points are drawn as smaller magenta spheres.

## 2. Glove → Revo2 robot hand (Tab 2 「机械手 Revo2」)

Press **`2`** in the same `glove_viz.py` window (no separate command). You see the **real
BrainCo Revo2 URDF hand rendered as solid STL meshes — BOTH hands** (right = steel blue,
left = tan), side by side over a grid floor, front view.

- Each side owns an independent `Revo2RetargetController`. Both ordinary Tab 2
  preview and teleop render the controller's exact six-channel
  `positions6_raw = [Thumb, ThumbAux, Index, Middle, Ring, Pinky]` through
  `update_from_positions`; there is no second preview-only solve.
- SDK position mapping is the default. `K` explicitly switches to quaternion
  mapping; an invalid SDK position frame stops that side's output and is never
  silently retried through the quaternion path.
- Saved per-side C/V/B/G calibration is loaded by default. For a symmetric
  no-calibration diagnostic, add `--ignore-revo2-calibration`; this creates
  fresh left/right mappings for that process, disables calibration keys, and
  does not modify or delete the saved files.
- The nearest-fingertip overlay is diagnostic-only and remains disabled until
  a gated dual-hand, four-finger capture supplies thresholds. The HUD may show
  normalized tip distances, but that does not mean contact correction is active.
- The calibrated thumb path stores C/V/B anchors and solves the live thumb as a
  mixture of the captured V/opposition and B/bend basis. This keeps a straight
  thumb sweep mostly on ThumbAux and a palm curl mostly on Thumb.
- HUD shows the actual six-channel command, normalized fingertip distances,
  selected source, overlay status, and calibration state.
- Move your **right** hand to drive the right robot hand, **left** hand for the left.
- Still **READ-ONLY** — the physical Revo2 hand is **not** actuated; this only renders the URDF.

### Formal two-hand C/V/B/G capture in a clean checkout

Do not use the legacy default `~/.config/revo2` paths for the formal Sonic run.
Use a fresh owner-only run directory so the existing right-hand file cannot be
overwritten, and inject the checksummed vendor SDK explicitly because a clean
Revo2 Git bundle does not contain that binary:

```bash
REVO2_CHECKOUT=/mnt/data/workspace/revo2-dual-calibration-side
REVO2_PYTHON=/mnt/data/venvs/revo2-calibration/bin/python
SDK_SO=/mnt/data/sonic-assets/virdyn-sdk-3c184483/libVDMocapSDK_mHandProArm64.so
CALIB_RUN=/mnt/data/calibration-runs/revo2-20260719-001

install -d -m 0700 "$CALIB_RUN"
cd "$REVO2_CHECKOUT"
DISPLAY=:1 QT_QPA_PLATFORM=xcb PYTHONPATH=src "$REVO2_PYTHON" \
  examples/glove_viz.py \
  --sdk-so "$SDK_SO" \
  --calibration-dir "$CALIB_RUN" \
  --calibration-side right \
  --teleop
```

This command is a mesh-command preview only. It reads both gloves and renders
both Revo2 hands, but it does not open either Revo2 RS485 device. Do not add
`--drive` during calibration. As an additional fail-closed guard, when a driver
object exists the GUI refuses C/V/B/G/N and Shift+R before changing either the
in-memory calibration or its file.

The exact in-window sequence is:

1. Confirm the HUD says `校准侧: RIGHT(右手)`.
2. On the right hand, press `C` at relaxed rest, sweep opposition and press
   `V`, bend the thumb into the palm and press `B`, then make the four-finger
   fist and press `G`.
3. Press `L`; confirm the HUD changes to `校准侧: LEFT(左手)`.
4. Repeat `C`, `V`, `B`, and `G` with the left hand.
5. Do not accept a result until the selected side's HUD shows
   `rest+full+bend+fist ✓`. Switch with `L` and verify that state on both sides.

The GUI keeps separate bounded sample deques for left and right; the 90-sample
capacity is only a memory cap, not a duration. At every V/B keypress it first
requires a current selected-side sample younger than 250 ms, then filters that
side's history by `recv_monotonic_ns` to the preceding 1.5 seconds. C/G/N use
the same current-sample gate directly. The boundary is strict: 249 ms is
accepted and 250 ms is stale. A disconnect therefore cannot reuse the last
held frame to mutate or save calibration.

`ReplayFrameSource` is the only explicit exception because recorded monotonic
timestamps belong to the machine that made the recording. Any other live
source without the matching `latest_fresh`/`latest_left_fresh` API is refused.
Every capture also checks that the selected calibration object, incoming frame,
accessor, and destination path have the same side. A missing or swapped side is
never mirrored. Each intermediate JSON is atomically replaced as mode `0600`
and must declare current `signal_version=9`.

The current calibration side remains visible on the Glove HUD and Revo2 HUD,
including no-frame/waiting states. If that label is not visible, do not press a
calibration key.

Expected outputs:

```text
$CALIB_RUN/calibration_left.json
$CALIB_RUN/calibration_right.json
```

Before handing these files to Sonic, run the same strict gate used by the real
glove source:

```bash
cd "$REVO2_CHECKOUT"
PYTHONPATH=src "$REVO2_PYTHON" - \
  "$CALIB_RUN/calibration_left.json" \
  "$CALIB_RUN/calibration_right.json" <<'PY'
import sys
from revo2_control.sonic_glove_source import load_dual_calibrations

info = load_dual_calibrations(sys.argv[1], sys.argv[2])
for side in ("left", "right"):
    value = info[side]
    print(side, "v{}".format(value.signal_version), value.sha256,
          "complete={}".format(value.complete))
PY
```

Both lines must report `v9` and `complete=True`. Preserve the printed SHA-256
values in the deployment log. `--ignore-revo2-calibration` is for symmetric
diagnosis only; it disables all calibration writes and must not be used for
formal capture.

An explicitly supplied output option is fail-closed. Empty/whitespace
`--calibration-dir`, empty/whitespace per-side paths, or supplying only one of
`--left-calibration`/`--right-calibration` returns status 2 before the Virdyn
SDK starts. Omitting all three options still selects the legacy default paths.

### Rebuild thumb V/B calibration from saved diagnostic clips

The reusable real-glove thumb diagnostic set lives at:

```bash
~/workspace/revo2/tests/data/thumb_diag_20260703/
```

It contains `rest.jsonl`, `straight_sweep.jsonl`, `bend_only.jsonl`, and
`natural_pinch.jsonl`. If a v5 calibration migrates to v6 with only C/G/N left
(`V=False`, `B=False`), rebuild the v6 thumb anchors from those clips while
preserving the current C/G/N:

```bash
cd ~/workspace/revo2
PYTHONPATH=src .venv/bin/python scripts/fit_thumb_diag_calibration.py \
  --diag-dir tests/data/thumb_diag_20260703 \
  --base ~/.config/revo2/calibration_right.json \
  --output /tmp/revo2_calibration_right_v6_thumbfit.json

cp ~/.config/revo2/calibration_right.json \
   ~/.config/revo2/calibration_right.json.bak-$(date +%Y%m%d_%H%M%S)
cp /tmp/revo2_calibration_right_v6_thumbfit.json \
   ~/.config/revo2/calibration_right.json
```

Expected summary after fitting should look like:

```text
flags: rest=True V=True B=True G=True N=True
straight_sweep: thumb_p95=0 ... opp_p95=~990
bend_only: thumb_p95=~500 ... opp_p95 stays far below straight_sweep
```

Restart `glove_viz.py --teleop` after replacing the calibration JSON so the GUI
reloads it. The HUD thumb line should show `flex_src=task-space`; `flex_src=fallback`
means V/B are still missing or invalid.

### Optional Revo2 touch/current/pressure observation

Tab 2 can also show real Revo2 motor current, touch-sensor, pressure, and ArrayPressure
telemetry directly on the 3D hand:

```bash
DISPLAY=:1 QT_QPA_PLATFORM=xcb ~/workspace/revo2/.venv/bin/python \
  ~/workspace/revo2/examples/glove_viz.py --observe-hand
```

You can also enable it from the Revo2 tab with **`触觉/力观测 (只读)`**. This opens the
Revo2 serial connection and reads whichever SDK telemetry the connected hardware exposes:
capacitive touch (`get_touch_sensor_status`), pressure touch (`get_modulus_touch_summary`
/ `get_modulus_touch_data`), ArrayPressure 3D force (`get_array_pressure_touch_data`),
and motor status (`get_motor_status().currents`). It does **not** send move commands.
The main feedback is visual, not numeric:

- Fingertips and palm show large heat dots. Blue = light contact, yellow = force,
  red = heavy pressure.
- The corresponding Revo2 finger mesh is tinted with the same heat color, so the
  loaded finger is visible even when the dot is partly hidden by the camera angle.
- ArrayPressure hardware also shows a 3D arrow at the finger tip; the arrow points
  in the measured force direction and grows with force magnitude.
- The HUD keeps only a short word-based status such as `无接触`, `轻触`, or `重压`.

If DRIVE mode is enabled, the same drive connection publishes this telemetry; the read-only
observer is disabled to avoid opening the serial port twice.

> The older standalone cartoon-schematic `examples/hand_linkage_viz.py` is superseded by this
> in-app Tab 2 (real URDF meshes). It still exists but is not the recommended view.

## Troubleshooting: the hand is frozen (fingers don't move)

If the window opens and the skeleton draws, but **bending your fingers does nothing**
(the pose is stuck), the Virdyn pose solver could not load its calibration files.

**Why:** the vendor `.so` (it embeds ncnn) reads a working directory
`CalibrationFiles/` holding `CQ_HR_0.xml` / `CQ_HL_0.xml`, located next to the **running
interpreter** — `dirname(realpath('/proc/self/exe'))/CalibrationFiles`. Under the venv
`/proc/self/exe` resolves to the real CPython `/usr/bin/python3.10`, so the SDK targets
`/usr/bin/CalibrationFiles`. When that dir is missing/unwritable the SDK can't open the
XMLs and the per-node **quaternions stay FROZEN** (the `frameIndex` still increments, so
it *looks* connected). On stderr you will see the SDK's own `Failed to create directory`.

**Auto-fix (already wired in):** `GloveStreamReader.start()` calls
`revo2_control.sdk_workdir.ensure_calibration_dir()` before any SDK call. When the target
dir is writable it **auto-creates it and copies the two XMLs from `docs/virdyn_reference/`**
— nothing to do. When the target is `/usr/bin` (not writable by your user) it does **not**
silently swallow the error: it prints the exact `sudo` command to run.

**Manual fallback (one-time, idempotent, for the `/usr/bin` case):**

```bash
sudo bash ~/workspace/revo2/scripts/install_glove_calibfiles.sh
```

This creates `/usr/bin/CalibrationFiles`, copies `CQ_HR_0.xml`/`CQ_HL_0.xml` in, and
`chmod 0777`s it. It survives reboots, so you only do it once per machine. To verify the
SDK actually opens them (no need to move your hand), strace the connect and look for the
XMLs opening with `fd >= 0` and **no `EACCES`/`ENOENT`**:

```bash
ls -l /usr/bin/CalibrationFiles/   # both CQ_H?_0.xml present
# (live check) strace -f -e openat <python> <connect script> 2>&1 | grep CalibrationFiles
```

Never `grep`/suppress the SDK's `Failed to create directory` line — that diagnostic is the
fastest signal that this dir is the problem.

## How to stop

- Close the window (window-manager close button), **or**
- From any shell on the Orin:

  ```bash
  systemctl --user stop glovaviz.service
  ```

Stopping through systemd sends SIGTERM, which `glove_viz.py` handles by asking
Qt to quit so the SDK `DisConnect()` cleanup runs before the process exits.
