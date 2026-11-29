"""The MoveIt files agree with the URDF and the controllers (no ROS needed, docs/decisions/0025)."""

import ast
import xml.etree.ElementTree as ET
from pathlib import Path

import xacro
import yaml

PKG = Path(__file__).resolve().parents[1]
SRC = PKG.parent
SRDF = ET.parse(PKG / "config" / "arm.srdf").getroot()
URDF = ET.fromstring(xacro.process_file(str(SRC / "arm_description" / "urdf" / "arm.urdf.xacro")).toxml())
ARM_JOINTS = [f"joint_{i}" for i in range(1, 7)]
LIMITS = {j.get("name"): j.find("limit") for j in URDF.findall("joint") if j.get("type") == "revolute"}


def load(name):
    return yaml.safe_load((PKG / "config" / name).read_text())


def test_srdf_names_the_robot_and_links_of_the_urdf():
    links = {link.get("name") for link in URDF.findall("link")}
    assert SRDF.get("name") == URDF.get("name")
    chain = SRDF.find("group").find("chain")
    assert (chain.get("base_link"), chain.get("tip_link")) == ("base_link", "tool0")
    for pair in SRDF.findall("disable_collisions"):
        assert {pair.get("link1"), pair.get("link2")} <= links


def test_only_neighbours_or_the_gripper_itself_skip_collision_checks():
    parent_of = {j.find("child").get("link"): j.find("parent").get("link") for j in URDF.findall("joint")}

    def in_gripper(link):
        while link in parent_of and link != "gripper_base":
            link = parent_of[link]
        return link == "gripper_base"

    for pair in SRDF.findall("disable_collisions"):
        a, b = pair.get("link1"), pair.get("link2")
        if pair.get("reason") == "Adjacent":
            assert parent_of.get(a) == b or parent_of.get(b) == a, (a, b)
        else:
            assert pair.get("reason") == "Gripper" and all(x == "link_6" or in_gripper(x) for x in (a, b)), (a, b)


def test_the_gripper_is_the_end_effector():
    eef = SRDF.find("end_effector")
    assert (eef.get("group"), eef.get("parent_group"), eef.get("parent_link")) == ("gripper", "arm", "tool0")
    assert not SRDF.findall("passive_joint")
    moveit = load("moveit_controllers.yaml")["moveit_simple_controller_manager"]
    assert moveit["gripper_controller"]["type"] == "GripperCommand"
    assert moveit["gripper_controller"]["joints"] == ["gripper"]


def test_named_poses_are_inside_the_urdf_limits():
    for state in SRDF.findall("group_state"):
        values = {j.get("name"): float(j.get("value")) for j in state.findall("joint")}
        assert sorted(values) == (ARM_JOINTS if state.get("group") == "arm" else ["gripper"])
        for name, value in values.items():
            lower, upper = float(LIMITS[name].get("lower")), float(LIMITS[name].get("upper"))
            assert lower <= value <= upper, (state.get("name"), name)


def test_joint_limits_do_not_exceed_the_urdf():
    limits = load("joint_limits.yaml")["joint_limits"]
    assert sorted(limits) == ["gripper", *ARM_JOINTS]
    for name, limit in limits.items():
        assert 0 < limit["max_velocity"] <= float(LIMITS[name].get("velocity"))
        assert limit["max_acceleration"] > 0


def test_moveit_executes_through_the_arm_controller():
    moveit = load("moveit_controllers.yaml")["moveit_simple_controller_manager"]
    controllers = yaml.safe_load((SRC / "arm_bringup" / "config" / "controllers.yaml").read_text())
    jtc = controllers["arm_controller"]["ros__parameters"]
    assert moveit["controller_names"] == ["arm_controller", "gripper_controller"]
    assert moveit["arm_controller"]["type"] == "FollowJointTrajectory"
    assert moveit["arm_controller"]["joints"] == jtc["joints"] == ARM_JOINTS


def test_kinematics_and_rviz_use_the_planning_group():
    assert list(load("kinematics.yaml")) == [SRDF.find("group").get("name")]
    rviz = yaml.safe_load((PKG / "rviz" / "moveit.rviz").read_text())
    displays = rviz["Visualization Manager"]["Displays"]
    planning = [d for d in displays if d["Class"] == "moveit_rviz_plugin/MotionPlanning"]
    groups = {g.get("name"): [s.get("name") for s in g.findall("group")] for g in SRDF.findall("group")}
    assert groups[planning[0]["Planning Request"]["Planning Group"]] == ["arm", "gripper"]


def test_launch_file_parses():
    ast.parse((PKG / "launch" / "moveit.launch.py").read_text())


def test_joint_moves_have_the_planner_arm_studio_asks_for():
    launch = (PKG / "launch" / "moveit.launch.py").read_text()
    bridge = (SRC / "arm_gui" / "arm_gui" / "ros_bridge.py").read_text()
    assert '"pilz_industrial_motion_planner"' in launch and '"pilz_industrial_motion_planner", "PTP"' in bridge
    assert load("pilz_cartesian_limits.yaml")["cartesian_limits"]["max_trans_vel"] > 0


def test_everything_that_moves_is_checked_against_the_table():
    skipped = {frozenset((p.get("link1"), p.get("link2"))) for p in SRDF.findall("disable_collisions")}
    with_table = {next(iter(pair - {"table"})) for pair in skipped if "table" in pair}
    assert "table" in {link.get("name") for link in URDF.findall("link")} and with_table == {"base_link"}
