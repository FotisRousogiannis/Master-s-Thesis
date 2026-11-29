#!/usr/bin/env python3
"""Shapes for Gazebo's physics (docs/decisions/0033): the convex hull of each light mesh, meshes_collision/ → meshes_physics/.

    python3 scripts/physics_meshes.py

Physics looks at every triangle in every step (1000 a second): with the 200 000 of meshes_collision/ it ran at 2-4 % of
real time. A hull of some hundred triangles contains its link, so a contact may come a little early. Only numpy, scipy.
MoveIt keeps meshes_collision/.
"""

import numpy as np
from pathlib import Path

from scipy.spatial import ConvexHull

from from_fusion import STL, read_stl

PACKAGE = Path(__file__).resolve().parents[1]
GRID_MM = 6.0           # corners closer than this become one, rounded outwards
HEADER = b"convex hull, scripts/physics_meshes.py".ljust(80)


def hull(points: np.ndarray, grid: float) -> np.ndarray:
    """(k, 3, 3): triangles of a convex shape around all the points, facing outwards."""
    corners = points[ConvexHull(points).vertices]
    middle = (points.min(axis=0) + points.max(axis=0)) / 2
    away = corners - middle
    rounded = middle + np.sign(away) * np.ceil(np.abs(away) / grid) * grid
    rounded = np.unique(rounded, axis=0)
    shape = ConvexHull(rounded)
    # rounding a corner can pull a slanted face in a little: grow the shape until everything is inside again
    normal, offset = shape.equations[:, :3], shape.equations[:, 3]
    reach = np.max(normal @ (points - middle).T, axis=1) / -(normal @ middle + offset)
    rounded = middle + (rounded - middle) * max(1.0, float(reach.max()))
    triangles = rounded[shape.simplices]
    normals = np.cross(triangles[:, 1] - triangles[:, 0], triangles[:, 2] - triangles[:, 0])
    flip = np.einsum("ij,ij->i", normals, shape.equations[:, :3]) < 0
    triangles[flip] = triangles[flip][:, ::-1]
    return triangles


def main():
    target = PACKAGE / "meshes_physics"
    target.mkdir(exist_ok=True)
    for path in sorted((PACKAGE / "meshes_collision").glob("*.stl")):
        points = read_stl(path.read_bytes())["v"].reshape(-1, 3).astype(float)
        triangles = hull(points, GRID_MM)
        out = np.zeros(len(triangles), dtype=STL)
        normals = np.cross(triangles[:, 1] - triangles[:, 0], triangles[:, 2] - triangles[:, 0])
        out["n"], out["v"] = normals / np.linalg.norm(normals, axis=1, keepdims=True), triangles
        (target / path.name).write_bytes(HEADER + np.uint32(len(out)).tobytes() + out.tobytes())
        print(f"{path.name:26s} {len(points) // 3:6d} → {len(out):4d} triangles")


if __name__ == "__main__":
    main()
