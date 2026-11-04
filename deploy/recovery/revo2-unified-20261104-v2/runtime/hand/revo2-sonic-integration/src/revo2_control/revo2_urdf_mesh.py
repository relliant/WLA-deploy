"""Mesh and visual-origin helpers for the Revo2 URDF assets."""
from __future__ import annotations

import os
import struct
import xml.etree.ElementTree as ET
from typing import Dict, Optional, Tuple

import numpy as np

from .revo2_urdf_parser import LinkVisual, _parse_vec3, rpy_to_matrix


def load_binary_stl(path: str) -> Tuple[np.ndarray, np.ndarray]:
    """Parse a binary STL file into vertices and triangle faces."""
    with open(path, "rb") as f:
        data = f.read()
    if len(data) < 84:
        raise ValueError(f"{path}: too small to be a binary STL ({len(data)} bytes)")
    n_tri = struct.unpack_from("<I", data, 80)[0]
    expected = 84 + 50 * n_tri
    if len(data) != expected:
        raise ValueError(
            f"{path}: not a binary STL (size {len(data)} != header-implied "
            f"{expected} for {n_tri} tris). ASCII STL is not supported.")
    if n_tri == 0:
        return (np.zeros((0, 3), dtype=np.float32),
                np.zeros((0, 3), dtype=np.int64))

    rec = np.dtype([
        ("normal", "<f4", (3,)),
        ("verts", "<f4", (9,)),
        ("attr", "<u2"),
    ])
    arr = np.frombuffer(data, dtype=rec, count=n_tri, offset=84)
    vertices = arr["verts"].reshape(-1, 3).astype(np.float32, copy=True)
    faces = np.arange(3 * n_tri, dtype=np.int64).reshape(-1, 3)
    return vertices, faces


def _urdf_root_dir(urdf_path: str) -> str:
    """The ``revo2_description`` dir that ``package://revo2_description`` maps to."""
    urdf_dir = os.path.dirname(os.path.abspath(urdf_path))
    return os.path.dirname(urdf_dir)


def _resolve_mesh(filename: str, package_root: str) -> str:
    """Resolve a ``package://revo2_description/...`` mesh filename."""
    prefix = "package://revo2_description/"
    if filename.startswith(prefix):
        rel = filename[len(prefix):]
        return os.path.join(package_root, rel)
    if filename.startswith("package://"):
        rel = filename.split("/", 3)[-1]
        return os.path.join(package_root, rel)
    return filename


def _pick_visual(visual_elems) -> Optional[ET.Element]:
    """Choose the preferred mesh visual for a link."""
    with_mesh = []
    for visual in visual_elems:
        mesh = visual.find("geometry/mesh")
        if mesh is not None and mesh.get("filename"):
            with_mesh.append((visual, mesh.get("filename")))
    if not with_mesh:
        return None
    for visual, filename in with_mesh:
        if "_visual_" in os.path.basename(filename):
            return visual
    return with_mesh[0][0]


def parse_link_visuals(urdf_path: str) -> Dict[str, LinkVisual]:
    """Return each link's preferred mesh path and visual origin."""
    package_root = _urdf_root_dir(urdf_path)
    root_xml = ET.parse(urdf_path).getroot()
    out: Dict[str, LinkVisual] = {}
    for link in root_xml.findall("link"):
        name = link.get("name")
        if name is None:
            continue
        visuals = link.findall("visual")
        if not visuals:
            continue
        chosen = _pick_visual(visuals)
        if chosen is None:
            continue
        mesh = chosen.find("geometry/mesh")
        mesh_path = _resolve_mesh(mesh.get("filename"), package_root)
        origin = chosen.find("origin")
        xyz = _parse_vec3(origin.get("xyz", "0 0 0")) if origin is not None \
            else np.zeros(3)
        rpy = _parse_vec3(origin.get("rpy", "0 0 0")) if origin is not None \
            else np.zeros(3)
        out[name] = LinkVisual(
            link=name,
            mesh_path=mesh_path,
            origin_xyz=xyz,
            origin_rpy=rpy,
            origin_rot=rpy_to_matrix(*rpy),
        )
    return out


_REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
_DEFAULT_URDF_DIR = os.path.join(
    _REPO_ROOT, "third_party", "revo2_urdf_assets", "revo2_description", "urdf"
)


def default_urdf_path(side: str = "right") -> str:
    """Absolute path to the captured ``revo2_<side>_hand.urdf``."""
    return os.path.join(_DEFAULT_URDF_DIR, f"revo2_{side}_hand.urdf")


def revo2_link_meshes(side: str = "right",
                      urdf_path: Optional[str] = None
                      ) -> Dict[str, LinkVisual]:
    """Convenience wrapper around :func:`parse_link_visuals`."""
    if urdf_path is None:
        urdf_path = default_urdf_path(side)
    return parse_link_visuals(urdf_path)
