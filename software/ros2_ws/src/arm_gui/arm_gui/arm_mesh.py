"""The real arm (Fusion export, ADR-0026) as a few thousand triangles, for the small 3D views of Arm Studio.

No Qt and no OpenGL (none of them is in the image): the URDF of arm_description gives the chain (origins,
axes) and the collision meshes, each mesh is simplified by vertex clustering (vertices in the same
CELL_M cube become one) and placed with the forward kinematics of the joint angles. ArmPreview draws the
triangles with QPainter. Enough to see a joint move, not for measurements.
"""

import copy
import math
import struct
import xml.etree.ElementTree as ET
from pathlib import Path

import numpy as np

CELL_M = 0.024           # clustering cube: ~200 000 triangles of the collision meshes → ~7 000
GRIPPER_CELL_M = 0.006   # the gripper's parts are a few cm: at CELL_M they would melt into one lump
PACKAGE = "arm_description"


def share_dir() -> Path | None:
    """arm_description: installed (ROS), else next to this package in the source tree (tests)."""
    try:
        from ament_index_python.packages import get_package_share_directory

        return Path(get_package_share_directory(PACKAGE))
    except Exception:  # no ROS, or not built
        pass
    for parent in Path(__file__).resolve().parents:
        candidate = parent / PACKAGE
        if (candidate / "urdf" / "arm_model.xacro").is_file():
            return candidate
        candidate = parent / "src" / PACKAGE
        if (candidate / "urdf" / "arm_model.xacro").is_file():
            return candidate
    return None


STL = np.dtype([("n", "<f4", 3), ("v", "<f4", (3, 3)), ("a", "<u2")])


def read_stl(path: Path) -> tuple[np.ndarray, np.ndarray]:
    """Binary STL → triangles (n, 3, 3) and their colours (n, 3) in 0…1 (the 15 bits of «COLOR=» files, red lowest)."""
    mesh = np.frombuffer(path.read_bytes(), dtype=STL, offset=84)
    bits = mesh["a"].astype(np.int64)
    return mesh["v"].astype(np.float64), np.stack([(bits >> shift & 31) / 31 for shift in (0, 5, 10)], axis=1)


def simplify(triangles: np.ndarray, cell: float = CELL_M) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Vertex clustering: (vertices (m, 3), faces (k, 3), the triangle each face comes from (k,)); triangles that
    collapse are dropped, and of those that coincide the largest stays (its colour is the one that shows)."""
    flat = triangles.reshape(-1, 3)
    keys = np.floor(flat / cell).astype(np.int64)
    _, inverse = np.unique(keys, axis=0, return_inverse=True)
    faces = inverse.reshape(-1, 3)
    counts = np.bincount(faces.reshape(-1))[:, None]
    sums = np.zeros((len(counts), 3))
    np.add.at(sums, faces.reshape(-1), flat)
    area = np.linalg.norm(np.cross(triangles[:, 1] - triangles[:, 0], triangles[:, 2] - triangles[:, 0]), axis=1)
    order = np.argsort(-area, kind="stable")
    f = faces[order]
    order = order[(f[:, 0] != f[:, 1]) & (f[:, 1] != f[:, 2]) & (f[:, 0] != f[:, 2])]
    _, first = np.unique(np.sort(faces[order], axis=1), axis=0, return_index=True)
    kept = order[np.sort(first)]
    return sums / counts, faces[kept], kept


def _rpy(r, p, y) -> np.ndarray:
    cr, sr, cp, sp, cy, sy = math.cos(r), math.sin(r), math.cos(p), math.sin(p), math.cos(y), math.sin(y)
    return np.array([[cy * cp, cy * sp * sr - sy * cr, cy * sp * cr + sy * sr],
                     [sy * cp, sy * sp * sr + cy * cr, sy * sp * cr - cy * sr],
                     [-sp, cp * sr, cp * cr]])


def _transform(origin) -> np.ndarray:
    t = np.eye(4)
    if origin is not None:
        xyz = [float(v) for v in origin.get("xyz", "0 0 0").split()]
        rpy = [float(v) for v in origin.get("rpy", "0 0 0").split()]
        t[:3, :3] = _rpy(*rpy)
        t[:3, 3] = xyz
    return t


def _rotation(axis, angle) -> np.ndarray:
    x, y, z = np.asarray(axis, dtype=float) / (np.linalg.norm(axis) or 1.0)
    c, s, C = math.cos(angle), math.sin(angle), 1 - math.cos(angle)
    t = np.eye(4)
    t[:3, :3] = [[c + x * x * C, x * y * C - z * s, x * z * C + y * s],
                 [y * x * C + z * s, c + y * y * C, y * z * C - x * s],
                 [z * x * C - y * s, z * y * C + x * s, c + z * z * C]]
    return t


class ArmModel:
    """links: {name: (vertices in the link frame (m, 3), faces (k, 3))}; joints: the tree of the URDF."""

    def __init__(self, share: Path | None = None, cell: float = CELL_M):
        share = share or share_dir()
        if share is None:
            raise FileNotFoundError(f"δεν βρέθηκε το πακέτο {PACKAGE}")
        root = ET.parse(share / "urdf" / "arm_model.xacro").getroot()
        self.links, self.joints, self.colours = {}, {}, {}      # colours: {link: (k, 3), one per face}
        for link in root.iter("link"):
            collision = next(link.iter("collision"), None)     # the base's is inside a condition (xacro)
            mesh = collision.find("geometry/mesh") if collision is not None else None
            if mesh is None:
                continue
            path = share / mesh.get("filename").replace("${collision_meshes}", "meshes_collision").split(
                f"package://{PACKAGE}/", 1)[-1]
            scale = float(mesh.get("scale", "1 1 1").split()[0])
            triangles, colours = read_stl(path)
            triangles = triangles * scale
            t = _transform(collision.find("origin"))
            triangles = triangles @ t[:3, :3].T + t[:3, 3]
            name = link.get("name")
            if name.startswith("finger"):
                cell_here = min(cell, GRIPPER_CELL_M)
            elif name == "gripper_base":                # still, and larger: between the two
                cell_here = min(cell, 2 * GRIPPER_CELL_M)
            else:
                cell_here = cell
            vertices, faces, kept = simplify(triangles, cell_here)
            self.links[name], self.colours[name] = (vertices, faces), colours[kept]
        for joint in root.iter("joint"):
            axis, mimic = joint.find("axis"), next(joint.iter("mimic"), None)
            self.joints[joint.get("name")] = {
                "parent": joint.find("parent").get("link"), "child": joint.find("child").get("link"),
                "origin": _transform(joint.find("origin")), "type": joint.get("type"),
                "axis": [float(v) for v in axis.get("xyz").split()] if axis is not None else [0, 0, 1],
                "mimic": (mimic.get("joint"), float(mimic.get("multiplier"))) if mimic is not None else None}
        self.child_joint = {j["child"]: name for name, j in self.joints.items()}

    def coarser(self, cell: float, gripper_cell: float):
        """The same arm with fewer triangles (drawn live while it is turned with the mouse)."""
        other = copy.copy(self)
        other.links, other.colours = {}, {}
        for name, (vertices, faces) in self.links.items():
            small = name.startswith("finger") or name == "gripper_base"
            v, f, kept = simplify(vertices[faces], gripper_cell if small else cell)
            other.links[name], other.colours[name] = (v, f), self.colours[name][kept]
        return other

    def moved_by(self, joint: str) -> set:
        """The links a joint moves: its child and everything after it (what turns when it turns)."""
        if joint not in self.joints:
            return set()
        stack = [j["child"] for n, j in self.joints.items() if n == joint or (j["mimic"] and j["mimic"][0] == joint)]
        links = set(stack)
        while stack:
            parent = stack.pop()
            for j in self.joints.values():
                if j["parent"] == parent:
                    links.add(j["child"])
                    stack.append(j["child"])
        return links

    def poses(self, angles: dict) -> dict:
        """{link: 4×4 transform in the base frame} for {joint: radians} (missing joints at 0)."""
        result, pending = {"base_link": np.eye(4)}, dict(self.joints)
        while pending:
            progressed = False
            for name, j in list(pending.items()):
                if j["parent"] in result:
                    t = result[j["parent"]] @ j["origin"]
                    if j["type"] != "fixed":
                        source, factor = j["mimic"] or (name, 1.0)
                        t = t @ _rotation(j["axis"], factor * angles.get(source, 0.0))
                    result[j["child"]] = t
                    del pending[name]
                    progressed = True
            if not progressed:
                break
        return result

    def joint_axis(self, joint: str, angles: dict):
        """Where a joint is and its axis, in the base frame: (point (3,), unit axis (3,)), or None."""
        j = self.joints.get(joint)
        if j is None:
            return None
        frame = self.poses(angles)[j["parent"]] @ j["origin"]
        axis = frame[:3, :3] @ np.asarray(j["axis"], dtype=float)
        return frame[:3, 3], axis / (np.linalg.norm(axis) or 1.0)

    def triangles(self, angles: dict) -> tuple[np.ndarray, list]:
        """All triangles in the base frame (n, 3, 3), and the link of each (for colours)."""
        poses = self.poses(angles)
        parts, owners = [], []
        for name, (vertices, faces) in self.links.items():
            if name not in poses:
                continue
            t = poses[name]
            world = vertices @ t[:3, :3].T + t[:3, 3]
            parts.append(world[faces])
            owners += [name] * len(faces)
        return (np.concatenate(parts) if parts else np.zeros((0, 3, 3))), owners

    @property
    def triangle_count(self) -> int:
        return sum(len(f) for _v, f in self.links.values())
