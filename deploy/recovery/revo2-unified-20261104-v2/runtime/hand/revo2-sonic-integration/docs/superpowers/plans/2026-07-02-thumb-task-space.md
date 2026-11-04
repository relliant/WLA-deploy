# Hybrid Task-Space Thumb Solve Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Fix the thumb (opposition AND flexion both wrong on the real glove) by driving opposition from a task-space tip azimuth while keeping flexion on the existing high-SNR bone-relative-angle, and deleting the swing-twist decomposition that polluted both.

**Architecture:** New pure-geometry helper `thumb_opposition_azimuth` projects the wrist→thumb-tip vector onto the palm basis to get a clean, monotonic, heading-invariant opposition signal (the DOF the user reports broken). Flexion stays on `revo2_urdf._rel_bone_angle` + the existing `apply_finger_curl` per-joint calibration (empirically ~1:1, high-SNR). The `revo2_joint_angles_from_glove` thumb section swaps its opposition source and drops the swing-twist branches; `thumb_swing_twist.py` and `virdyn._thumb_opposition` are removed. Opposition calibration reuses the existing `rest_az_rad`/`gain` fields (they now hold the task-space azimuth); flexion calibration reuses `finger_zero_rad`/`finger_full_rad`.

**Tech Stack:** Python 3, pytest. No new third-party dependencies (explicitly NOT `dex_retargeting`). Reuses `glove_fk`, `quat`, `hand_calibration`.

## Global Constraints

- Branch: `feature/glove-viz` (all thumb code lives here; work and commit here).
- No new third-party dependencies. Pure-Python geometry only.
- Robot thumb DOF & URDF limits (verbatim, right hand; left mirrors names): `thumb_metacarpal_joint` (opposition, axis Z) upper `1.5184` rad; `thumb_proximal_joint` (flexion, axis X) upper `1.0472` rad; `thumb_distal_joint` = URDF `mimic thumb_proximal_joint ×1` (write `distal = proximal` into the angle dict). Always resolve limits through the existing `limit(joint_name)` helper (uses `tree` when present, else `_default_limits`); never hardcode.
- Channel order is `[Thumb, ThumbAux, Index, Middle, Ring, Pinky]`. Do NOT touch the four long fingers or the real-hand `revo2_joint_angles_from_positions` path.
- Pure solve functions MUST stay stateless and SDK/serial-free (offline-unit-testable). Smoothing is a separate stateful class the caller opts into.
- `hand_calibration.CURRENT_SIGNAL_VERSION` bumps to `4`; the existing loader auto-invalidates older per-signal captures.
- **Empirical constants (verified on real `studio_bone_fk` geometry, 2026-07-02 — see spec §2.0). Opposition fallback is per-side and geometry-derived; DO NOT use 0:**
  - right: `_TS_OPP_REST = -0.910`, `_TS_OPP_GAIN = +4.23`
  - left:  `_TS_OPP_REST = -0.910`, `_TS_OPP_GAIN = -4.47`
  - Flexion fallback reuses existing `_CURL_DEADZONE = 0.15`, `_CURL_GAIN_PROXIMAL = 2.00`, `_CURL_GAIN_DISTAL = 2.30`.
- Test thresholds must match measured magnitudes (spec §2.0): pure-opposition tip azimuth moves `> 0.25 rad` at 1.2 rad input (measured 0.30); bone-angle flexion tracks ~1:1; yaw-invariance is exact (`== 0.0` to 1e-6). Never loosen a threshold to force green.
- Testing rule [[no-terminal-testing]]: real-glove confirmation happens in the GUI with the glove on, NOT by shouting motions at a terminal. Offline unit tests may run in the terminal.
- Frame duck-typing: helpers accept BOTH a raw ctypes `GloveMocapData` (`.quaternion[i][j]`) and a `GloveFrame`/snapshot (`.quaternions[i]`), via `virdyn._all_node_quats`.
- Run tests from repo root: `cd /home/allen_he/workspace/revo2 && python -m pytest ...` (the repo is importable via `src/`; `python` is the conda base env).

---

### Task 1: Pure opposition-azimuth helper (`thumb_opposition_azimuth`)

**Files:**
- Create: `src/revo2_control/thumb_task_space.py`
- Test: `tests/test_thumb_task_space.py`

**Interfaces:**
- Consumes (existing, verified signatures):
  - `glove_fk.studio_bone_fk(quats_wxyz, hand="right") -> (positions, world_rots)` — `positions[0]` is the wrist root; `world_rots[0]` is the wrist world rotation (wxyz).
  - `glove_fk.studio_bone_fk_tips(quats_wxyz, hand="right") -> List[Vec3]` — 5 tips ordered `(Thumb, Index, Middle, Ring, Pinky)`; thumb tip is index `0`.
  - `quat.normalize(q)`, `quat.rotate_vector(q, v) -> Vec3`.
  - `virdyn._all_node_quats(frame) -> List[Quat]`; `virdyn.HN` (node-name→index; `HN["Hand"]==0`, `HN["IndexFinger"]/"MiddleFinger"/"RingFinger"/"PinkyFinger"`).
- Produces (later tasks rely on these EXACT names/types):
  - `thumb_opposition_azimuth(frame, side="right", palm_basis=None) -> float` (radians).
  - `_palm_axes_world(pos, side) -> Tuple[Vec3, Vec3, Vec3]` returning `(up, lateral, normal)` unit axes in studio world frame.

**Design notes:**
- Work entirely in the studio WORLD frame. When `palm_basis is None`, derive `(up, lateral, normal)` from positions via `_palm_axes_world` (Gram-Schmidt lateral, `normal = up × lateral`, left-hand normal flipped — identical convention to `palm_basis.palm_basis_from_frame`). When a `palm_basis` dict is passed (its axes are WRIST-LOCAL), rotate each axis to world with `rotate_vector(normalize(world_rot[0]), axis)`.
- `v = thumb_tip - wrist_pos`. `opp = atan2(v·lateral, v·up)`.
- NaN-safe: if `|v| < 1e-9`, return `0.0`.
- Verified behavior (spec §2.0): identity baseline ≈ `-0.910`; rotating the thumb about the palm normal moves this monotonically toward 0/positive; a global wrist yaw leaves the `palm_basis=None` result unchanged to 1e-6.

- [ ] **Step 1: Write the failing test**

```python
# tests/test_thumb_task_space.py
"""Property tests for the task-space thumb OPPOSITION signal.

thumb_opposition_azimuth projects wrist->thumb-tip onto the palm basis:
  opp = atan2(v . lateral, v . up)   (in-plane azimuth = opposition)

Opposition is the DOF the real-glove test found broken; flexion stays on the
bone-relative-angle (tested elsewhere). All poses are synthetic identity-rig
quats with a single thumb rotation injected -- no glove. Magnitudes match the
prototype measurement in the design spec (opp azimuth ~0.30 rad at 1.2 rad
input; yaw-invariant to 1e-6).
"""
import math
import pytest

from revo2_control.glove_fk import studio_bone_fk, studio_bone_fk_tips, studio_remap_quat
from revo2_control.quat import multiply
from revo2_control.thumb_task_space import thumb_opposition_azimuth, _palm_axes_world
from revo2_control.virdyn import HN


IDENT = (1.0, 0.0, 0.0, 0.0)


def _ident_quats():
    return [IDENT] * 20


def _rot(axis, angle):
    h = angle / 2.0
    s = math.sin(h)
    return (math.cos(h), axis[0] * s, axis[1] * s, axis[2] * s)


def _pre_remap(q):
    # studio_bone_fk remaps every input quat; studio_remap_quat is an
    # involution, so feed the remap of the world rotation we want.
    return studio_remap_quat(q)


class _Frame:
    def __init__(self, quats):
        self.quaternions = list(quats)
        self.sensor_states = [1] * 20
        self.frame_index = 0


def _world_axes(side="right"):
    pos, _ = studio_bone_fk(_ident_quats(), side)
    return _palm_axes_world(pos, side)  # (up, lateral, normal)


def test_identity_baseline_is_finite_and_negative():
    az = thumb_opposition_azimuth(_Frame(_ident_quats()), side="right")
    assert math.isfinite(az)
    assert az == pytest.approx(-0.910, abs=0.05)


def test_degenerate_zero_vector_is_safe(monkeypatch):
    import revo2_control.thumb_task_space as tts

    def _tips_on_wrist(quats, hand="right"):
        pos, _ = studio_bone_fk(quats, hand)
        return [pos[HN["Hand"]]] * 5
    monkeypatch.setattr(tts, "studio_bone_fk_tips", _tips_on_wrist)
    assert thumb_opposition_azimuth(_Frame(_ident_quats()), side="right") == 0.0


def test_opposition_moves_with_in_plane_swing():
    up, lateral, normal = _world_axes("right")
    az0 = thumb_opposition_azimuth(_Frame(_ident_quats()), "right")
    q = _ident_quats()
    q[HN["ThumbFinger"]] = _pre_remap(_rot(normal, 1.2))  # sweep across palm
    az = thumb_opposition_azimuth(_Frame(q), "right")
    assert abs(az - az0) > 0.25   # measured ~0.30


@pytest.mark.parametrize("theta", [0.3, 0.6, 0.9, 1.2])
def test_opposition_monotonic_in_swing(theta):
    up, lateral, normal = _world_axes("right")
    az0 = thumb_opposition_azimuth(_Frame(_ident_quats()), "right")
    q = _ident_quats()
    q[HN["ThumbFinger"]] = _pre_remap(_rot(normal, theta))
    az = thumb_opposition_azimuth(_Frame(q), "right")
    assert (az - az0) * theta > 0.0   # same sign, grows with theta


def test_heading_invariance_under_wrist_yaw():
    up, lateral, normal = _world_axes("right")
    base = _ident_quats()
    base[HN["ThumbFinger"]] = _pre_remap(_rot(normal, 0.6))
    yaw = _rot((0.0, 0.0, 1.0), 0.7)
    rotated = [multiply(yaw, q) for q in base]
    a0 = thumb_opposition_azimuth(_Frame(base), "right")
    a1 = thumb_opposition_azimuth(_Frame(rotated), "right")
    assert a1 == pytest.approx(a0, abs=1e-6)
```

- [ ] **Step 2: Run test to verify it fails**

Run: `cd /home/allen_he/workspace/revo2 && python -m pytest tests/test_thumb_task_space.py -x -q`
Expected: FAIL — `ModuleNotFoundError: No module named 'revo2_control.thumb_task_space'`.

- [ ] **Step 3: Create the module**

```python
# src/revo2_control/thumb_task_space.py
"""Task-space thumb OPPOSITION: the palm-frame azimuth of the wrist->thumb-tip
vector.

WHY (see docs/superpowers/specs/2026-07-02-thumb-task-space-design.md):
the joint-space swing-twist decomposition needed a correct CMC split, a
correct palm-normal axis, and two hand-tuned constants -- any one wrong
corrupted BOTH opposition and flexion (the field-observed "thumb both wrong"
bug). Prototype measurement on real studio_bone_fk geometry showed:
  * opposition as a tip azimuth is clean, monotonic, wide, heading-invariant;
  * flexion as a tip ELEVATION is low-SNR (full curl -> only ~0.25 rad),
    so flexion stays on the existing bone-relative-angle (~1:1) in revo2_urdf.
Hence this module owns ONLY the opposition signal (+ an optional smoother).

    v   = thumb_tip - wrist           (studio world frame)
    opp = atan2(v . lateral, v . up)  in-plane azimuth -> metacarpal joint

Pure geometry, no SDK/serial; accepts either frame type via
virdyn._all_node_quats.
"""
from __future__ import annotations

import math
from typing import Optional, Tuple

from .glove_fk import studio_bone_fk, studio_bone_fk_tips
from .quat import normalize, rotate_vector
from .virdyn import HN, _all_node_quats

Vec3 = Tuple[float, float, float]


def _norm(v: Vec3) -> Vec3:
    m = math.sqrt(v[0] * v[0] + v[1] * v[1] + v[2] * v[2])
    if m < 1e-12:
        return (0.0, 0.0, 1.0)
    return (v[0] / m, v[1] / m, v[2] / m)


def _cross(a: Vec3, b: Vec3) -> Vec3:
    return (a[1] * b[2] - a[2] * b[1],
            a[2] * b[0] - a[0] * b[2],
            a[0] * b[1] - a[1] * b[0])


def _palm_axes_world(pos, side: str) -> Tuple[Vec3, Vec3, Vec3]:
    """(up, lateral, normal) unit axes in the studio WORLD frame, derived from
    node positions exactly as palm_basis does (Gram-Schmidt lateral, normal =
    up x lateral, left-hand normal flipped)."""
    wx, wy, wz = pos[HN["Hand"]]
    kn = (HN["IndexFinger"], HN["MiddleFinger"], HN["RingFinger"], HN["PinkyFinger"])
    kx = sum(pos[i][0] for i in kn) / 4.0
    ky = sum(pos[i][1] for i in kn) / 4.0
    kz = sum(pos[i][2] for i in kn) / 4.0
    up = _norm((kx - wx, ky - wy, kz - wz))
    ix, iy, iz = pos[HN["IndexFinger"]]
    px, py, pz = pos[HN["PinkyFinger"]]
    lat_raw = (px - ix, py - iy, pz - iz)
    d = lat_raw[0] * up[0] + lat_raw[1] * up[1] + lat_raw[2] * up[2]
    lateral = _norm((lat_raw[0] - d * up[0], lat_raw[1] - d * up[1], lat_raw[2] - d * up[2]))
    normal = _norm(_cross(up, lateral))
    if side == "left":
        normal = (-normal[0], -normal[1], -normal[2])
    return up, lateral, normal


def thumb_opposition_azimuth(frame, side: str = "right",
                             palm_basis: Optional[dict] = None) -> float:
    """Signed opposition azimuth (rad) of the wrist->thumb-tip vector in the
    palm plane. Identity rest ~ -0.910; increases as the thumb sweeps across
    the palm. Heading-invariant with palm_basis=None (verified).

    palm_basis: if provided (user's captured basis, axes WRIST-LOCAL), those
        axes are rotated to world by world_rot[0] and used -- so capture and
        live solve share one axis set even under wrist roll. If None, axes are
        derived live from this frame's geometry.
    """
    quats = _all_node_quats(frame)
    pos, world_rot = studio_bone_fk(quats, side)
    tips = studio_bone_fk_tips(quats, side)
    wx, wy, wz = pos[HN["Hand"]]
    tx, ty, tz = tips[0]  # thumb tip
    v = (tx - wx, ty - wy, tz - wz)
    if math.sqrt(v[0] * v[0] + v[1] * v[1] + v[2] * v[2]) < 1e-9:
        return 0.0
    if palm_basis is not None:
        qw = normalize(world_rot[0])
        up = rotate_vector(qw, tuple(palm_basis["up"]))
        lateral = rotate_vector(qw, tuple(palm_basis["lateral"]))
    else:
        up, lateral, _normal = _palm_axes_world(pos, side)
    d_up = v[0] * up[0] + v[1] * up[1] + v[2] * up[2]
    d_lat = v[0] * lateral[0] + v[1] * lateral[1] + v[2] * lateral[2]
    return math.atan2(d_lat, d_up)
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `cd /home/allen_he/workspace/revo2 && python -m pytest tests/test_thumb_task_space.py -q`
Expected: PASS (6 passed).

- [ ] **Step 5: Commit**

```bash
cd /home/allen_he/workspace/revo2
git add src/revo2_control/thumb_task_space.py tests/test_thumb_task_space.py
git commit -m "feat(thumb): task-space opposition azimuth (clean, monotonic, heading-invariant)

Co-Authored-By: Claude Opus 4.8 (1M context) <noreply@anthropic.com>"
```

---

### Task 2: EMA smoother (`ThumbSmoother`)

**Files:**
- Modify: `src/revo2_control/thumb_task_space.py` (append class)
- Test: `tests/test_thumb_task_space.py` (append)

**Interfaces:**
- Produces: `class ThumbSmoother` with `__init__(self, alpha: float = 0.5)`, method `update(self, value: float) -> float`, mutable attribute `alpha`, method `reset(self) -> None`.
- Semantics: first `update` seeds state (returns input unchanged); later updates return `alpha*new + (1-alpha)*prev`. `alpha` clamped to `[0,1]` on use. Single-scalar (opposition only — flexion uses the existing curl path).

- [ ] **Step 1: Write the failing test (append)**

```python
def test_smoother_first_update_passes_through():
    from revo2_control.thumb_task_space import ThumbSmoother
    s = ThumbSmoother(alpha=0.5)
    assert s.update(1.0) == 1.0


def test_smoother_ema_blends():
    from revo2_control.thumb_task_space import ThumbSmoother
    s = ThumbSmoother(alpha=0.5)
    s.update(0.0)
    assert s.update(1.0) == pytest.approx(0.5)
    assert s.update(1.0) == pytest.approx(0.75)


def test_smoother_alpha_one_is_no_filter():
    from revo2_control.thumb_task_space import ThumbSmoother
    s = ThumbSmoother(alpha=1.0)
    s.update(9.0)
    assert s.update(1.0) == pytest.approx(1.0)


def test_smoother_reset_reseeds():
    from revo2_control.thumb_task_space import ThumbSmoother
    s = ThumbSmoother(alpha=0.5)
    s.update(0.0)
    s.reset()
    assert s.update(3.0) == 3.0
```

- [ ] **Step 2: Run to verify fail**

Run: `cd /home/allen_he/workspace/revo2 && python -m pytest tests/test_thumb_task_space.py -k smoother -q`
Expected: FAIL — `ImportError: cannot import name 'ThumbSmoother'`.

- [ ] **Step 3: Append the class**

```python
class ThumbSmoother:
    """First-order EMA over one scalar (the opposition azimuth), like Manus's
    low_pass_alpha=0.5. STATEFUL -- the GUI/teleop loop holds one instance;
    thumb_opposition_azimuth stays stateless. alpha in [0,1]: 1.0 = no
    filtering, smaller = smoother + more latency."""

    def __init__(self, alpha: float = 0.5):
        self.alpha = alpha
        self._v = None

    def reset(self) -> None:
        self._v = None

    def update(self, value: float) -> float:
        a = self.alpha
        if a < 0.0:
            a = 0.0
        elif a > 1.0:
            a = 1.0
        if self._v is None:
            self._v = value
        else:
            self._v = a * value + (1.0 - a) * self._v
        return self._v
```

- [ ] **Step 4: Run to verify pass**

Run: `cd /home/allen_he/workspace/revo2 && python -m pytest tests/test_thumb_task_space.py -q`
Expected: PASS (all Task 1–2 tests).

- [ ] **Step 5: Commit**

```bash
cd /home/allen_he/workspace/revo2
git add src/revo2_control/thumb_task_space.py tests/test_thumb_task_space.py
git commit -m "feat(thumb): ThumbSmoother EMA for the opposition scalar

Co-Authored-By: Claude Opus 4.8 (1M context) <noreply@anthropic.com>"
```

---

### Task 3: Calibration — opposition reads task-space azimuth; flexion reads bone angle; version → 4

**Files:**
- Modify: `src/revo2_control/hand_calibration.py`
- Test: `tests/test_hand_calibration.py` (append; fix stale thumb assertions)

**Interfaces:**
- Consumes: `thumb_task_space.thumb_opposition_azimuth` (Task 1); existing `_read_rel_bone_angle`, `apply_finger_curl`, `apply_thumb_opposition`, `palm_basis_from_frame`.
- Produces (later tasks rely on these):
  - `CURRENT_SIGNAL_VERSION = 4`.
  - `apply_thumb_opposition(self, raw_az_rad)` unchanged in signature/behavior EXCEPT its uncalibrated fallback now uses new per-side module constants `_TS_OPP_REST(side)` / `_TS_OPP_GAIN(side)` instead of `virdyn._OPP_REST_AZ/_OPP_GAIN`.
  - `capture_rest` records `rest_az_rad = thumb_opposition_azimuth(frame, side, palm_basis)` and the thumb `finger_zero_rad` entries as PURE bone angles (`_read_rel_bone_angle(frame, 1, 2)` for proximal, `(frame, 2, 3)` for distal) — no CMC-swing term.
  - `capture_full_opposition` records `full_opp_az_rad = thumb_opposition_azimuth(...)` and fits `gain`.
  - `capture_thumb_bend` records thumb `finger_full_rad` entries as PURE bone angles.

**Design notes:**
- The hybrid maps onto EXISTING machinery: opposition keeps using `rest_az_rad`/`full_opp_az_rad`/`gain` + `apply_thumb_opposition`; flexion keeps using `finger_zero_rad`/`finger_full_rad` + `apply_finger_curl`. We only change (a) what feeds the opposition azimuth (task-space, not swing-twist), (b) the thumb bone-angle capture drops the CMC-swing term, (c) the per-side fallback constants.
- Delete/replace the swing-twist readers `_read_thumb_opp_azimuth` and `_read_thumb_cmc_flex`. Add a per-side fallback helper.
- Version bump to 4: the existing `if loaded_version < CURRENT_SIGNAL_VERSION:` block already resets `_has_full_opposition`, `gain`, `_has_thumb_bend`, and pops the thumb `finger_full_rad` entries. Add popping the thumb `finger_zero_rad` entries too (old zero = cmc_flex+bone, new = pure bone), so a stale rest can't leak.

- [ ] **Step 1: Write the failing tests (append to tests/test_hand_calibration.py)**

```python
def test_signal_version_is_4():
    from revo2_control.hand_calibration import CURRENT_SIGNAL_VERSION
    assert CURRENT_SIGNAL_VERSION == 4


def test_capture_rest_thumb_zero_is_pure_bone_angle():
    import math
    from revo2_control.hand_calibration import HandCalibration, capture_rest, _read_rel_bone_angle
    from revo2_control.thumb_task_space import thumb_opposition_azimuth

    cal = HandCalibration(side="right")
    fr = _Frame(_ident_quats())
    capture_rest(cal, fr)
    # opposition zero = task-space azimuth at rest
    assert cal.rest_az_rad == pytest.approx(
        thumb_opposition_azimuth(fr, "right", cal.palm_basis), abs=1e-6)
    # thumb proximal zero = PURE bone angle (nodes 1->2), no swing term
    assert cal.finger_zero_rad["right_thumb_proximal_joint"] == pytest.approx(
        _read_rel_bone_angle(fr, 1, 2), abs=1e-9)
    assert cal.finger_zero_rad["right_thumb_distal_joint"] == pytest.approx(
        _read_rel_bone_angle(fr, 2, 3), abs=1e-9)


def test_capture_full_opposition_fits_gain_from_task_space():
    import math
    from revo2_control.hand_calibration import (
        HandCalibration, capture_rest, capture_full_opposition)
    from revo2_control.glove_fk import studio_bone_fk, studio_remap_quat
    from revo2_control.thumb_task_space import _palm_axes_world
    from revo2_control.virdyn import HN

    def _rotf(ax, a):
        h = a / 2.0
        s = math.sin(h)
        return (math.cos(h), ax[0]*s, ax[1]*s, ax[2]*s)

    pos, _ = studio_bone_fk(_ident_quats(), "right")
    _up, _lat, normal = _palm_axes_world(pos, "right")

    cal = HandCalibration(side="right")
    capture_rest(cal, _Frame(_ident_quats()))
    q = _ident_quats()
    q[HN["ThumbFinger"]] = studio_remap_quat(_rotf(normal, 1.2))
    capture_full_opposition(cal, _Frame(q))
    assert cal.has_full_opposition
    assert cal.gain != 0.0
    # calibrated opposition saturates at full pose
    from revo2_control.hand_calibration import _URDF_METACARPAL_UPPER
    from revo2_control.thumb_task_space import thumb_opposition_azimuth
    full_az = thumb_opposition_azimuth(_Frame(q), "right", cal.palm_basis)
    assert cal.apply_thumb_opposition(full_az) == pytest.approx(
        _URDF_METACARPAL_UPPER, abs=1e-3)


def test_uncalibrated_opposition_fallback_is_per_side_and_nonzero():
    import math
    from revo2_control.hand_calibration import HandCalibration
    from revo2_control.glove_fk import studio_bone_fk, studio_remap_quat
    from revo2_control.thumb_task_space import _palm_axes_world, thumb_opposition_azimuth
    from revo2_control.virdyn import HN

    def _rotf(ax, a):
        h = a / 2.0
        s = math.sin(h)
        return (math.cos(h), ax[0]*s, ax[1]*s, ax[2]*s)

    pos, _ = studio_bone_fk(_ident_quats(), "right")
    _up, _lat, normal = _palm_axes_world(pos, "right")
    q = _ident_quats()
    q[HN["ThumbFinger"]] = studio_remap_quat(_rotf(normal, 1.5))
    az = thumb_opposition_azimuth(_Frame(q), "right")
    cal = HandCalibration(side="right")  # uncalibrated
    # with rest -0.910 / gain +4.23, a big opposition must command > 0
    assert cal.apply_thumb_opposition(az) > 0.3
```

- [ ] **Step 2: Run to verify fail**

Run: `cd /home/allen_he/workspace/revo2 && python -m pytest tests/test_hand_calibration.py -k "version_is_4 or task_space or per_side or pure_bone" -q`
Expected: FAIL — `CURRENT_SIGNAL_VERSION` still 3, thumb zero still has the swing term, fallback still uses the old globals.

- [ ] **Step 3: Implement the changes**

3a. Bump the version:

```python
CURRENT_SIGNAL_VERSION = 4
```

3b. Add per-side fallback constants near `_URDF_METACARPAL_UPPER` (values verified in spec §2.0):

```python
# Uncalibrated task-space opposition fallback (geometry-derived, PER-SIDE;
# see spec 2026-07-02 §2.0). rest_az is the identity-rig azimuth (~-0.910);
# gain = URDF_upper / swing, sign differs by hand. NOT 0 -- 0 froze opp.
_TS_OPP_REST_BY_SIDE = {"right": -0.910, "left": -0.910}
_TS_OPP_GAIN_BY_SIDE = {"right": 4.23, "left": -4.47}
```

3c. In `apply_thumb_opposition`, replace the uncalibrated branch's globals:

```python
        if self._has_rest and self._has_full_opposition and self.gain != 0.0:
            cmd = (raw_az_rad - self.rest_az_rad) * self.gain
        else:
            rest = _TS_OPP_REST_BY_SIDE.get(self.side, -0.910)
            gain = _TS_OPP_GAIN_BY_SIDE.get(self.side, 4.23)
            cmd = (raw_az_rad - rest) * gain
```

(Remove the now-unused `from .virdyn import _OPP_REST_AZ, _OPP_GAIN` line in that branch.)

3d. Delete the swing-twist readers `_read_thumb_opp_azimuth` and `_read_thumb_cmc_flex` (both call `thumb_cmc_swing_twist`). Replace their uses:

In `capture_rest`, the palm_basis capture stays; change the opposition zero and thumb bone zeros:

```python
    from .thumb_task_space import thumb_opposition_azimuth
    cal.rest_az_rad = thumb_opposition_azimuth(frame, cal.side, cal.palm_basis)
    # ... existing 4-finger finger_zero_rad loop unchanged ...
    tb = _THUMB_NODE_BASE
    cal.finger_zero_rad[f"{cal.side}_thumb_proximal_joint"] = \
        _read_rel_bone_angle(frame, tb, tb + 1)          # PURE bone angle
    cal.finger_zero_rad[f"{cal.side}_thumb_distal_joint"] = \
        _read_rel_bone_angle(frame, tb + 1, tb + 2)
```

In `capture_full_opposition`:

```python
    from .thumb_task_space import thumb_opposition_azimuth
    cal.full_opp_az_rad = thumb_opposition_azimuth(frame, cal.side, cal.palm_basis)
    swing = cal.full_opp_az_rad - cal.rest_az_rad
    if abs(swing) < 1e-6:
        raise ValueError("full opposition azimuth too close to rest: same pose?")
    cal.gain = _URDF_METACARPAL_UPPER / swing
    cal._has_full_opposition = True
```

In `capture_thumb_bend` (thumb flexion full = PURE bone angles, no CMC-swing):

```python
    tb = _THUMB_NODE_BASE
    cal.finger_full_rad[f"{cal.side}_thumb_proximal_joint"] = \
        _read_rel_bone_angle(frame, tb, tb + 1)
    cal.finger_full_rad[f"{cal.side}_thumb_distal_joint"] = \
        _read_rel_bone_angle(frame, tb + 1, tb + 2)
    cal._has_thumb_bend = True
```

3e. In `_dict_to_calibration`, inside the `if loaded_version < CURRENT_SIGNAL_VERSION:` block, also drop the stale thumb ZERO entries (add next to the existing `finger_full_rad.pop`):

```python
        for jn in (f"{c.side}_thumb_proximal_joint",
                   f"{c.side}_thumb_distal_joint"):
            c.finger_full_rad.pop(jn, None)
            c.finger_zero_rad.pop(jn, None)   # old zero had a CMC-swing term
```

- [ ] **Step 4: Run to verify pass + fix stale thumb tests**

Run: `cd /home/allen_he/workspace/revo2 && python -m pytest tests/test_hand_calibration.py -q`
Expected: New tests PASS. PRE-EXISTING tests that asserted the OLD swing-twist thumb capture (e.g. that `finger_zero_rad[thumb_proximal]` equals `cmc_flex + bone`, or that `capture_full_opposition` read a swing-twist azimuth) will FAIL — that is correct. Re-point each stale assertion to the new pure-bone / task-space expectation. Do NOT revert the new behavior. Also delete any test that imports `_read_thumb_opp_azimuth`/`_read_thumb_cmc_flex` (removed).

- [ ] **Step 5: Commit**

```bash
cd /home/allen_he/workspace/revo2
git add src/revo2_control/hand_calibration.py tests/test_hand_calibration.py
git commit -m "feat(thumb): calibration reads task-space opp + pure bone flex, signal v4

Co-Authored-By: Claude Opus 4.8 (1M context) <noreply@anthropic.com>"
```

---

### Task 4: Route the glove→angles thumb path (opp task-space, flex bone-angle, drop swing-twist)

**Files:**
- Modify: `src/revo2_control/revo2_urdf.py` (thumb section of `revo2_joint_angles_from_glove`, ~lines 736–782)
- Test: `tests/test_revo2_urdf.py` (append)

**Interfaces:**
- Consumes: `thumb_task_space.thumb_opposition_azimuth` (Task 1); `HandCalibration.apply_thumb_opposition` + `apply_finger_curl` (Task 3); existing `_side_thumb_flex_joints(side) -> (prox, dist)`, `_side_thumb_opp_joint(side) -> metacarpal`, `_rel_bone_angle(quats, p, c)`, `_GLOVE_THUMB_BASE`, `limit(joint_name)`, `clamp`, `_CURL_DEADZONE`, `_CURL_GAIN_PROXIMAL`, `_CURL_GAIN_DISTAL`.
- Produces: `revo2_joint_angles_from_glove(frame, tree=None, side="right", calibration=None) -> Dict[str,float]` — SAME signature; only the three thumb joints change source.

**Design notes:**
- REPLACE both thumb blocks (the swing-twist flexion block AND the swing-twist opposition block) with: opposition via `thumb_opposition_azimuth` → `apply_thumb_opposition` (or the uncalibrated `HandCalibration(side).apply_thumb_opposition`); flexion via `_rel_bone_angle` → `apply_finger_curl` (calibrated) or `max(0, raw-_CURL_DEADZONE)*gain` (uncalibrated), exactly like the four long fingers.
- `distal = proximal` (URDF mimic ×1). Write all three joint names.
- Pass the user's `palm_basis` to `thumb_opposition_azimuth` when calibrated; `None` otherwise.
- Remove the now-unused `from .virdyn import _thumb_opposition` and any `thumb_cmc_swing_twist` imports in this function.

- [ ] **Step 1: Write the failing test (append to tests/test_revo2_urdf.py)**

```python
def test_glove_thumb_hybrid_opp_and_coupled_distal():
    import math
    from revo2_control.revo2_urdf import revo2_joint_angles_from_glove
    from revo2_control.glove_fk import studio_bone_fk, studio_remap_quat
    from revo2_control.thumb_task_space import _palm_axes_world
    from revo2_control.virdyn import HN

    IDENT = (1.0, 0.0, 0.0, 0.0)

    class _Frame:
        def __init__(self, quats):
            self.quaternions = list(quats)
            self.sensor_states = [1] * 20
            self.frame_index = 0

    def _rot(ax, a):
        h = a / 2.0
        s = math.sin(h)
        return (math.cos(h), ax[0]*s, ax[1]*s, ax[2]*s)

    pos, _ = studio_bone_fk([IDENT]*20, "right")
    _up, _lat, normal = _palm_axes_world(pos, "right")

    q = [IDENT]*20
    q[HN["ThumbFinger"]] = studio_remap_quat(_rot(normal, 1.2))  # opposition
    angles = revo2_joint_angles_from_glove(_Frame(q), side="right")

    for jn in ("right_thumb_metacarpal_joint",
               "right_thumb_proximal_joint",
               "right_thumb_distal_joint"):
        assert jn in angles
    # distal mimics proximal x1
    assert angles["right_thumb_distal_joint"] == pytest.approx(
        angles["right_thumb_proximal_joint"], abs=1e-9)
    # opposition (uncalibrated per-side fallback) drives metacarpal off zero
    assert angles["right_thumb_metacarpal_joint"] > 0.3


def test_glove_thumb_flexion_uses_bone_angle():
    import math
    from revo2_control.revo2_urdf import revo2_joint_angles_from_glove
    from revo2_control.quat import multiply
    from revo2_control.virdyn import HN

    IDENT = (1.0, 0.0, 0.0, 0.0)

    class _Frame:
        def __init__(self, quats):
            self.quaternions = list(quats)
            self.sensor_states = [1] * 20
            self.frame_index = 0

    def _rot(ax, a):
        h = a / 2.0
        s = math.sin(h)
        return (math.cos(h), ax[0]*s, ax[1]*s, ax[2]*s)

    # cumulative curl of the thumb chain -> large bone-relative angle -> prox up
    R = _rot((0.0, 0.0, 1.0), 0.5)
    q = [IDENT]*20
    q[HN["ThumbFinger"]] = R
    q[HN["ThumbFinger1"]] = multiply(R, R)
    q[HN["ThumbFinger2"]] = multiply(multiply(R, R), R)
    angles = revo2_joint_angles_from_glove(_Frame(q), side="right")
    assert angles["right_thumb_proximal_joint"] > 0.3
```

- [ ] **Step 2: Run to verify fail**

Run: `cd /home/allen_he/workspace/revo2 && python -m pytest tests/test_revo2_urdf.py -k "hybrid_opp or flexion_uses_bone" -q`
Expected: FAIL — `distal` currently comes from the IP segment (not `= proximal`), and opposition uses the old azimuth.

- [ ] **Step 3: Replace the thumb section**

In `revo2_joint_angles_from_glove`, delete the two swing-twist thumb blocks and replace with:

```python
    # --- thumb (HYBRID): opposition = task-space tip azimuth (the DOF the
    #     field test found broken); flexion = bone-relative-angle (high-SNR,
    #     ~1:1). swing-twist is gone -- it polluted BOTH DoF via one wrong
    #     axis. See docs/superpowers/specs/2026-07-02-thumb-task-space-design.md.
    from .thumb_task_space import thumb_opposition_azimuth
    tb = _GLOVE_THUMB_BASE
    thumb_prox_jn, thumb_dist_jn = thumb_flex

    _pb = None
    if (calibration is not None and calibration.has_rest
            and calibration.palm_basis is not None):
        _pb = calibration.palm_basis
    opp_az = thumb_opposition_azimuth(frame, side=side, palm_basis=_pb)
    if calibration is not None and calibration.has_rest:
        mc = calibration.apply_thumb_opposition(opp_az)
    else:
        from .hand_calibration import HandCalibration
        mc = HandCalibration(side=side).apply_thumb_opposition(opp_az)
    angles[thumb_opp] = clamp(mc, 0.0, limit(thumb_opp))

    # flexion: proximal from CMC/MCP bone bend, distal mimics proximal x1
    a_tprox = _rel_bone_angle(quats, tb, tb + 1)
    if calibration is not None:
        px = calibration.apply_finger_curl(
            thumb_prox_jn, a_tprox, _CURL_GAIN_PROXIMAL, limit(thumb_prox_jn))
    else:
        px = max(0.0, a_tprox - _CURL_DEADZONE) * _CURL_GAIN_PROXIMAL
    angles[thumb_prox_jn] = clamp(px, 0.0, limit(thumb_prox_jn))
    angles[thumb_dist_jn] = angles[thumb_prox_jn]   # URDF mimic x1
```

Then remove the now-unused `from .virdyn import _thumb_opposition` at the top of the function (grep first: the four-finger block does not use it).

- [ ] **Step 4: Run to verify pass + full suite**

Run: `cd /home/allen_he/workspace/revo2 && python -m pytest tests/test_revo2_urdf.py tests/test_revo2_glove_solve.py -q`
Expected: PASS. Then `python -m pytest -q` for the whole suite; re-point any test that asserted the OLD swing-twist thumb behavior to the hybrid expectation (do NOT weaken the solve).

- [ ] **Step 5: Commit**

```bash
cd /home/allen_he/workspace/revo2
git add src/revo2_control/revo2_urdf.py tests/test_revo2_urdf.py
git commit -m "feat(thumb): hybrid solve — task-space opp + bone-angle flex

Co-Authored-By: Claude Opus 4.8 (1M context) <noreply@anthropic.com>"
```

---

### Task 5: Wire the smoother + telemetry into the GUI

**Files:**
- Modify: `examples/glove_viz.py`
- Test: `tests/test_glove_viz.py` (append a headless test)

**Interfaces:**
- Consumes: `thumb_task_space.ThumbSmoother`, `thumb_opposition_azimuth` (Tasks 1,2); existing GUI structure (`revo2_urdf.revo2_joint_angles_from_glove`, `self.calibration`).
- Produces: module-level `thumb_opp_azimuth_telemetry(frame, side="right") -> dict` returning `{"opp_az": float}`; a `ThumbSmoother` instance on the viz object per hand; `α` tunable via `,`/`.`.

**Design notes:**
- The smoother acts on the opposition SCALAR before it becomes the metacarpal angle. Minimal wiring that keeps the solve pure: after `angles = revo2_urdf.revo2_joint_angles_from_glove(...)`, recompute the opposition azimuth, push through the per-hand `ThumbSmoother`, re-run `apply_thumb_opposition` on the smoothed value, and overwrite `angles["<side>_thumb_metacarpal_joint"]`. Flexion (proximal/distal) is left as the solve produced it.
- α keys: `Key_Minus`/`Key_Plus`/`Key_Equal` are already bound to spacing/zoom — do NOT steal them. Bind `,` (`Key_Comma`) to decrease α, `.` (`Key_Period`) to increase, clamp `[0.05, 1.0]`, step `0.05`; print the new α.
- Telemetry: add `thumb_opp_azimuth_telemetry` and show `opp_az` + current α in the HUD near the existing thumb readouts.

- [ ] **Step 1: Write the failing headless test (append to tests/test_glove_viz.py)**

```python
def test_thumb_opp_azimuth_telemetry_shape():
    import importlib
    gv = importlib.import_module("glove_viz")
    IDENT = (1.0, 0.0, 0.0, 0.0)

    class _Frame:
        def __init__(self, quats):
            self.quaternions = list(quats)
            self.sensor_states = [1] * 20
            self.frame_index = 0

    tel = gv.thumb_opp_azimuth_telemetry(_Frame([IDENT]*20), side="right")
    assert set(tel.keys()) == {"opp_az"}
    assert isinstance(tel["opp_az"], float)
```

(Keep the file's existing Qt/GL skip guard.)

- [ ] **Step 2: Run to verify fail**

Run: `cd /home/allen_he/workspace/revo2 && python -m pytest tests/test_glove_viz.py -k opp_azimuth_telemetry -q`
Expected: FAIL — `AttributeError: module 'glove_viz' has no attribute 'thumb_opp_azimuth_telemetry'` (or SKIP if no Qt; if skipped, verify by importing the function directly after Step 3).

- [ ] **Step 3: Add telemetry, smoother instances, override, α keys**

3a. Near the other telemetry helpers (~82–130):

```python
def thumb_opp_azimuth_telemetry(frame, side: str = "right"):
    """Raw task-space opposition azimuth for the HUD."""
    from revo2_control.thumb_task_space import thumb_opposition_azimuth
    return {"opp_az": float(thumb_opposition_azimuth(frame, side=side))}
```

3b. In `__init__` near `self.calibration = load_calibration(...)` (~751):

```python
        from revo2_control.thumb_task_space import ThumbSmoother
        self.thumb_opp_smoother_r = ThumbSmoother(alpha=0.5)
        self.thumb_opp_smoother_l = ThumbSmoother(alpha=0.5)
```

3c. After each `angles = revo2_urdf.revo2_joint_angles_from_glove(fr, ... side=SIDE ...)` (~686, ~1092), overwrite the metacarpal with the smoothed opposition (match the site's side/prefix and smoother):

```python
        from revo2_control.thumb_task_space import thumb_opposition_azimuth
        _pb = (self.calibration.palm_basis
               if (self.calibration.has_rest
                   and self.calibration.palm_basis is not None) else None)
        _az = thumb_opposition_azimuth(fr, side="right", palm_basis=_pb)
        _az = self.thumb_opp_smoother_r.update(_az)
        angles["right_thumb_metacarpal_joint"] = self.calibration.apply_thumb_opposition(_az)
```

3d. In `keyPressEvent` (~913), next to the other `if kk == ...` blocks:

```python
        if kk == QtCore.Qt.Key_Comma:      # , decrease thumb opp smoothing alpha
            self.thumb_opp_smoother_r.alpha = max(0.05, self.thumb_opp_smoother_r.alpha - 0.05)
            self.thumb_opp_smoother_l.alpha = self.thumb_opp_smoother_r.alpha
            print(f"[thumb] opp smoothing alpha = {self.thumb_opp_smoother_r.alpha:.2f}")
        if kk == QtCore.Qt.Key_Period:     # . increase thumb opp smoothing alpha
            self.thumb_opp_smoother_r.alpha = min(1.0, self.thumb_opp_smoother_r.alpha + 0.05)
            self.thumb_opp_smoother_l.alpha = self.thumb_opp_smoother_r.alpha
            print(f"[thumb] opp smoothing alpha = {self.thumb_opp_smoother_r.alpha:.2f}")
```

3e. In the HUD text (~1049), add:

```python
        topp_ts = thumb_opp_azimuth_telemetry(fr, side="right")
        # include in the HUD string, e.g.:
        # f"thumb opp_az={topp_ts['opp_az']:+.2f}  a={self.thumb_opp_smoother_r.alpha:.2f}"
```

- [ ] **Step 4: Run to verify pass + import side-effect check**

Run: `cd /home/allen_he/workspace/revo2 && python -m pytest tests/test_glove_viz.py -q`
Expected: PASS (or clean SKIP if no Qt/GL). Then: `python -c "import sys; sys.path.insert(0,'examples'); import glove_viz; print('ok')"` → prints `ok`, opens no window.

- [ ] **Step 5: Commit**

```bash
cd /home/allen_he/workspace/revo2
git add examples/glove_viz.py tests/test_glove_viz.py
git commit -m "feat(thumb): GUI opp smoother + azimuth telemetry, , / . tune alpha

Co-Authored-By: Claude Opus 4.8 (1M context) <noreply@anthropic.com>"
```

---

### Task 6: Delete swing-twist, retire the stale caveat, sync docs

**Files:**
- Delete (if no live callers): `src/revo2_control/thumb_swing_twist.py`, `tests/test_thumb_swing_twist.py`
- Modify: `src/revo2_control/virdyn.py` (remove `_thumb_opposition` + `_thumb_opposition_azimuth` if unused, or update caveat), `tests/test_thumb_opposition.py`
- Modify: `README.md`, `docs/OVERVIEW.md` (thumb status lines)

**Interfaces:** none (dead-code removal + docs).

**Design notes:**
- Grep before deleting: `grep -rn "thumb_cmc_swing_twist\|_thumb_opposition\|thumb_swing_twist\|thumb_swing_twist_telemetry" src/ examples/ tests/`. Expected live callers after Tasks 3–5: none (Task 3 removed the calibration readers, Task 4 removed the urdf import, Task 5 replaced the GUI telemetry). If `glove_viz.thumb_swing_twist_telemetry` still exists, delete it and its usages too.
- README/OVERVIEW currently say the thumb calibration is unconfirmed pending merge. Update to: hybrid task-space opposition + bone-angle flexion implemented; awaiting the live GUI wear-test (Task 7) before final sign-off.

- [ ] **Step 1: Grep for remaining callers**

Run: `cd /home/allen_he/workspace/revo2 && grep -rn "thumb_cmc_swing_twist\|_thumb_opposition\|thumb_swing_twist" src/ examples/ tests/`
Expected: only definitions + their own tests (no live callers). Note anything that IS a live caller and fix it before deleting.

- [ ] **Step 2: Delete dead code + tests**

```bash
cd /home/allen_he/workspace/revo2
git rm src/revo2_control/thumb_swing_twist.py tests/test_thumb_swing_twist.py
```

Remove `_thumb_opposition` / `_thumb_opposition_azimuth` from `virdyn.py` (and `_OPP_REST_AZ`/`_OPP_GAIN` if nothing else references them — grep). Delete or re-point `tests/test_thumb_opposition.py` (it tests the removed function).

- [ ] **Step 3: Update docs**

Edit `README.md` and `docs/OVERVIEW.md` thumb-status lines per the design note. If a caveat comment survives anywhere referencing "LIVE WEAR-TEST STILL NEEDED" on the removed function, delete it.

- [ ] **Step 4: Run full suite**

Run: `cd /home/allen_he/workspace/revo2 && python -m pytest -q`
Expected: PASS — green suite, no references to deleted symbols (an import error here means a caller was missed in Step 1).

- [ ] **Step 5: Commit**

```bash
cd /home/allen_he/workspace/revo2
git add -A
git commit -m "refactor(thumb): delete swing-twist; hybrid solve is canonical; sync docs

Co-Authored-By: Claude Opus 4.8 (1M context) <noreply@anthropic.com>"
```

---

### Task 7: Live GUI wear-test (manual, user-driven — the acceptance gate)

**Files:** none (verification only). Follows rule [[no-terminal-testing]].

**This task is NOT automatable and NOT a code change.** It is the acceptance gate the offline tests cannot provide.

- [ ] **Step 1: Launch the viz on the Orin with the glove connected**

The user (wearing the glove, watching the Orin screen) launches the GUI per `docs/TELEOP.md`. The agent does NOT shout motions at a terminal.

- [ ] **Step 2: Calibrate via keys C → V → B (→ G for fingers)**

**C** (rest: flat hand, thumb naturally adducted), **V** (full opposition: thumb tip toward pinky base), **B** (thumb bend: curl thumb toward palm WITHOUT sweeping across), optionally **G** (four-finger fist). Each prints confirmation.

- [ ] **Step 3: Confirm the four acceptance criteria in the GUI**

Watching the URDF thumb:
1. **Opposition isolated** — sweeping the thumb across the palm moves the metacarpal only; the thumb does not spuriously curl.
2. **Flexion isolated** — curling the thumb toward the palm moves proximal (+coupled distal) only; it does not spuriously oppose.
3. **Range** — full human opposition/flexion reaches near the joint limits (thumb can touch other fingertips).
4. **Stability** — no visible jitter at rest; if jittery, press `.`/`,` to tune α and re-confirm.

- [ ] **Step 4: Record the verdict**

If all four pass: thumb confirmed; update the memory note ([[teleop-fixes-pending-deploy]] / a new thumb note) and proceed to branch-merge discussion. If any fail: capture which criterion + direction and feed back — likely a sign/gain tweak in the per-side fallback or the calibration, NOT a re-architecture. Re-run the affected offline test first, then re-verify in the GUI.

---

## Notes for the executor

- Run tests from repo root with `python -m pytest`; if the project mandates a specific env per `docs/DEV_GUIDE.md`, activate it first.
- Commit per-task as shown; do not squash across tasks.
- If an offline property test and the design disagree, STOP and reconcile with the spec §2.0 measured values — do not weaken a test to force green (superpowers:verification-before-completion).
- Task 7 is a human gate; do not mark the feature "done" or merge `feature/glove-viz` until the user reports Step 4 passing.
