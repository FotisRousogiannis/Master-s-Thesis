"""The full Fusion meshes for the OpenGL view (docs/decisions/0031): no Qt, numpy only, so a thread can load them.

2.3 million triangles (LINK-2 alone 1.5 million: threads of screws and the like). Vertices in the same CELL_M cube
become one and triangles that collapse are dropped; what stays keeps the normal and the colour of the original triangle,
so round parts stay round. Done once and kept on disk (it takes some seconds).
"""

import hashlib
import os
from pathlib import Path

import numpy as np

from .arm_mesh import PACKAGE, STL, _transform, share_dir

CELL_M = 0.0008
VERSION = 2              # of the cache's contents
VERTEX = np.dtype([("v", "<f4", 3), ("n", "<f4", 3), ("c", "u1", 4)])


def cache_file() -> Path:
    base = os.environ.get("ARM_DATA_DIR")
    return (Path(base) if base else Path.home() / ".cache" / "arm_studio") / "arm_detail.npz"


def reduce(triangles: np.ndarray, cell: float) -> tuple[np.ndarray, np.ndarray]:
    """(triangles that survive (k, 3, 3), their indices): vertices moved to the mean of their cube."""
    flat = triangles.reshape(-1, 3)
    cubes = np.floor((flat - flat.min(axis=0)) / cell).astype(np.int64)
    span = cubes.max(axis=0) + 1
    keys = (cubes[:, 0] * span[1] + cubes[:, 1]) * span[2] + cubes[:, 2]
    _, inverse = np.unique(keys, return_inverse=True)
    inverse = inverse.reshape(-1)
    counts = np.bincount(inverse)
    centres = np.stack([np.bincount(inverse, flat[:, k]) / counts for k in range(3)], axis=1)
    faces = inverse.reshape(-1, 3)
    kept = np.flatnonzero((faces[:, 0] != faces[:, 1]) & (faces[:, 1] != faces[:, 2]) & (faces[:, 0] != faces[:, 2]))
    return centres[faces[kept]], kept


def build(root, share: Path, cell: float = CELL_M) -> dict:
    """{link: VERTEX array (3 per triangle), in the link frame}."""
    result = {}
    for link in root.iter("link"):
        visual = link.find("visual")
        mesh = visual.find("geometry/mesh") if visual is not None else None
        if mesh is None:
            continue
        path = share / mesh.get("filename").split(f"package://{PACKAGE}/", 1)[-1]
        stl = np.frombuffer(path.read_bytes(), dtype=STL, offset=84)
        t = _transform(visual.find("origin"))
        scale = float(mesh.get("scale", "1 1 1").split()[0])
        points = (stl["v"].reshape(-1, 3).astype(np.float64) * scale) @ t[:3, :3].T + t[:3, 3]
        triangles = points.reshape(-1, 3, 3)
        normals = np.cross(triangles[:, 1] - triangles[:, 0], triangles[:, 2] - triangles[:, 0])
        normals /= np.linalg.norm(normals, axis=1, keepdims=True) + 1e-18
        small, kept = reduce(triangles, cell)
        out = np.zeros(len(kept) * 3, dtype=VERTEX)
        out["v"] = small.reshape(-1, 3)
        out["n"] = np.repeat(normals[kept], 3, axis=0)
        bits = stl["a"][kept].astype(np.int64)
        rgb = np.stack([(bits >> shift & 31) / 31 for shift in (0, 5, 10)], axis=1)
        out["c"][:, :3] = np.repeat((255 * (0.10 + 0.90 * rgb)).astype(np.uint8), 3, axis=0)   # black stays visible
        out["c"][:, 3] = 255
        result[link.get("name")] = out
    return result


def load() -> dict:
    """The meshes, from the cache if it is of these files; {} if there are none (not built)."""
    import xml.etree.ElementTree as ET

    share = share_dir()
    if share is None or not (share / "meshes").is_dir():
        return {}
    xacro = share / "urdf" / "arm_model.xacro"
    print_ = hashlib.sha256(f"{VERSION} {CELL_M}".encode() + xacro.read_bytes())
    for path in sorted((share / "meshes").glob("*.stl")):
        stat = path.stat()
        print_.update(f"{path.name} {stat.st_size} {int(stat.st_mtime)}".encode())
    key, cache = print_.hexdigest(), cache_file()
    try:
        with np.load(cache) as saved:
            if str(saved["key"]) == key:
                return {n: saved[n].view(VERTEX).reshape(-1) for n in saved.files if n != "key"}
    except Exception:                       # no cache yet, or a broken one: made again
        pass
    meshes = build(ET.parse(xacro).getroot(), share)
    try:
        cache.parent.mkdir(parents=True, exist_ok=True)
        part = cache.with_suffix(".part.npz")
        np.savez(part, key=key, **{n: v.view(np.uint8) for n, v in meshes.items()})
        part.replace(cache)
    except OSError:                         # a full or read-only disk: only slower next time
        pass
    return meshes
