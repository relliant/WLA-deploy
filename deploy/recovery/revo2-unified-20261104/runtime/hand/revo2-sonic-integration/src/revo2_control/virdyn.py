"""Virdyn mHand Pro glove integration (native Linux SDK, ctypes).

Mirrors third_party/mhandpro_linux_sdk/include/VDMocapSDK_mHandPro_DataType.h.
The vendor .so streams per-node orientation quaternions for a 20-node hand
skeleton; we turn the relevant joint pairs into finger-bend angles and reuse the
tested quat -> bend -> calibration -> safety pipeline (revo2_control.teleop).

ctypes structs + the mapping logic are pure and unit-tested. The .so is loaded
lazily (only when actually connecting to hardware), so this module imports fine
on machines without the SDK or the glove.

Revo2 channel order
-------------------
Revo2 has EXACTLY 6 controllable DOF, and the BrainCo SDK's true positions[]
channel order is (FingerId enum / python/demo/hand_demo.py finger_names):

    [Thumb(flex), ThumbAux(opposition), Index, Middle, Ring, Pinky]

i.e. the TWO thumb channels are adjacent at index 0 and 1. All six SDK
normalized position channels use 0..1000. Revo2 has no finger abduction/spread
DOF, so glove spread is ignored except for the single thumb opposition channel
(ch1), which is derived in the wrist frame.
"""
from __future__ import annotations

import ctypes
import math
import threading
from typing import Callable, List, Optional, Sequence, Tuple

from .safety import COMMAND_MAX, NUM_FINGERS, clamp_positions
from .teleop import FlexCalibration, quats_to_positions
from .quat import Quat, bend_angle

NODES_HAND = 20

# WorldSpace modes for Initial() (vendor _WorldSpace_ enum).
#   WS_Geo   = 0  geographic frame (right-handed, Z up)
#   WS_Unity = 1  Unity's left-handed Y-up frame
#
# CHOOSING THE WORLDSPACE (Phase 1 diagnosis)
# -------------------------------------------
# mHand Studio (the gold standard, decompiled Assembly-CSharp.dll) registers the
# data callback FIRST, then calls Initial(WorldSpace, rInitPos, lInitPos) with
# per-node bind-pose coordinates expressed in a frame CONSISTENT with that
# WorldSpace, then Connect(), GetFrequency(), SetFrequency(60). Data then arrives
# purely via the callback (~60Hz); Studio does NOT poll RecvMocapData and does
# NOT StartCalibration at startup.
#
# THE BUG: the vendor example's bind-pose coords (INITIAL_NODES_R/L, below) are
# in the GEOGRAPHIC frame (right-handed, Z up, z ~= 1.6m), but the previous code
# passed them while declaring WorldSpace=WS_Unity (left-handed, Y up) -- a FRAME
# MISMATCH. The SDK then reconciled an inconsistent rig against the live IMU
# stream and the published quaternion[20][4] stayed effectively FROZEN (<0.2 deg
# over seconds, even with the fingers moving) while frameIndex kept incrementing.
#
# THE FIX (Phase 1 winning config = frame-consistent Studio order, WS_Unity
# branch): keep WorldSpace=WS_Unity -- because the downstream exact Studio FK
# (revo2_control.glove_fk.studio_fk_exact, decompiled + verified, error 0.0) is
# only valid when Initial uses WS_Unity (it feeds the SDK quats straight in with
# NO axis flip / NO negation) -- and make the rig CONSISTENT with that frame by
# expressing the bind-pose coords in the Unity frame too (INITIAL_NODES_R/L_UNITY
# via _geo_to_unity()). WorldSpace and the coordinate frame now AGREE, so the
# SDK's internal FK has a valid rig and the per-node quaternions track the hand,
# while studio_fk_exact stays correct as-is.
#
# Hence initial() defaults to WS_UNITY paired with the Unity-frame rest rig.
WS_GEO = 0
WS_UNITY = 1

# HandNode index map (from VDMocapSDK_mHandPro_DataType.h _HandNodes_).
HN = {
    "Hand": 0,
    "ThumbFinger": 1, "ThumbFinger1": 2, "ThumbFinger2": 3,
    "IndexFinger": 4, "IndexFinger1": 5, "IndexFinger2": 6, "IndexFinger3": 7,
    "MiddleFinger": 8, "MiddleFinger1": 9, "MiddleFinger2": 10, "MiddleFinger3": 11,
    "RingFinger": 12, "RingFinger1": 13, "RingFinger2": 14, "RingFinger3": 15,
    "PinkyFinger": 16, "PinkyFinger1": 17, "PinkyFinger2": 18, "PinkyFinger3": 19,
}

# --- Correct Revo2 channel definitions -------------------------------------
# Revo2 positions[] order: [Thumb, ThumbAux, Index, Middle, Ring, Pinky].
# Channel slot names, in order, for documentation / tests.
REVO2_CHANNEL_NAMES: List[str] = [
    "Thumb", "ThumbAux", "Index", "Middle", "Ring", "Pinky",
]

# Per-finger node chains (base -> ... -> tip) for the 4 long fingers + thumb.
# Each adjacent (parent, child) pair contributes one bend_angle; the finger's
# flexion is the SUM of bend along its chain (MCP + PIP + DIP), which is far more
# robust than a single mid-joint pair.
_THUMB_CHAIN = [HN["ThumbFinger"], HN["ThumbFinger1"], HN["ThumbFinger2"]]
_INDEX_CHAIN = [HN["IndexFinger"], HN["IndexFinger1"], HN["IndexFinger2"], HN["IndexFinger3"]]
_MIDDLE_CHAIN = [HN["MiddleFinger"], HN["MiddleFinger1"], HN["MiddleFinger2"], HN["MiddleFinger3"]]
_RING_CHAIN = [HN["RingFinger"], HN["RingFinger1"], HN["RingFinger2"], HN["RingFinger3"]]
_PINKY_CHAIN = [HN["PinkyFinger"], HN["PinkyFinger1"], HN["PinkyFinger2"], HN["PinkyFinger3"]]

# Flexion chains in Revo2 channel order. ThumbAux (opposition) is NOT a chain
# bend, so it has no entry here and is computed separately (wrist-frame spread).
# Index -> chain mapping:  0 Thumb, 2 Index, 3 Middle, 4 Ring, 5 Pinky.
FLEXION_CHAINS = {
    0: _THUMB_CHAIN,   # Thumb flexion
    2: _INDEX_CHAIN,
    3: _MIDDLE_CHAIN,
    4: _RING_CHAIN,
    5: _PINKY_CHAIN,
}

# DEPRECATED legacy pair extraction order [Thumb, Index, Middle, Ring, Pinky,
# ThumbAux].  The input order remains available for old calibration files, but
# glove_frame_to_positions() remaps it to the canonical Revo2 output slots.
# New code should still use glove_frame_to_revo2_positions(), whose chain-sum
# flexion and wrist-frame thumb opposition are the authoritative signals.
FINGER_BONE_PAIRS: List[Tuple[int, int]] = [
    (HN["ThumbFinger"], HN["ThumbFinger2"]),    # Thumb
    (HN["IndexFinger"], HN["IndexFinger2"]),    # Index
    (HN["MiddleFinger"], HN["MiddleFinger2"]),  # Middle
    (HN["RingFinger"], HN["RingFinger2"]),      # Ring
    (HN["PinkyFinger"], HN["PinkyFinger2"]),    # Pinky
    (HN["ThumbFinger"], HN["ThumbFinger1"]),    # ThumbAux (legacy, coupled)
]
_LEGACY_PAIR_TO_REVO2_CHANNEL_ORDER = (0, 5, 1, 2, 3, 4)


# --- ctypes structs matching the vendor header ---
# enums are ints; arrays are fixed-size. Quaternion order is wxyz (per header).
class GloveMocapData(ctypes.Structure):
    _fields_ = [
        ("glove", ctypes.c_int),                       # _GloveMode_
        ("isUpdate", ctypes.c_bool),
        ("frameIndex", ctypes.c_int),
        ("devicePower", ctypes.c_float),
        ("frequency", ctypes.c_int),
        ("sensorState", ctypes.c_int * NODES_HAND),    # _SensorState_[20]
        ("gyr", (ctypes.c_float * 3) * NODES_HAND),
        ("acc", (ctypes.c_float * 3) * NODES_HAND),
        ("velocity", (ctypes.c_float * 3) * NODES_HAND),
        ("position", (ctypes.c_float * 3) * NODES_HAND),
        ("quaternion", (ctypes.c_float * 4) * NODES_HAND),  # [20][4] wxyz
    ]


# C callback type: void cb(GloveMocapData R, GloveMocapData L)  (Cdecl)
MOCAP_CALLBACK = ctypes.CFUNCTYPE(None, GloveMocapData, GloveMocapData)
# Every trampoline ever handed to the vendor SDK.  It never unregisters,
# so these must never be collected.
_REGISTERED_CALLBACKS: list = []


def _node_quat(frame, node: int) -> Quat:
    """Read node `node`'s quaternion (wxyz) from either a raw GloveMocapData
    (`.quaternion[i][j]`) or a GloveStreamReader snapshot (`.quaternions[i]`)."""
    q = getattr(frame, "quaternion", None)
    if q is not None:  # raw ctypes GloveMocapData
        n = q[node]
        return (n[0], n[1], n[2], n[3])  # wxyz
    qs = frame.quaternions  # GloveFrame snapshot
    n = qs[node]
    return (n[0], n[1], n[2], n[3])


def frame_to_bend_pairs(frame) -> List[Tuple[Quat, Quat]]:
    """LEGACY: extract the 6 (parent, child) quaternion pairs (old order)."""
    return [(_node_quat(frame, p), _node_quat(frame, c)) for (p, c) in FINGER_BONE_PAIRS]


def glove_frame_to_positions(frame,
                             calibrations: Sequence[FlexCalibration],
                             channel_order: Optional[Sequence[int]] = None) -> List[int]:
    """LEGACY signals -> 6 safe commands in canonical Revo2 output order.

    The calibration input remains indexed by the old single-pair order.  The
    default output is remapped to [Thumb, ThumbAux, Index, Middle, Ring, Pinky]
    so this compatibility API cannot silently drive the wrong actuator. New
    code should call
    glove_frame_to_revo2_positions() which uses the correct channel order
    [Thumb, ThumbAux, Index, Middle, Ring, Pinky] and chain-sum flexion.
    """
    if channel_order is None:
        channel_order = _LEGACY_PAIR_TO_REVO2_CHANNEL_ORDER
    pairs = frame_to_bend_pairs(frame)
    return quats_to_positions(pairs, calibrations, channel_order=channel_order)


# --- correct Revo2 mapping --------------------------------------------------
def _chain_sum_bend(frame, chain: Sequence[int]) -> float:
    """Sum of bend_angle over each adjacent (parent, child) pair along a finger
    chain -> total flexion (radians). Straight finger -> ~0; curled -> large."""
    total = 0.0
    for parent, child in zip(chain, chain[1:]):
        total += bend_angle(_node_quat(frame, parent), _node_quat(frame, child))
    return total


# --- thumb opposition (metacarpal): SIGNED palm-plane azimuth -----------------
# Geometry-derived, CALIBRATION-FREE remap constants for the opposition azimuth.
# REST_AZ = the metacarpal-azimuth of an ADDUCTED (rest) thumb, about the palm
# normal in the (up, lateral) palm plane. From studio_bone_fk geometry it is
# ~-1.00 rad for the identity rest rig and ~-0.90 rad for a real straight-hand
# frame; -0.836 sits in that adducted band and maps a real straight thumb to ~0.
# GAIN scales the usable opposition azimuth swing (~1.36 rad from adducted to a
# full cross-palm opposition) onto the metacarpal's [0, 1.57] range. These are
# ONE-TIME geometry constants, NOT a per-user calibration (the rest of the
# pipeline is calibration-free and this stays so). A live wear-test may nudge
# them slightly (REST_AZ within -0.84..-1.0, GAIN so full user opposition reaches
# ~1.57); see the live-test caveat below.
_OPP_REST_AZ = -0.836
_OPP_GAIN = 1.20

# Palm-frame nodes for studio_bone_fk: wrist + the four long-finger BASE knuckles
# (mean = palm "up" direction), plus the thumb metacarpal bone (ThumbFinger ->
# ThumbFinger1) whose azimuth is the opposition signal.
_PALM_KNUCKLES = (HN["IndexFinger"], HN["MiddleFinger"],
                  HN["RingFinger"], HN["PinkyFinger"])


def _all_node_quats(frame):
    """20 per-node wxyz quats from a raw ctypes GloveMocapData (.quaternion) or a
    GloveFrame snapshot (.quaternions). Reuses the same dual-source convention as
    _node_quat so _thumb_opposition accepts either frame type."""
    q = getattr(frame, "quaternion", None)
    if q is not None:  # raw ctypes GloveMocapData
        return [(q[i][0], q[i][1], q[i][2], q[i][3]) for i in range(NODES_HAND)]
    qs = frame.quaternions  # GloveFrame snapshot
    return [(n[0], n[1], n[2], n[3]) for n in qs]


def _thumb_opposition_azimuth(frame, side: str = "right") -> float:
    """RAW signed thumb-opposition azimuth (radians), BEFORE the rest-offset /
    gain remap. This is the load-bearing geometric signal; _thumb_opposition()
    just shifts + scales + clamps it onto the metacarpal range.

    It is the SIGNED angle of the thumb METACARPAL bone (ThumbFinger ->
    ThumbFinger1) projected into the palm plane spanned by:

        up      = mean(index, middle, ring, pinky base) - wrist   (along fingers)
        lateral = pinky_base - index_base                         (across palm)

    as ``atan2(dot(mc, lateral), dot(mc, up))`` -- full range (-pi, pi], signed,
    direction-aware. All node positions come from glove_fk.studio_bone_fk in the
    WRIST-LOCAL frame, so the signal is heading-invariant (a global wrist yaw
    changes it by 0). An adducted thumb (alongside the index) is at one extreme
    (negative); a thumb opposed across the palm toward the pinky swings it
    positive -- so opposition INCREASES the azimuth."""
    from .glove_fk import studio_bone_fk  # lazy: pure geometry, no SDK/serial

    quats = _all_node_quats(frame)
    pos, _ = studio_bone_fk(quats, side)
    wx, wy, wz = pos[HN["Hand"]]
    kx = sum(pos[i][0] for i in _PALM_KNUCKLES) / 4.0
    ky = sum(pos[i][1] for i in _PALM_KNUCKLES) / 4.0
    kz = sum(pos[i][2] for i in _PALM_KNUCKLES) / 4.0
    up = (kx - wx, ky - wy, kz - wz)
    ix, iy, iz = pos[HN["IndexFinger"]]
    px, py, pz = pos[HN["PinkyFinger"]]
    lateral = (px - ix, py - iy, pz - iz)
    tx, ty, tz = pos[HN["ThumbFinger"]]
    t1x, t1y, t1z = pos[HN["ThumbFinger1"]]
    mc = (t1x - tx, t1y - ty, t1z - tz)  # thumb metacarpal bone direction
    dot_lat = mc[0] * lateral[0] + mc[1] * lateral[1] + mc[2] * lateral[2]
    dot_up = mc[0] * up[0] + mc[1] * up[1] + mc[2] * up[2]
    return math.atan2(dot_lat, dot_up)


def _thumb_opposition_command_from_azimuth(az: float) -> float:
    cmd = (az - _OPP_REST_AZ) * _OPP_GAIN
    return cmd if cmd > 0.0 else 0.0


def _thumb_opposition(frame) -> float:
    """ThumbAux opposition command from signed palm-plane thumb azimuth.

    The underlying azimuth is direction-aware; this wrapper applies the legacy
    calibration-free rest offset/gain and floors extension at 0. The URDF path
    clamps the upper joint limit downstream.
    """
    return _thumb_opposition_command_from_azimuth(
        _thumb_opposition_azimuth(frame))


def glove_frame_to_revo2_raw(frame) -> List[float]:
    """6 RAW scalars in the CORRECT Revo2 channel order
    [Thumb, ThumbAux, Index, Middle, Ring, Pinky].

    - slot 0 Thumb:    chain-sum flexion bend(Thumb->Thumb1)+bend(Thumb1->Thumb2)
    - slot 1 ThumbAux: thumb opposition (wrist-frame spread vs. index)
    - slot 2 Index:    chain-sum flexion (MCP+PIP+DIP)
    - slot 3 Middle:   chain-sum flexion
    - slot 4 Ring:     chain-sum flexion
    - slot 5 Pinky:    chain-sum flexion
    """
    raw = [0.0] * NUM_FINGERS
    for slot, chain in FLEXION_CHAINS.items():
        raw[slot] = _chain_sum_bend(frame, chain)
    raw[1] = _thumb_opposition(frame)  # ThumbAux opposition
    return raw


def glove_frame_to_revo2_positions(frame,
                                   calibrations: Sequence[FlexCalibration]) -> List[int]:
    """One glove frame -> 6 safe Revo2 commands in CORRECT order and scale.

    Channel order is [Thumb, ThumbAux, Index, Middle, Ring, Pinky]. Computes the
    6 raw scalars (chain-sum flexion for the 4 fingers + thumb flexion at ch0;
    thumb opposition at ch1 via the wrist-frame method), normalizes each through
    its FlexCalibration (calibrations[i] applies to slot i), then routes through
    safety.clamp_positions (uniform SDK normalized range clamp).

    `calibrations` must have 6 entries indexed by Revo2 channel slot. `frame` may
    be a raw ctypes GloveMocapData or a GloveStreamReader GloveFrame snapshot.
    """
    if len(calibrations) != NUM_FINGERS:
        raise ValueError(
            f"calibrations must have {NUM_FINGERS} entries, got {len(calibrations)}")
    raw = glove_frame_to_revo2_raw(frame)
    positions = [
        calibrations[i].normalize(raw[i]) * COMMAND_MAX[i]
        for i in range(NUM_FINGERS)
    ]
    return clamp_positions(positions)


# --- native SDK binding (lazy) ---
# Initial-pose (rest) node coordinates, meters, from the vendor example
# (libCodeTest.h, USE_EXIST branch). Passed to Initial() so the SDK has a real
# bone-length rig and outputs valid position[] via its internal FK. WITHOUT this
# (passing zeros), position[] is degenerate -- the root cause of bad shapes.
#
# INITIAL_NODES_R/L are the RAW vendor coords in the GEOGRAPHIC frame
# (right-handed, Z up, z ~= 1.6m). They are retained for reference / WS_GEO use,
# but initial() defaults to WS_UNITY and therefore uses the Unity-frame variants
# below so the rig frame MATCHES the WorldSpace (see the WS_GEO/WS_UNITY note).
INITIAL_NODES_R = [
    (0.748, 0.000, 1.597), (0.782, 0.042, 1.600), (0.817, 0.077, 1.600), (0.842, 0.101, 1.600),
    (0.792, 0.026, 1.604), (0.862, 0.040, 1.603), (0.912, 0.040, 1.601), (0.939, 0.040, 1.599),
    (0.794, 0.010, 1.604), (0.864, 0.014, 1.603), (0.917, 0.014, 1.600), (0.951, 0.014, 1.597),
    (0.793, -0.001, 1.605), (0.856, -0.008, 1.604), (0.903, -0.008, 1.600), (0.935, -0.008, 1.597),
    (0.791, -0.016, 1.604), (0.847, -0.031, 1.603), (0.884, -0.031, 1.601), (0.908, -0.031, 1.600),
]
INITIAL_NODES_L = [(-x, y, z) for (x, y, z) in INITIAL_NODES_R]


def _geo_to_unity(nodes):
    """Re-express Geo-frame bind-pose coords in the Unity frame, so the rig is
    CONSISTENT with WorldSpace=WS_Unity (the frame-mismatch fix; same transform
    Phase-1's /tmp/diag_ws.py used for its winning WS_Unity config).

    Recenter on the wrist (node 0), then map Geo(x, y, z) -> Unity(x, z, y): the
    geographic up-axis (z) becomes Unity's up-axis (Y), and the y<->z swap flips
    handedness (Geo right-handed -> Unity left-handed). Bone lengths/topology are
    preserved; only the frame changes."""
    wx, wy, wz = nodes[0]
    return [((x - wx), (z - wz), (y - wy)) for (x, y, z) in nodes]


# Unity-frame rest rig (DEFAULT, paired with WorldSpace=WS_Unity).
INITIAL_NODES_R_UNITY = _geo_to_unity(INITIAL_NODES_R)
INITIAL_NODES_L_UNITY = _geo_to_unity(INITIAL_NODES_L)


# glibc malloc.h: M_PERTURB == -6.  The deployed Virdyn SDK build
# 79bd33d5dfc2e29b11b06847f6753bf79efa6288 has a native constructor bug:
# HandsMocap allocates a 9472-byte object, then delete[]s an internal pointer
# before initializing that slot.  A dirty heap therefore crashes in free(); a
# zero-filled allocation makes the bogus "old pointer" NULL.  M_PERTURB is a
# process-global allocator setting with no getter, so it cannot be safely
# "restored" to an unknown prior value.  Enable it once, before the first
# Initial(), and keep it enabled for this dedicated glove/viz process.
_M_PERTURB = -6
_VENDOR_INITIAL_ZERO_FILL = 255
_ALLOCATOR_GUARD_UNATTEMPTED = 0
_ALLOCATOR_GUARD_ENABLED = 1
_ALLOCATOR_GUARD_FAILED = 2
_VENDOR_ALLOCATOR_GUARD_STATE = _ALLOCATOR_GUARD_UNATTEMPTED
_VENDOR_ALLOCATOR_GUARD_FAILURE = None
_VENDOR_ALLOCATOR_GUARD_LOCK = threading.Lock()
_VENDOR_INITIAL_CALL_LOCK = threading.Lock()


def _set_malloc_perturb(value: int) -> bool:
    """Set glibc's allocation-fill byte for the next native allocations."""
    try:
        mallopt = ctypes.CDLL(None, use_errno=True).mallopt
    except (AttributeError, OSError):
        return False
    mallopt.argtypes = [ctypes.c_int, ctypes.c_int]
    mallopt.restype = ctypes.c_int
    return mallopt(_M_PERTURB, int(value)) == 1


def _ensure_vendor_allocator_guard() -> None:
    """Enable the process-wide Virdyn allocation guard exactly once.

    A failed enable attempt is sticky: retrying the native allocator mutation
    would make startup outcome depend on timing. Every later caller therefore
    fails closed without invoking ``mallopt`` again.
    """
    global _VENDOR_ALLOCATOR_GUARD_STATE
    global _VENDOR_ALLOCATOR_GUARD_FAILURE

    with _VENDOR_ALLOCATOR_GUARD_LOCK:
        if _VENDOR_ALLOCATOR_GUARD_STATE == _ALLOCATOR_GUARD_ENABLED:
            return
        if _VENDOR_ALLOCATOR_GUARD_STATE == _ALLOCATOR_GUARD_FAILED:
            raise RuntimeError(
                "Virdyn Initial zero-fill allocator guard previously failed; "
                "refusing a native call that can segfault"
            ) from _VENDOR_ALLOCATOR_GUARD_FAILURE
        try:
            enabled = _set_malloc_perturb(_VENDOR_INITIAL_ZERO_FILL)
        except Exception as exc:
            _VENDOR_ALLOCATOR_GUARD_STATE = _ALLOCATOR_GUARD_FAILED
            _VENDOR_ALLOCATOR_GUARD_FAILURE = exc
            raise RuntimeError(
                "Virdyn Initial zero-fill allocator guard is unavailable; "
                "refusing a native call that can segfault"
            ) from exc
        if not enabled:
            failure = RuntimeError("mallopt(M_PERTURB, 255) returned failure")
            _VENDOR_ALLOCATOR_GUARD_STATE = _ALLOCATOR_GUARD_FAILED
            _VENDOR_ALLOCATOR_GUARD_FAILURE = failure
            raise RuntimeError(
                "Virdyn Initial zero-fill allocator guard is unavailable; "
                "refusing a native call that can segfault"
            ) from failure
        _VENDOR_ALLOCATOR_GUARD_STATE = _ALLOCATOR_GUARD_ENABLED
        _VENDOR_ALLOCATOR_GUARD_FAILURE = None


class VirdynGlove:
    """Thin ctypes binding to libVDMocapSDK_mHandProArm64.so.

    Usage (mHand Studio order -- callback FIRST, then Initial, then Connect):
        glove = VirdynGlove("third_party/mhandpro_linux_sdk/lib/arm64/libVDMocapSDK_mHandProArm64.so")
        glove.set_callback(my_cb)     # my_cb(right: GloveMocapData, left: GloveMocapData)
        glove.initial()               # WS_Unity + Unity-frame rest rig (frame-consistent)
        state = glove.connect()       # -> ConnectState 0/1/2/3
        glove.get_frequency()         # informational
        glove.set_frequency(60)       # match Studio's 60Hz
        ...                           # data arrives via the callback (~60Hz)
        glove.disconnect()

    set_callback() has NO ordering dependency and may be called before initial()
    (matching Studio, which registers the callback first).
    """

    def __init__(self, so_path: str):
        self._lib = ctypes.CDLL(so_path)
        self._cb_ref = None  # keep a ref so the callback isn't GC'd
        # bind the functions we use (signatures from libCodeTest.h)
        self._Initial = self._lib.Initial
        self._Initial.restype = None
        self._SetGloveDataCallBackFunc = self._lib.SetGloveDataCallBackFunc
        self._SetGloveDataCallBackFunc.argtypes = [MOCAP_CALLBACK]
        self._SetGloveDataCallBackFunc.restype = None
        self._Connect = self._lib.Connect
        self._Connect.restype = ctypes.c_int
        self._DisConnect = self._lib.DisConnect
        self._DisConnect.restype = None
        # SetFrequency(int) -> bool ; GetFrequency(int* r, int* l) -> void.
        # Both are part of Studio's connect path (informational GetFrequency,
        # then SetFrequency(60)). Bound defensively in case an older .so lacks
        # them.
        try:
            self._SetFrequency = self._lib.SetFrequency
            self._SetFrequency.argtypes = [ctypes.c_int]
            self._SetFrequency.restype = ctypes.c_bool
        except AttributeError:
            self._SetFrequency = None
        try:
            self._GetFrequency = self._lib.GetFrequency
            self._GetFrequency.argtypes = [ctypes.POINTER(ctypes.c_int),
                                           ctypes.POINTER(ctypes.c_int)]
            self._GetFrequency.restype = None
        except AttributeError:
            self._GetFrequency = None
        # SetFingersHorizontalDimension(bool) -> bool : the '手指张合' switch that
        # ENABLES four-finger abduction (lateral spread). Default OFF; call with
        # True AFTER connect() or the four finger-base quats stay equal to wrist.
        try:
            self._SetFingersHorizontalDimension = self._lib.SetFingersHorizontalDimension
            self._SetFingersHorizontalDimension.argtypes = [ctypes.c_bool]
            self._SetFingersHorizontalDimension.restype = ctypes.c_bool
        except AttributeError:
            self._SetFingersHorizontalDimension = None

    def set_callback(self, fn: Callable[[GloveMocapData, GloveMocapData], None]) -> None:
        """Register the data callback. NO ordering dependency -- mHand Studio
        registers the callback BEFORE Initial(), so this may be called first."""
        self._cb_ref = MOCAP_CALLBACK(fn)  # keep ref alive
        # The vendor keeps the raw function pointer for the life of the process
        # and has no unregister call, so the trampoline must outlive this object.
        # A reconnect retry discards the old VirdynGlove; without this the freed
        # libffi closure stays registered and the SDK's receive thread can call
        # into released memory.
        _REGISTERED_CALLBACKS.append(self._cb_ref)
        self._SetGloveDataCallBackFunc(self._cb_ref)

    def initial(self, world_space: int = WS_UNITY,
                init_pos_r=None, init_pos_l=None) -> None:
        """Call Initial(WorldSpace, initPosR[20][3], initPosL[20][3]).

        Defaults to WS_UNITY (=1) paired with the Unity-frame rest rig
        (INITIAL_NODES_R/L_UNITY), the frame-CONSISTENT pairing Phase 1 settled
        on: WorldSpace and the coordinate frame now AGREE (the old default,
        WS_UNITY + Geo-frame coords, was the frame MISMATCH that left
        quaternion[20][4] effectively frozen while frameIndex kept incrementing).
        WS_Unity is required so the downstream studio_fk_exact (which feeds the
        SDK quats straight in, no axis flip) stays correct. See the
        WS_GEO/WS_UNITY note at the top of this module.

        Pass world_space=WS_GEO (=0) only together with coords in the geographic
        right-handed Z-up frame (e.g. init_pos_r=INITIAL_NODES_R).

        The rest rig lets the SDK run its internal FK and emit valid position[];
        passing zeros yields degenerate position[].
        """
        if init_pos_r is None:
            init_pos_r = INITIAL_NODES_R_UNITY
        if init_pos_l is None:
            init_pos_l = INITIAL_NODES_L_UNITY
        arr_t = (ctypes.c_float * 3) * NODES_HAND
        r = arr_t()
        l = arr_t()
        if init_pos_r:
            for i in range(NODES_HAND):
                for j in range(3):
                    r[i][j] = init_pos_r[i][j]
        if init_pos_l:
            for i in range(NODES_HAND):
                for j in range(3):
                    l[i][j] = init_pos_l[i][j]
        self._Initial.argtypes = [ctypes.c_int, arr_t, arr_t]
        # The vendor SDK owns process-global singleton state. Serialize its
        # Initial() calls as well as enabling the allocator workaround once.
        with _VENDOR_INITIAL_CALL_LOCK:
            _ensure_vendor_allocator_guard()
            self._Initial(world_space, r, l)

    def connect(self) -> int:
        return self._Connect()

    def get_frequency(self) -> Tuple[int, int]:
        """Read the current (right, left) glove frequency (Hz). Informational;
        Studio calls this right after Connect(). Returns (-1, -1) if the export
        is unavailable."""
        if self._GetFrequency is None:
            return (-1, -1)
        r = ctypes.c_int(-1)
        l = ctypes.c_int(-1)
        self._GetFrequency(ctypes.byref(r), ctypes.byref(l))
        return (r.value, l.value)

    def set_frequency(self, hz: int = 60) -> bool:
        """Set the glove streaming frequency via SDK SetFrequency(int) -> bool.

        mHand Studio calls SetFrequency(60) after Connect(); we mirror that.
        Returns the SDK's bool result (False if the export is unavailable)."""
        if self._SetFrequency is None:
            return False
        return bool(self._SetFrequency(int(hz)))

    def set_fingers_horizontal_dimension(self, enabled: bool = True) -> bool:
        """Enable four-finger abduction (lateral spread) output.

        This is mHand Studio's '手指张合' toggle = SetFingersHorizontalDimension.
        MUST be called AFTER connect(). Default is OFF -- with it off the SDK
        leaves the four finger-base quaternions (nodes 4/8/12/16) equal to the
        wrist quaternion (node 0), i.e. no spread. Call with True to turn it on.
        Returns the SDK bool (False if the export is unavailable).
        """
        if self._SetFingersHorizontalDimension is None:
            return False
        return bool(self._SetFingersHorizontalDimension(enabled))

    def disconnect(self) -> None:
        self._DisConnect()
