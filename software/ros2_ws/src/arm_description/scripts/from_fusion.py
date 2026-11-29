#!/usr/bin/env python3
"""Fusion 360 URDF export → urdf/arm_model.xacro (docs/decisions/0026).

    python3 scripts/from_fusion.py ../../../cad_export/fusion_urdf/URDF.urdf

Fusion names its links/joints after the components («LINK-1-1», «BASE-v7_Revolute-5») and exports the gripper
as it is drawn: four-bar linkages, i.e. closed loops, which URDF (a tree) cannot hold. This script:
  * renames to the names the rest of the system uses (base_link, link_1…link_6, joint_1…joint_6),
  * keeps the arm chain as exported (zero = the exported, vertical pose; axes and limits from Fusion),
  * writes the gripper as a tree: one real joint, «gripper» (the lower shaft of finger 1, where the encoder is;
    0 = the exported, almost closed pose, + = open), the rest mimic it; the joints that close the loops are only
    checked (check_gripper).,
  * gives the links the density of PLA+ (Fusion exports 1000 kg/m³ for everything) and the main colour of their mesh,
  * replaces Fusion's placeholder effort/velocity (1e6) with the arm's real velocity limit,
  * draws the full meshes (package://arm_description/meshes/, extracted from the export zip by CMake) and checks
    collisions with the light ones (package://arm_description/meshes_collision/, scripts/simplify_meshes.py).

Run it again after every new export; never edit arm_model.xacro by hand.
"""

import math
import sys
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

import numpy as np

LINKS = {"BASE-v7": "base_link", "LINK-1-1": "link_1", "LINK-2-1": "link_2", "LINK-3": "link_3",
         "LINK-4": "link_4", "LINK-5": "link_5", "LINK-6": "link_6", "GRIPPER-BASE": "gripper_base"}
ARM = {"BASE-v7_Revolute-5": "joint_1", "LINK-1-1_Revolute-1": "joint_2", "LINK-2-1_Revolute-16": "joint_3",
       "LINK-3_Revolute-3": "joint_4", "LINK-4_Revolute-4": "joint_5", "LINK-5_Revolute-6": "joint_6"}
FLANGE_TO_GRIPPER = "LINK-6_Rigid-7"
DRIVE = {f"joint_{i}": "base" if i <= 3 else "wrist" for i in range(1, 7)}    # properties of arm.urdf.xacro
EPS = 1e-9
EXPORT_DENSITY = 1000.0   # kg/m³: what Fusion exported for every part (mass / volume of the mesh, 2026-11-28)
PLA_PLUS_DENSITY = 1240.0  # kg/m³, typical value; as if printed solid (the infill is not known), without servos
MATERIAL = PLA_PLUS_DENSITY / EXPORT_DENSITY
# The gripper: (joint, Fusion's joint, parent, child, multiplier of «gripper»). All axes are parallel and each finger
# is a parallelogram (two equal shafts), so a finger turns back by what its shaft turned: it only translates.
GRIPPER = [("gripper", "GRIPPER-BASE_Revolute-8", "GRIPPER-BASE", "FINGER-1-SHAFT-DOWN", 1),
           ("gripper_finger_1_shaft_up", "GRIPPER-BASE_Revolute-11", "GRIPPER-BASE", "FINGER-1-SHAFT-UP", 1),
           ("gripper_finger_1", "FINGER-1_Revolute-9", "FINGER-1-SHAFT-DOWN", "FINGER-1", -1),
           ("gripper_finger_2_shaft_down", "GRIPPER-BASE_Revolute-15", "GRIPPER-BASE", "FINGER-2-SHAFT-DOWN", -1),
           ("gripper_finger_2_shaft_up", "GRIPPER-BASE_Revolute-12", "GRIPPER-BASE", "FINGER-2-SHAFT-UP", -1),
           ("gripper_finger_2", "FINGER-2-SHAFT-DOWN_Revolute-14", "FINGER-2-SHAFT-DOWN", "FINGER-2", 1)]
GRIPPER_MAX_DEG = 70.0    # Fusion allows 80, but past ~78 the fingers close again (dead point); Fotis, 2026-11-28
GRIPPER_MARGIN = 0.01     # rad, around the limits: MoveIt refuses to start from -0.0000001, and a measurement is never 0
STL = np.dtype([("n", "<f4", 3), ("v", "<f4", (3, 3)), ("a", "<u2")])


def name_of(fusion: str) -> str:
    return LINKS.get(fusion, fusion.lower().replace("-", "_"))


def clean(value: float) -> float:
    value = 0.0 if abs(value) < EPS else value
    return round(value, 9) + 0.0


def numbers(values) -> str:
    return " ".join(f"{clean(v):.9g}" for v in values)


def rotation(r, p, y):
    cr, sr, cp, sp, cy, sy = math.cos(r), math.sin(r), math.cos(p), math.sin(p), math.cos(y), math.sin(y)
    return np.array([[cy * cp, cy * sp * sr - sy * cr, cy * sp * cr + sy * sr],
                     [sy * cp, sy * sp * sr + cy * cr, sy * sp * cr - cy * sr],
                     [-sp, cp * sr, cp * cr]])


def rpy_of(m) -> tuple:
    if abs(m[2, 0]) < 1 - 1e-12:
        p = -math.asin(m[2, 0])
        return math.atan2(m[2, 1], m[2, 2]), p, math.atan2(m[1, 0], m[0, 0])
    p = math.copysign(math.pi / 2, -m[2, 0])             # gimbal lock: roll and yaw share one axis
    return 0.0, p, math.atan2(-m[0, 1], m[1, 1])


def transform(origin) -> np.ndarray:
    t = np.eye(4)
    t[:3, :3] = rotation(*[float(v) for v in origin.get("rpy").split()])
    t[:3, 3] = [float(v) for v in origin.get("xyz").split()]
    return t


def origin_xml(t) -> str:
    return f'<origin xyz="{numbers(t[:3, 3])}" rpy="{numbers(rpy_of(t[:3, :3]))}"/>'


def read_stl(data: bytes) -> np.ndarray:
    return np.frombuffer(data, dtype=STL, offset=84)


def rgb(attribute: int) -> tuple:
    """The colour of an STL triangle (15 bits, red lowest: the «COLOR=» kind that Fusion writes), 0…1."""
    return tuple((int(attribute) >> shift & 31) / 31 for shift in (0, 5, 10))


def main_colour(data: bytes) -> tuple:
    """The colour that covers most of a mesh: RViz gets one per link."""
    mesh = read_stl(data)
    v = mesh["v"].astype(float)
    area = np.linalg.norm(np.cross(v[:, 1] - v[:, 0], v[:, 2] - v[:, 0]), axis=1)
    values, index = np.unique(mesh["a"], return_inverse=True)
    return rgb(values[np.argmax(np.bincount(index, area))])


def link_xml(link, offset, colour) -> str:
    """offset: the exported link frame in the frame it gets here (identity, except for the gripper's parts)."""
    name = name_of(link.get("name"))
    out = [f'  <link name="{name}">']
    inertial = link.find("inertial")
    if inertial is not None:
        i = inertial.find("inertia")
        out += ["    <inertial>", f"      {origin_xml(offset @ transform(inertial.find('origin')))}",
                f'      <mass value="{clean(MATERIAL * float(inertial.find("mass").get("value"))):.9g}"/>',
                "      <inertia " + " ".join(f'{k}="{clean(MATERIAL * float(i.get(k))):.9g}"'
                                             for k in ("ixx", "ixy", "ixz", "iyy", "iyz", "izz")) + "/>",
                "    </inertial>"]
    for kind in ("visual", "collision"):
        element = link.find(kind)
        if element is None:
            continue
        mesh = element.find("geometry/mesh")
        file = Path(mesh.get("filename")).name
        folder = "meshes" if kind == "visual" else "${collision_meshes}"   # drawn in full, checked light (arm.urdf.xacro)
        if name == "base_link" and kind == "collision":        # bolted to the ground: no contacts in the physics
            out.append("    <xacro:unless value=\"${physics}\">")
        out += [f"    <{kind}>", f"      {origin_xml(offset @ transform(element.find('origin')))}",
                f'      <geometry><mesh filename="package://arm_description/{folder}/{file}" '
                f'scale="{mesh.get("scale", "1 1 1")}"/></geometry>']
        if kind == "visual":
            out.append(f'      <material name="{name}_colour"><color rgba="{numbers(np.round(colour, 3))} 1"/></material>')
        out.append(f"    </{kind}>")
        if name == "base_link" and kind == "collision":
            out.append("    </xacro:unless>")
    out.append("  </link>")
    return "\n".join(out)


def arm_joint_xml(joint) -> str:
    axis = np.array([float(v) for v in joint.find("axis").get("xyz").split()])
    axis = axis / np.linalg.norm(axis)
    limit = joint.find("limit")
    drive = DRIVE[ARM[joint.get("name")]]
    return "\n".join([
        f'  <joint name="{ARM[joint.get("name")]}" type="revolute">',
        f'    <parent link="{name_of(joint.find("parent").get("link"))}"/>',
        f'    <child link="{name_of(joint.find("child").get("link"))}"/>',
        f"    {origin_xml(transform(joint.find('origin')))}",
        f'    <axis xyz="{numbers(np.round(axis, 9))}"/>',
        f'    <limit lower="{clean(float(limit.get("lower"))):.9g}" upper="{clean(float(limit.get("upper"))):.9g}" '
        f'effort="${{{drive}_effort}}" velocity="${{{drive}_velocity}}"/>',
        '    <dynamics damping="${joint_damping}" friction="${joint_friction}"/>',
        "  </joint>"])


def fixed_xml(name, parent, child, t) -> str:
    return "\n".join([f'  <joint name="{name}" type="fixed">', f'    <parent link="{parent}"/>',
                      f'    <child link="{child}"/>', f"    {origin_xml(t)}", "  </joint>"])


def gripper_poses(robot) -> dict:
    """{part: 4×4 pose in GRIPPER-BASE} at the exported pose.

    The STL files of the gripper share one coordinate frame, so each part is where its mesh lands on the mesh of
    GRIPPER-BASE: pose = visual(base) · visual(part)⁻¹. A chain of the exported joints does not work: a part with
    two parents has one frame, and only one of its two joints can be there. The joints' positions are right."""
    visual = {link.get("name"): transform(link.find("visual/origin")) for link in robot.findall("link")}
    base = visual["GRIPPER-BASE"]
    return {name: base @ np.linalg.inv(v) for name, v in visual.items() if name not in LINKS or name == "GRIPPER-BASE"}


def gripper_pivots(by_name, poses) -> dict:
    """{Fusion joint: (point, axis) in GRIPPER-BASE}: each joint placed through its parent's pose."""
    result = {}
    for name, j in by_name.items():
        parent = j.find("parent").get("link")
        if name not in ARM and name != FLANGE_TO_GRIPPER and parent in poses:
            t = poses[parent] @ transform(j.find("origin"))
            axis = t[:3, :3] @ [float(v) for v in j.find("axis").get("xyz").split()]
            result[name] = t[:3, 3], axis / np.linalg.norm(axis)
    return result


def check_gripper(pivots):
    """The two fingers are parallelograms: the shafts of a finger are equal and parallel (in y, z)."""
    def shaft(base, finger):
        return (pivots[finger][0] - pivots[base][0])[1:]
    pairs = [(shaft("GRIPPER-BASE_Revolute-8", "FINGER-1_Revolute-9"),
              shaft("GRIPPER-BASE_Revolute-11", "FINGER-1_Revolute-10")),
             (shaft("GRIPPER-BASE_Revolute-15", "FINGER-2-SHAFT-DOWN_Revolute-14"),
              shaft("GRIPPER-BASE_Revolute-12", "FINGER-2_Revolute-13"))]
    for down, up in pairs:
        if np.linalg.norm(down - up) > 1e-4:
            raise SystemExit(f"the gripper is not a parallelogram any more: {down} and {up} (see GRIPPER)")
    if any(abs(abs(axis[0]) - 1) > 1e-6 for _p, axis in pivots.values()):
        raise SystemExit("the axes of the gripper are not all along x")


def gripper_joint_xml(name, parent, child, origin, axis, travel, multiplier) -> str:
    lower, upper = (0.0, travel) if multiplier > 0 else (-travel, 0.0)
    lower, upper = lower - GRIPPER_MARGIN, upper + GRIPPER_MARGIN
    t = np.eye(4)
    t[:3, 3] = origin
    out = [f'  <joint name="{name}" type="revolute">', f'    <parent link="{name_of(parent)}"/>',
           f'    <child link="{name_of(child)}"/>', f"    {origin_xml(t)}", f'    <axis xyz="{numbers(np.round(axis, 9))}"/>',
           f'    <limit lower="{clean(lower):.9g}" upper="{clean(upper):.9g}" effort="${{gripper_effort}}" velocity="${{gripper_velocity}}"/>']
    if name != "gripper":
        out.append(f'    <mimic joint="gripper" multiplier="{multiplier}" offset="0"/>')
    return "\n".join([*out, '    <dynamics damping="${gripper_damping}" friction="${gripper_friction}"/>', "  </joint>"])


def convert(source: Path) -> str:
    robot = ET.parse(source).getroot()
    joints = robot.findall("joint")
    by_name = {j.get("name"): j for j in joints}
    missing = [n for n in [*ARM, FLANGE_TO_GRIPPER] if n not in by_name]
    if missing:
        raise SystemExit(f"not in the export: {missing} (names changed in Fusion? update ARM in this script)")
    poses = gripper_poses(robot)
    pivots = gripper_pivots(by_name, poses)
    check_gripper(pivots)
    _, first_axis = pivots[GRIPPER[0][1]]
    exported = -float(by_name[GRIPPER[0][1]].find("limit").get("lower"))    # Fusion opens it towards minus
    travel = min(exported, math.radians(GRIPPER_MAX_DEG))
    frames = {"GRIPPER-BASE": np.zeros(3)}                                  # the new frames: at the pivots, not turned
    for _name, fusion, _parent, child, _m in GRIPPER:
        frames[child] = pivots[fusion][0]
    offsets = {}
    for _name, _fusion, _parent, child, _m in GRIPPER:
        offsets[child] = poses[child].copy()
        offsets[child][:3, 3] -= frames[child]
    with zipfile.ZipFile(source.parent / "URDF.zip") as meshes:
        colours = {link.get("name"): main_colour(meshes.read("URDF/" + link.find("visual/geometry/mesh").get("filename")))
                   for link in robot.findall("link")}

    out = ['<?xml version="1.0"?>',
           f"<!-- GENERATED by scripts/from_fusion.py from {source.name}: do not edit (docs/decisions/0026). -->",
           '<robot xmlns:xacro="http://www.ros.org/wiki/xacro">',
           '<xacro:macro name="arm_model">']
    out += [link_xml(link, offsets.get(link.get("name"), np.eye(4)), colours[link.get("name")])
            for link in robot.findall("link")]
    out += [arm_joint_xml(by_name[n]) for n in ARM]
    out.append(fixed_xml("link_6_to_gripper", "link_6", "gripper_base",
                         transform(by_name[FLANGE_TO_GRIPPER].find("origin"))))
    for name, _fusion, parent, child, multiplier in GRIPPER:
        out.append(gripper_joint_xml(name, parent, child, frames[child] - frames[parent], -first_axis, travel, multiplier))
    out += ["</xacro:macro>", "</robot>", ""]
    return "\n".join(out)


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 1:
        raise SystemExit(__doc__)
    target = Path(__file__).resolve().parents[1] / "urdf" / "arm_model.xacro"
    target.write_text(convert(Path(argv[0])), encoding="utf-8")
    print(f"written {target}")


if __name__ == "__main__":
    main()
