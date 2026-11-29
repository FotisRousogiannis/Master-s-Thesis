#!/usr/bin/env python3
"""Colours of the Fusion export on the light meshes, and the parts a new export added (docs/decisions/0026).

    python3 scripts/update_collision.py <folder of Fusion's STL>

Needs only numpy and scipy. For each mesh of meshes_collision/:
  * surface of the new export further than TOLERANCE_MM from the light mesh is added as convex hulls, one per connected
    piece (always on the safe side: material that was removed stays). After a large redesign run simplify_meshes.py,
  * every triangle takes the colour of the nearest triangle of the full mesh (Arm Studio draws these meshes).
Run it again after simplify_meshes.py, which does not keep the colours.
"""

import sys
from pathlib import Path

import numpy as np
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import connected_components
from scipy.spatial import ConvexHull, cKDTree

from from_fusion import STL, read_stl

TARGET = Path(__file__).resolve().parents[1] / "meshes_collision"
TOLERANCE_MM = 5.0      # the light meshes are within this of the full ones (HULL_MM of simplify_meshes.py)
HEADER = b"STLB ARM COLOR=\xa0\xa0\xa0\xff".ljust(80)


def surface_points(triangles, step) -> np.ndarray:
    """Points on the triangles, at most about `step` apart."""
    out = [triangles.reshape(-1, 3)]
    edge = np.linalg.norm(triangles - np.roll(triangles, 1, axis=1), axis=2).max(axis=1)
    for level in np.unique(n := np.minimum(np.ceil(edge / step).astype(int), 60)):
        if level > 1:
            t = triangles[n == level]
            grid = np.array([(i, j, level - i - j) for i in range(level + 1) for j in range(level + 1 - i)]) / level
            out.append(np.einsum("gk,nkd->ngd", grid, t).reshape(-1, 3))
    return np.concatenate(out)


def added_hulls(full, light) -> list:
    """Convex hulls of the pieces of `full` whose bounding box sticks out of the light mesh."""
    distance, _ = cKDTree(surface_points(light, 2.0)).query(full.reshape(-1, 3))
    inside = (full >= light.min((0, 1)) - 1.0).all((1, 2)) & (full <= light.max((0, 1)) + 1.0).all((1, 2))
    far = full[(distance.reshape(-1, 3).max(axis=1) > TOLERANCE_MM) & ~inside]
    if not len(far):
        return []
    _, index = np.unique(np.round(far.reshape(-1, 3), 3), axis=0, return_inverse=True)
    f = index.reshape(-1, 3)
    n = f.max() + 1
    links = coo_matrix((np.ones(2 * len(f)), (np.r_[f[:, 0], f[:, 1]], np.r_[f[:, 1], f[:, 2]])), shape=(n, n))
    count, label = connected_components(links, directed=False)
    hulls = []
    for piece in range(count):
        points = far[label[f[:, 0]] == piece].reshape(-1, 3)
        if np.ptp(points, axis=0).min() > 0.5:
            # vertices on a 1 mm grid, always rounded outwards: a threaded or round part keeps few faces
            middle = points.mean(axis=0)
            points = np.unique(np.where(points > middle, np.ceil(points), np.floor(points)), axis=0)
            hull = ConvexHull(points)
            triangles = points[hull.simplices]
            normal = np.cross(triangles[:, 1] - triangles[:, 0], triangles[:, 2] - triangles[:, 0])
            flip = np.einsum("ij,ij->i", normal, hull.equations[:, :3]) < 0
            triangles[flip] = triangles[flip][:, ::-1]
            hulls.append(triangles)
    return hulls


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 1:
        raise SystemExit(__doc__)
    for path in sorted(TARGET.glob("*.stl")):
        full, light = read_stl((Path(argv[0]) / path.name).read_bytes()), read_stl(path.read_bytes())["v"].astype(float)
        triangles = full["v"].astype(float)
        hulls = added_hulls(triangles, light)
        light = np.concatenate([light, *hulls])
        _, nearest = cKDTree(triangles.mean(axis=1)).query(light.mean(axis=1))
        out = np.zeros(len(light), dtype=STL)
        normal = np.cross(light[:, 1] - light[:, 0], light[:, 2] - light[:, 0])
        out["n"] = normal / (np.linalg.norm(normal, axis=1, keepdims=True) + 1e-12)
        out["v"], out["a"] = light, full["a"][nearest]
        path.write_bytes(HEADER + np.uint32(len(out)).tobytes() + out.tobytes())
        print(f"{path.name:26s} {len(out):6d} faces, {len(hulls)} hulls added ({sum(map(len, hulls))} faces)")


if __name__ == "__main__":
    main()
