"""Virdyn/mHand glove UDP frame parsing — spec-driven, no network in this module.

The exact mHand Studio UDP packet layout is not yet documented. Rather than guess
one layout, the decoder is parameterized by a FrameSpec (offsets / float format /
quaternion component order / bone stride). Once we capture real packets (see
examples/glove_sniff.py) we fill in the true FrameSpec and the decoder — already
unit-tested — produces quaternions without further code changes.

Network receive lives in receive_frames(); pure decode lives in
parse_quaternion_frame() so the decode logic is testable without a socket.
"""
from __future__ import annotations

import struct
from dataclasses import dataclass
from typing import Callable, Iterator, List, Optional, Tuple

Quat = Tuple[float, float, float, float]

_VALID_ORDERS = {"wxyz", "xyzw"}


class FrameParseError(ValueError):
    """Raised when a payload is too short or otherwise inconsistent with the spec."""


@dataclass
class FrameSpec:
    """Describes how to extract per-bone quaternions from a UDP payload.

    num_bones:    number of bone quaternions in the frame
    quat_offset:  byte offset of the FIRST bone's quaternion
    bone_stride:  bytes between consecutive bones
    float_fmt:    struct format for one float ("<f" LE float32, ">f" BE, "<d" ...)
    quat_order:   "wxyz" or "xyzw" — component order as laid out in the bytes
    first_bone_offset: byte offset where bone records begin (for length checks)
    """
    num_bones: int
    quat_offset: int
    bone_stride: int
    float_fmt: str = "<f"
    quat_order: str = "wxyz"
    first_bone_offset: int = 0

    def __post_init__(self):
        if self.quat_order not in _VALID_ORDERS:
            raise ValueError(f"quat_order must be one of {_VALID_ORDERS}, got {self.quat_order!r}")

    @property
    def float_size(self) -> int:
        return struct.calcsize(self.float_fmt)

    def min_length(self) -> int:
        # last bone's quaternion must fully fit
        last_quat_start = self.quat_offset + (self.num_bones - 1) * self.bone_stride
        return last_quat_start + 4 * self.float_size


def _to_wxyz(vals: Tuple[float, float, float, float], order: str) -> Quat:
    if order == "wxyz":
        return (vals[0], vals[1], vals[2], vals[3])
    # xyzw -> wxyz
    return (vals[3], vals[0], vals[1], vals[2])


def parse_quaternion_frame(payload: bytes, spec: FrameSpec) -> List[Quat]:
    """Decode a UDP payload into a list of per-bone quaternions (w, x, y, z)."""
    if len(payload) < spec.min_length():
        raise FrameParseError(
            f"payload too short: {len(payload)} bytes < required {spec.min_length()}"
        )
    fs = spec.float_size
    quats: List[Quat] = []
    for b in range(spec.num_bones):
        base = spec.quat_offset + b * spec.bone_stride
        vals = tuple(
            struct.unpack_from(spec.float_fmt, payload, base + i * fs)[0]
            for i in range(4)
        )
        quats.append(_to_wxyz(vals, spec.quat_order))
    return quats


def receive_frames(bind_host: str = "0.0.0.0", port: int = 5001,
                   bufsize: int = 65535, timeout: Optional[float] = None
                   ) -> Iterator[bytes]:
    """Yield raw UDP payloads from a bound socket. Network side, not unit-tested.

    Caller decides how to parse each payload (parse_quaternion_frame or a sniffer).
    """
    import socket
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind((bind_host, port))
    if timeout is not None:
        sock.settimeout(timeout)
    try:
        while True:
            data, _addr = sock.recvfrom(bufsize)
            yield data
    finally:
        sock.close()


def _from_wxyz(q: Quat, order: str) -> Tuple[float, float, float, float]:
    w, x, y, z = q
    if order == "wxyz":
        return (w, x, y, z)
    return (x, y, z, w)  # wxyz -> xyzw


def encode_quaternion_frame(quats, spec: FrameSpec) -> bytes:
    """Inverse of parse_quaternion_frame: build a payload from per-bone quaternions.

    Used by the glove simulator and by round-trip tests. Bytes not covered by a
    bone quaternion (headers / position fields / padding) are zero-filled.
    """
    if len(quats) != spec.num_bones:
        raise ValueError(f"expected {spec.num_bones} quats, got {len(quats)}")
    buf = bytearray(spec.min_length())
    fs = spec.float_size
    for b, q in enumerate(quats):
        base = spec.quat_offset + b * spec.bone_stride
        for i, val in enumerate(_from_wxyz(q, spec.quat_order)):
            struct.pack_into(spec.float_fmt, buf, base + i * fs, val)
    return bytes(buf)
