"""Structural checks on the arm model: it must expand, form a single tree and be physically valid."""

import xml.etree.ElementTree as ET
from pathlib import Path

import pytest
import xacro

XACRO_FILE = Path(__file__).resolve().parents[1] / "urdf" / "arm.urdf.xacro"
ARM_JOINTS = [f"joint_{i}" for i in range(1, 7)]


@pytest.fixture(scope="module")
def robot():
    return ET.fromstring(xacro.process_file(str(XACRO_FILE)).toxml())


def test_has_six_revolute_arm_joints(robot):
    revolute = [j.get("name") for j in robot.findall("joint") if j.get("type") == "revolute" and j.find("mimic") is None]
    assert revolute == [*ARM_JOINTS, "gripper"]
    mimic = {j.get("name"): j.find("mimic").attrib for j in robot.findall("joint") if j.find("mimic") is not None}
    assert len(mimic) == 5 and {m["joint"] for m in mimic.values()} == {"gripper"}


def test_gripper_stops_before_its_dead_point(robot):
    """The rest of the linkage follows the same range, mirrored where it turns the other way."""
    import math

    joints = {j.get("name"): j for j in robot.findall("joint")}
    for name, joint in joints.items():
        if not name.startswith("gripper"):
            continue
        sign = float(joint.find("mimic").get("multiplier")) if joint.find("mimic") is not None else 1.0
        limit = [float(joint.find("limit").get(k)) for k in ("lower", "upper")]
        assert limit == pytest.approx(sorted([-0.01 * sign, sign * (math.radians(70) + 0.01)]), abs=1e-6), name


def test_gazebo_drives_the_gripper_and_its_linkage():
    robot = ET.fromstring(xacro.process_file(str(XACRO_FILE), mappings={"hardware": "gazebo"}).toxml())
    mimic = {j.get("name") for j in robot.findall("joint") if j.find("mimic") is not None}
    joints = {j.get("name"): j for j in robot.find("ros2_control").findall("joint")}
    assert set(joints) == {*ARM_JOINTS, "gripper", *mimic} and len(mimic) == 5
    assert all(joints[n].get("mimic") == "false" and joints[n].find("command_interface") is not None for n in mimic)
    for j in robot.findall("joint"):
        if j.get("name").startswith("gripper"):
            assert float(j.find("dynamics").get("friction")) < 0.1 * float(j.find("limit").get("effort"))


def test_kinematic_tree_is_a_single_chain_to_tool0(robot):
    parent_of = {j.find("child").get("link"): j.find("parent").get("link") for j in robot.findall("joint")}
    links = {link.get("name") for link in robot.findall("link")}
    roots = links - parent_of.keys()
    assert roots == {"world"}

    chain, link = [], "tool0"
    while link in parent_of:
        chain.append(link)
        link = parent_of[link]
    assert link == "world"
    assert chain[::-1] == ["base_link", *[f"link_{i}" for i in range(1, 7)], "tool0"]
    # off the chain only the gripper, on the flange (docs/decisions/0026)
    for other in links - set(chain) - {"world", "table"}:
        while other in parent_of and other != "gripper_base":
            other = parent_of[other]
        assert other == "gripper_base"


def test_joint_limits_are_valid(robot):
    for joint in robot.findall("joint"):
        if joint.get("type") != "revolute":
            continue
        limit = joint.find("limit")
        assert float(limit.get("lower")) < float(limit.get("upper")), joint.get("name")
        assert float(limit.get("velocity")) > 0.0, joint.get("name")
        assert float(limit.get("effort")) > 0.0, joint.get("name")


def test_physical_links_have_positive_mass_and_inertia(robot):
    for link in robot.findall("link"):
        inertial = link.find("inertial")
        if inertial is None:
            # Only frame-only links (world, tool0) may omit inertia.
            assert link.get("name") in {"world", "tool0", "table"}
            continue
        assert float(inertial.find("mass").get("value")) > 0.0
        inertia = inertial.find("inertia")
        for axis in ("ixx", "iyy", "izz"):
            assert float(inertia.get(axis)) > 0.0, f"{link.get('name')} {axis}"


@pytest.mark.parametrize("hardware", ["mock", "gazebo", "real"])
def test_ros2_control_covers_every_arm_joint(hardware):
    robot = ET.fromstring(
        xacro.process_file(str(XACRO_FILE), mappings={"hardware": hardware, "controllers_file": "/c.yaml"}).toxml()
    )
    systems = robot.findall("ros2_control")
    assert len(systems) == 1
    assert [j.get("name") for j in systems[0].findall("joint")][:6] == ARM_JOINTS
    for joint in systems[0].findall("joint")[:6]:
        assert [c.get("name") for c in joint.findall("command_interface")] == ["position"]
        assert {s.get("name") for s in joint.findall("state_interface")} == {"position", "velocity"}
    # The Gazebo plugin must exist only in simulation and must point at the controllers file.
    plugins = robot.findall("gazebo/plugin")
    if hardware == "gazebo":
        assert len(plugins) == 1 and plugins[0].find("parameters").text == "/c.yaml"
    else:
        assert plugins == []


def test_zero_pose_is_the_vertical_arm(robot):
    """The Fusion export is the vertical arm: at zero every joint lies on the vertical through the base."""
    import numpy as np

    sys_path = str(XACRO_FILE.parents[1] / "scripts")
    import sys
    sys.path.insert(0, sys_path)
    import from_fusion

    joints = {j.get("name"): j for j in robot.findall("joint")}
    pose, heights = np.eye(4), []
    for name in ["world_to_base", *ARM_JOINTS]:
        pose = pose @ from_fusion.transform(joints[name].find("origin"))
        heights.append(pose[2, 3])
        assert abs(pose[0, 3]) < 1e-3 and abs(pose[1, 3]) < 0.08, name   # on the axis (shoulder offset 76 mm)
    assert heights == sorted(heights) and heights[-1] > 0.9


def test_meshes_are_in_the_fusion_zip(robot):
    """Drawn meshes come from the zip that CMake extracts, collision meshes are the light ones (ADR-0026)."""
    import zipfile

    zip_path = XACRO_FILE.parents[4] / "cad_export" / "fusion_urdf" / "URDF.zip"
    names = {Path(n).name for n in zipfile.ZipFile(zip_path).namelist() if n.endswith(".stl")}
    visual = {Path(m.get("filename")).name for m in robot.findall("link/visual/geometry/mesh")}
    assert visual and visual <= names
    assert all(m.get("filename").startswith("package://arm_description/meshes/")
               for m in robot.findall("link/visual/geometry/mesh"))
    # collisions: the light meshes in this package, one for every drawn mesh
    light = {p.name for p in (XACRO_FILE.parents[1] / "meshes_collision").glob("*.stl")}
    collision = robot.findall("link/collision/geometry/mesh")
    assert {Path(m.get("filename")).name for m in collision} == visual <= light
    assert all(m.get("filename").startswith("package://arm_description/meshes_collision/") for m in collision)


def test_generated_model_is_up_to_date():
    """arm_model.xacro is what from_fusion.py makes of the exported URDF: never edited by hand."""
    import sys
    sys.path.insert(0, str(XACRO_FILE.parents[1] / "scripts"))
    import from_fusion

    source = XACRO_FILE.parents[4] / "cad_export" / "fusion_urdf" / "URDF.urdf"
    assert from_fusion.convert(source) == (XACRO_FILE.parent / "arm_model.xacro").read_text(encoding="utf-8")


@pytest.mark.parametrize("hardware, friction", [("gazebo", 10.0), ("mock", 0.0), ("real", 0.0)])
def test_joint_friction_only_in_simulation(hardware, friction):
    """In Gazebo the joints hold like the non-back-drivable servos; elsewhere the model carries no friction."""
    robot = ET.fromstring(xacro.process_file(str(XACRO_FILE), mappings={"hardware": hardware}).toxml())
    for joint in robot.findall("joint"):
        if joint.get("name") in ARM_JOINTS:
            assert float(joint.find("dynamics").get("friction")) == friction, joint.get("name")
            assert float(joint.find("limit").get("effort")) > 3 * friction       # the motor still wins


def test_the_table_is_under_the_whole_reach_and_below_everything_that_moves(robot):
    import numpy as np
    import sys
    sys.path.insert(0, str(XACRO_FILE.parents[1] / "scripts"))
    import from_fusion

    table = next(link for link in robot.findall("link") if link.get("name") == "table")
    size = [float(v) for v in table.find("collision/geometry/box").get("size").split()]
    top = float(table.find("collision/origin").get("xyz").split()[2]) + size[2] / 2
    assert min(size[:2]) / 2 >= 1.3                                  # further than the arm reaches
    base = from_fusion.read_stl((XACRO_FILE.parents[1] / "meshes_collision" / "BASE-v7.stl").read_bytes())["v"]
    bottom = float(np.min(base[:, :, 2])) / 1000
    assert bottom < top <= 0.0 and top - bottom <= 0.02              # at the base's foot, with a small margin
    without = ET.fromstring(xacro.process_file(str(XACRO_FILE), mappings={"table": "false"}).toxml())
    assert all(link.get("name") != "table" for link in without.findall("link"))


def test_physics_shapes_are_light_and_contain_the_links():
    import sys
    import numpy as np
    sys.path.insert(0, str(XACRO_FILE.parents[1] / "scripts"))
    import from_fusion
    from scipy.spatial import ConvexHull

    package = XACRO_FILE.parents[1]
    light = ET.fromstring(xacro.process_file(str(XACRO_FILE), mappings={
        "hardware": "gazebo", "physics": "true", "table": "false"}).toxml())
    meshes = [m.get("filename") for m in light.findall("link/collision/geometry/mesh")]
    assert len(meshes) == 13 and all("/meshes_physics/" in m for m in meshes)       # every link but the base
    total = 0
    for name in (m.rsplit("/", 1)[-1] for m in meshes):
        shape = from_fusion.read_stl((package / "meshes_physics" / name).read_bytes())["v"].astype(float)
        points = from_fusion.read_stl((package / "meshes_collision" / name).read_bytes())["v"].reshape(-1, 3).astype(float)
        faces = ConvexHull(shape.reshape(-1, 3)).equations
        assert np.max(points @ faces[:, :3].T + faces[:, 3]) < 0.05, name           # mm: nothing sticks out
        total += len(shape)
    assert total < 4000
    precise = ET.fromstring(xacro.process_file(str(XACRO_FILE), mappings={"hardware": "gazebo"}).toxml())
    used = [m.get("filename") for m in precise.findall("link/collision/geometry/mesh")]
    assert len(used) == 14 and all("/meshes_collision/" in m for m in used)          # what MoveIt gets


def test_the_base_stands_on_the_ground_of_the_world(robot):
    import sys
    sys.path.insert(0, str(XACRO_FILE.parents[1] / "scripts"))
    import from_fusion

    anchor = next(j for j in robot.findall("joint") if j.get("name") == "world_to_base")
    height = float(anchor.find("origin").get("xyz").split()[2])
    base = from_fusion.read_stl((XACRO_FILE.parents[1] / "meshes_collision" / "BASE-v7.stl").read_bytes())["v"]
    assert height + float(base[:, :, 2].min()) / 1000 == pytest.approx(0.0, abs=1e-4)
