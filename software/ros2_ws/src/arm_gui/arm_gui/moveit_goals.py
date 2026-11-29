"""MoveIt goals for Arm Studio, without ROS (docs/decisions/0025).

The widgets describe a goal as a plain dict; ros_bridge turns it into a moveit_msgs MoveGroup goal:
    {"kind": "joints", "joints": {joint: rad}, "speed": 0..1}           e.g. a named pose of the SRDF
    {"kind": "position", "xyz": (x, y, z), "speed": 0..1}              tool0 at a point (m, frame world),
                                                                       any orientation
"""

import math
import xml.etree.ElementTree as ET

GROUP = "arm"
TOOL_LINK = "tool0"
FRAME = "world"
JOINT_TOLERANCE_RAD = 0.01
POSITION_TOLERANCE_M = 0.005
POSE_TRIES, POSES_WANTED = 12, 4    # for a point: how many poses to ask for, how many inside the limits to choose from

# moveit_msgs/MoveItErrorCodes → what the user reads
ERRORS = {
    1: "ολοκληρώθηκε",
    -1: "δεν βρέθηκε διαδρομή (planning failed)",
    -2: "δεν κινήθηκε: στη διαδρομή θα χτυπούσε (ή θα έβγαινε από τα όρια)",
    -3: "η διαδρομή ακυρώθηκε από αλλαγή στο περιβάλλον",
    -4: "ο controller δεν την εκτέλεσε (control failed)",
    -6: "λήξη χρόνου",
    -7: "διακόπηκε",
    -10: "η τωρινή θέση είναι σε σύγκρουση",
    -12: "ο στόχος είναι σε σύγκρουση",
    -14: "ο στόχος δεν επιτεύχθηκε",
    -16: "άκυρος στόχος",
    -17: "άκυρη κατάσταση βραχίονα",
    -21: "αποτυχία μετασχηματισμού συστήματος συντεταγμένων",
    -31: "δεν υπάρχει λύση αντίστροφης κινηματικής (εκτός εμβέλειας;)",
}


def named_poses(srdf: str, group: str = GROUP) -> dict:
    """{name: {joint: rad}} of the group_state entries of the SRDF, in file order."""
    root = ET.fromstring(srdf)
    return {state.get("name"): {j.get("name"): float(j.get("value")) for j in state.findall("joint")}
            for state in root.findall("group_state") if state.get("group") == group}


def joints_goal(joints: dict, speed: float) -> dict:
    return {"kind": "joints", "joints": {n: float(v) for n, v in joints.items()}, "speed": clamp_speed(speed)}


def position_goal(x: float, y: float, z: float, speed: float) -> dict:
    return {"kind": "position", "xyz": (float(x), float(y), float(z)), "speed": clamp_speed(speed)}


def outside_limits(names: list, points: list, limits: dict, tolerance: float = 0.01) -> str:
    """Why a planned path may not be executed: the first joint it takes outside its limits, or «». A joint that starts
    outside (moved by hand) may only come back: never further out than it started."""
    for i, name in enumerate(names):
        if name not in limits or not points:
            continue
        low, high = limits[name]
        low, high = min(low, points[0][i]) - tolerance, max(high, points[0][i]) + tolerance
        for point in points:
            if not low <= point[i] <= high:
                return f"{name.replace('joint_', 'Joint ')} θα έβγαινε στις {math.degrees(point[i]):.0f}°"
    return ""


def pose_inside(names: list, points: list, limits: dict):
    """(largest joint move, {joint: rad}) of the pose a plan ends in, or None if that pose is outside the limits."""
    if not points:
        return None
    pose = dict(zip(names, points[-1]))
    if any(not low <= pose[n] <= high for n, (low, high) in limits.items() if n in pose):
        return None
    return max(abs(b - a) for a, b in zip(points[0], points[-1])), pose


def refusal(code: int, message: str = "") -> str:
    """Why a plan was refused, for the user; Pilz answers a bare «failure» and explains in the message."""
    if "INVALID_MOTION_PLAN" in message or "ValidateSolution" in message or code == -2:
        return "στη διαδρομή θα χτυπούσε"
    if "INVALID_GOAL_CONSTRAINTS" in message:
        return "ο στόχος είναι έξω από τα όρια"
    return error_text(code) if code in ERRORS else "δεν βρέθηκε ασφαλής διαδρομή (σύγκρουση ή όρια)"


ARRIVE_DEG = 2.0         # closer than this to the target is «arrived» (chosen, not measured)


def arrival(target: dict, measured: dict) -> tuple:
    """(whether the move ended where it should, what to tell the user), from the encoders only."""
    def label(name):
        return name.replace("joint_", "Joint ")

    off, unknown = [], []
    for name, goal in target.items():
        position = measured.get(name)
        if position is None or not math.isfinite(position):
            unknown.append(label(name))
        elif abs(math.degrees(position - goal)) > ARRIVE_DEG:
            off.append(f"{label(name)} {math.degrees(position):.1f}° αντί για {math.degrees(goal):.1f}°")
    not_measured = f"δεν μετριέται: {', '.join(unknown)}"
    if off:
        return False, "Δεν έφτασε: " + ", ".join(off) + (f" ({not_measured})" if unknown else "")
    if unknown and len(unknown) == len(target):
        return False, "Άγνωστο αν έφτασε: καμία άρθρωση δεν μετριέται"
    return True, "Έφτασε στον στόχο" + (f" ({not_measured})" if unknown else "")


def clamp_speed(speed: float) -> float:
    """MoveIt scales the limits of joint_limits.yaml by this: 0 means «default», so at least 1 %."""
    return min(1.0, max(0.01, float(speed)))


def error_text(code: int) -> str:
    return ERRORS.get(code, f"κωδικός MoveIt {code}")
