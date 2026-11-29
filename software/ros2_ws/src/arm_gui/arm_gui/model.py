"""Robot model helpers with no Qt or ROS dependency (unit-tested on their own).

Joint names and limits are read from the URDF published on /robot_description, so the
application follows the model automatically when the provisional URDF (ADR-0009) is replaced.
"""

import math
import xml.etree.ElementTree as ET
from dataclasses import dataclass

COMMANDABLE_TYPES = ("revolute", "continuous", "prismatic")
MIN_MOVE_DURATION_S = 0.5


@dataclass(frozen=True)
class JointInfo:
    name: str
    type: str
    lower: float  # rad or m
    upper: float  # rad or m
    velocity: float  # rad/s or m/s, > 0

    @property
    def is_prismatic(self) -> bool:
        return self.type == "prismatic"

    def clamp(self, value: float) -> float:
        return min(max(value, self.lower), self.upper)

    def to_display(self, value: float) -> float:
        """SI value -> value shown to the user (degrees or millimetres)."""
        return value * 1000.0 if self.is_prismatic else math.degrees(value)

    def from_display(self, value: float) -> float:
        return value / 1000.0 if self.is_prismatic else math.radians(value)

    @property
    def unit(self) -> str:
        return "mm" if self.is_prismatic else "°"


def parse_joints(urdf_xml: str) -> list[JointInfo]:
    """Commandable joints of a URDF, in file order. Mimic joints follow others and are skipped."""
    robot = ET.fromstring(urdf_xml)
    # only what ros2_control can move, if the URDF says so (the gripper is in the model but has no controller)
    controlled = {j.get("name") for j in robot.findall("ros2_control/joint") if j.find("command_interface") is not None}
    joints = []
    for joint in robot.findall("joint"):
        kind = joint.get("type")
        if joint.get("name") == "gripper":      # parse_gripper: it has its own controller, on every hardware
            continue
        if kind not in COMMANDABLE_TYPES or joint.find("mimic") is not None or (
            controlled and joint.get("name") not in controlled
        ):
            continue
        limit = joint.find("limit")
        if kind == "continuous":
            lower, upper = -math.pi, math.pi
        else:
            lower, upper = float(limit.get("lower", 0.0)), float(limit.get("upper", 0.0))
        velocity = float(limit.get("velocity", 0.0)) if limit is not None else 0.0
        if velocity <= 0.0:
            raise ValueError(f"joint {joint.get('name')} has no positive velocity limit")
        joints.append(JointInfo(joint.get("name"), kind, lower, upper, velocity))
    return joints


def parse_gripper(urdf_xml: str) -> JointInfo | None:
    """The gripper's joint (ADR-0027), which has its own controller; None if it is missing."""
    for joint in ET.fromstring(urdf_xml).findall("joint"):
        if joint.get("name") == "gripper" and joint.get("type") == "revolute":
            limit = joint.find("limit")
            lower, upper, velocity = (float(limit.get(k)) for k in ("lower", "upper", "velocity"))
            # without the margin that the URDF adds around 0–70° (from_fusion.py)
            return JointInfo("gripper", "revolute", max(lower, 0.0), min(upper, math.radians(70.0)), velocity)
    return None


def limits_rad(values: dict) -> dict:
    """{joint: (low, high) rad} from the values of arm.yaml («joints.<joint>.limits_deg»)."""
    result = {}
    for name, value in values.items():
        parts = name.split(".")
        if len(parts) == 3 and parts[0] == "joints" and parts[2] == "limits_deg" and value is not None and len(value) == 2:
            result[parts[1]] = tuple(math.radians(v) for v in value)
    return result


def move_duration(
    current: dict[str, float], target: dict[str, float], joints: dict[str, JointInfo], speed_scale: float
) -> float:
    """Time for a synchronous move so that no joint exceeds speed_scale x its velocity limit."""
    if not 0.0 < speed_scale <= 1.0:
        raise ValueError("speed_scale must be in (0, 1]")
    duration = 0.0
    for name, goal in target.items():
        start = current.get(name, goal)
        duration = max(duration, abs(goal - start) / (joints[name].velocity * speed_scale))
    return max(duration, MIN_MOVE_DURATION_S)
