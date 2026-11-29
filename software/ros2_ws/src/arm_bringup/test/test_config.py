"""Consistency checks between the controllers, the URDF and the simulation world (no ROS needed)."""

import ast
import xml.etree.ElementTree as ET
from pathlib import Path

import xacro
import yaml

PKG = Path(__file__).resolve().parents[1]
XACRO_FILE = PKG.parent / "arm_description" / "urdf" / "arm.urdf.xacro"
CONTROLLERS = yaml.safe_load((PKG / "config" / "controllers.yaml").read_text())


def _ros2_control_joints(hardware):
    robot = ET.fromstring(xacro.process_file(str(XACRO_FILE), mappings={"hardware": hardware}).toxml())
    return [j.get("name") for j in robot.find("ros2_control").findall("joint")]


def test_every_controller_has_a_type():
    cm = CONTROLLERS["controller_manager"]["ros__parameters"]
    assert cm["joint_state_broadcaster"]["type"] == "joint_state_broadcaster/JointStateBroadcaster"
    assert cm["arm_controller"]["type"] == "joint_trajectory_controller/JointTrajectoryController"


def test_arm_controller_drives_exactly_the_ros2_control_joints():
    params = CONTROLLERS["arm_controller"]["ros__parameters"]
    for hardware in ("mock", "gazebo", "real"):
        joints = _ros2_control_joints(hardware)
        assert params["joints"] == joints[:6]
        assert ("gripper" in joints) == (hardware == "gazebo")     # never in the plugin that talks to the Pi (ADR-0027)
    assert params["command_interfaces"] == ["position"]
    assert params["state_interfaces"] == ["position", "velocity"]


def test_world_is_valid_xml_with_physics_and_sensors():
    world = ET.parse(PKG / "worlds" / "arm_world.sdf").getroot().find("world")
    systems = {p.get("name") for p in world.findall("plugin")}
    assert {"gz::sim::systems::Physics", "gz::sim::systems::Sensors"} <= systems


def test_launch_file_parses():
    ast.parse((PKG / "launch" / "bringup.launch.py").read_text())


def test_real_hardware_talks_to_the_pi_topics():
    """hardware:=real: the topics of arm_pi_driver (segment base), a command every cycle (ADR-0024)."""
    robot = ET.fromstring(xacro.process_file(str(XACRO_FILE), mappings={"hardware": "real"}).toxml())
    hw = robot.find("ros2_control").find("hardware")
    params = {p.get("name"): p.text for p in hw.findall("param")}
    assert hw.find("plugin").text == "topic_based_ros2_control/TopicBasedSystem"
    assert params == {"joint_commands_topic": "/base/joint_commands_raw", "joint_states_topic": "/base/joint_states",
                      "trigger_joint_command_threshold": "-1"}
    launch = (PKG / "launch" / "bringup.launch.py").read_text()
    assert 'REAL_STATES_TOPIC = "/base/joint_states"' in launch


def test_pi_driver_uses_the_same_topics():
    node = (PKG.parents[2] / "pi" / "arm_pi_driver" / "arm_pi_driver" / "node.py").read_text()
    assert "/{self.segment}/joint_commands" in node and "/{self.segment}/joint_states" in node
    arm = yaml.safe_load((PKG.parent / "arm_calibration" / "config" / "arm.yaml").read_text())
    assert arm["controller"]["segment"] == "base"


def _gripper(name="gripper_controller"):
    import importlib.util
    spec = importlib.util.spec_from_file_location(name, PKG / "scripts" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _run_gripper(move, angle, follow, seconds=20.0):
    now, commands = 0.0, []
    while now < seconds:
        command, state = move.step(angle, now)
        if state != "moving":
            return angle, state, commands
        commands.append(command)
        angle, now = follow(angle, command), now + 0.05
    raise AssertionError("never ended")


def test_gripper_goal_is_ramped_and_arrives():
    g = _gripper()
    angle, state, commands = _run_gripper(g.Move(1.0, 0.0, 0.0), 0.0, lambda a, c: c)
    assert state == "reached" and abs(angle - 1.0) <= g.TOLERANCE
    steps = [b - a for a, b in zip([0.0, *commands], commands)]
    assert max(map(abs, steps)) <= g.SPEED * 0.05 + 1e-9                  # never a jump


def test_gripper_stops_pushing_when_it_holds_something():
    g = _gripper()
    angle, state, commands = _run_gripper(g.Move(0.0, 1.0, 0.0), 1.0, lambda a, c: max(c, 0.6))
    assert state == "stalled" and angle == 0.6
    assert min(commands) >= 0.6 - g.LEAD - 1e-9                            # the target never ran far ahead


def test_gripper_without_a_measured_angle_does_not_move():
    g = _gripper()
    assert g.acceptable(0.5, 1.2, None) and g.acceptable(1.5, 1.2, 0.1) and g.acceptable(float("nan"), 1.2, 0.1)
    assert g.acceptable(0.5, 1.2, 0.1) == ""
    assert g.Move(1.0, 0.0, 0.0).step(None, 0.1) == (None, "lost")
    angle = g.Angle()
    angle.update(float("nan"), 1.0)
    assert angle.current(1.0) is None
    angle.update(0.3, 1.0)
    assert angle.current(1.2) == 0.3 and angle.current(1.0 + g.STALE_S + 0.1) is None


def test_gripper_limit_is_the_one_of_the_urdf():
    import inspect
    import math
    robot = ET.fromstring(xacro.process_file(str(XACRO_FILE)).toxml())
    limit = next(j for j in robot.findall("joint") if j.get("name") == "gripper").find("limit")
    assert abs(float(limit.get("upper")) - math.radians(70)) < 0.011      # the URDF has a margin around it
    assert "math.radians(70.0)" in inspect.getsource(_gripper())


def test_the_controller_starts_from_the_measured_position():
    assert CONTROLLERS["arm_controller"]["ros__parameters"][
        "set_last_command_interface_value_as_state_on_activation"] is False


def test_gate_never_sends_the_arm_away_from_where_it_is():
    gate = _gripper("command_gate").Gate()
    assert gate.command({"joint_1": 0.0, "joint_2": 0.0}, 0.0) is None       # the Pi has not spoken
    gate.measured({"joint_1": 0.1, "joint_2": 0.2, "gripper": 1.0}, 1.0)
    assert gate.command({"joint_1": 0.0, "joint_2": 0.0, "joint_3": 0.0}, 1.0) is None   # the plugin's zeros
    assert "joint_2" in gate.reason and "STOP" in gate.reason
    sent = gate.command({"joint_1": 0.11, "joint_2": 0.2, "joint_3": 0.0}, 1.01)
    assert sent == {"joint_1": 0.11, "joint_2": 0.2} and gate.open           # only what the Pi measures
    assert gate.command({"joint_1": 0.13, "joint_2": 0.2}, 1.02) is not None
    assert gate.command({"joint_1": 0.0, "joint_2": 0.0}, 1.03) is None and not gate.open        # a jump


def test_gate_closes_without_measurements_and_checks_again_before_opening():
    gate = _gripper("command_gate").Gate()
    gate.measured({"joint_1": 0.1}, 0.0)
    assert gate.command({"joint_1": 0.1}, 0.0)
    assert gate.command({"joint_1": 0.1}, 1.0) is None and not gate.open     # the Pi went silent
    gate.measured({"joint_1": 0.6}, 1.1)                                     # back, the arm was moved meanwhile
    assert gate.command({"joint_1": 0.1}, 1.1) is None
    assert gate.here(1.1) == {"joint_1": 0.6} and gate.here(9.0) is None
    gate.measured({"joint_1": 0.6}, 1.1)
    assert gate.command({"joint_1": 0.6}, 1.1)                               # STOP: the controller holds the new place
    assert gate.here(1.1) is None
    gate.measured({"joint_1": 0.6, "joint_2": 0.0}, 1.2)
    assert not gate.open                                                     # a joint appeared: check again


def test_gate_refuses_what_is_not_a_number():
    gate = _gripper("command_gate").Gate()
    gate.measured({"joint_1": 0.1}, 0.0)
    assert gate.command({"joint_1": float("nan")}, 0.0) is None
    assert gate.command({}, 0.0) is None
    gate.measured({"joint_1": float("nan")}, 0.0)
    assert gate.command({"joint_1": 0.1}, 0.0) is None


def _watch(position_of, speed_deg=8.0, seconds=8.0):
    """A move of joint_1 at speed_deg/s; position_of(t, command) → where the arm is. (fault, when)"""
    import math
    gate = _gripper("command_gate").Gate()
    t, target = 0.0, 0.0
    while t < seconds:
        target = min(speed_deg * t, 40.0)
        gate.measured({"joint_1": math.radians(position_of(t, target))}, t)
        gate.command({"joint_1": math.radians(target)}, t)
        if gate.fault:
            return gate.fault, t
        t += 0.02
    return None, t


def test_gate_stops_an_arm_that_does_not_follow():
    fault, when = _watch(lambda t, c: 0.0)                                   # stuck from the start
    assert "έμεινε πίσω" in fault and when < 1.5
    fault, when = _watch(lambda t, c: c * 0.5)                               # too slow
    assert "έμεινε πίσω" in fault and when < 3.0
    fault, when = _watch(lambda t, c: 0.0, speed_deg=2.0)                    # stuck, in a slow move
    assert "δεν κινείται" in fault and when < 5.0
    fault, when = _watch(lambda t, c: min(c, 34.0), seconds=12.0)            # blocked just before the end
    assert "δεν κινείται" in fault and "34.0" in fault


def test_gate_lets_an_arm_follow_with_a_normal_lag():
    assert _watch(lambda t, c: max(0.0, c - 4.0), seconds=4.5)[0] is None    # 4° behind all the way, but moving
    assert _watch(lambda t, c: c + (0.3 if int(t * 50) % 2 else -0.3), seconds=12.0)[0] is None       # encoder noise
    assert _watch(lambda t, c: max(0.0, c - 2.0), seconds=12.0)[0] is None                             # small error left


def test_gate_accepts_a_new_path_from_where_the_arm_is():
    import math
    gate = _gripper("command_gate").Gate()
    gate.measured({"joint_1": 0.0}, 0.0)
    for i in range(8):
        assert gate.command({"joint_1": math.radians(i)}, 0.02 * i)
    assert gate.command({"joint_1": 0.0}, 0.2) and gate.open                  # 7° back, to the measured position


def test_gazebo_moves_the_whole_linkage_with_the_signs_of_the_urdf():
    robot = ET.fromstring(xacro.process_file(str(XACRO_FILE)).toxml())
    signs = {"gripper": 1.0}
    signs.update({j.get("name"): float(j.find("mimic").get("multiplier")) for j in robot.findall("joint")
                  if j.find("mimic") is not None})
    linkage = _gripper().LINKAGE
    assert dict(linkage) == signs
    assert CONTROLLERS["gripper_position_controller"]["ros__parameters"]["joints"] == [name for name, _s in linkage]


def test_gripper_takes_every_goal_that_moveit_may_plan_but_stays_in_0_to_70():
    import math
    g = _gripper()
    robot = ET.fromstring(xacro.process_file(str(XACRO_FILE)).toxml())
    limit = next(j for j in robot.findall("joint") if j.get("name") == "gripper").find("limit")
    upper = math.radians(70.0)
    for target in (float(limit.get("lower")), -1e-4, 0.0, upper, float(limit.get("upper"))):
        assert g.acceptable(target, upper, 0.1) == ""                     # a refusal cancels the whole move of MoveIt
        assert 0.0 <= g.clamp(target, upper) <= upper
    for target in (-0.05, upper + 0.05, math.radians(80)):
        assert g.acceptable(target, upper, 0.1) != ""
