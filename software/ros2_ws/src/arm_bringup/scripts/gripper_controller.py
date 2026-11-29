#!/usr/bin/env python3
"""The gripper (docs/decisions/0027): action /gripper_controller/gripper_cmd, and its angle on /joint_states.

Not a ros2_control controller: the hardware:=real plugin sends 0 («close») for every joint from the moment it loads,
before any controller runs. This node sends a command only while a goal somebody asked for is running:
  * real: the angle is what the Pi measures (/base/joint_states). Unknown or old (> STALE_S): no goal is accepted, a
    running one is aborted. Commands go to /base/joint_commands; the Pi keeps its own limits, contact and watchdog.
  * mock: the angle follows the command.
  * gazebo: the angle is the simulated one (/joint_states); commands go to gripper_position_controller.
However a goal ends (arrived, stopped against something, cancelled), the target becomes the angle of that moment, so
nothing keeps pushing. Goal position: radians, 0 = closed, at most the URDF's limit; max_effort is not used.
"""

import math
import threading
import time

STALE_S = 0.5            # a measurement older than this is no measurement
RATE_HZ = 20.0           # commands; the Pi's watchdog is 0.2 s
SPEED = math.radians(15.0)      # of the target, rad/s (chosen, not measured)
TOLERANCE = math.radians(2.0)
STALL_S = 1.5            # target far away and no movement for this long: it holds something
STALL_MOVE = math.radians(0.5)
MARGIN = 0.011           # rad: the URDF's limits have 0.01 around 0–70° (from_fusion.py), so MoveIt may ask for -0.009
LEAD = math.radians(8.0)        # the target never runs further ahead of the gripper than this


# the joints of the linkage and the sign each turns with (the mimic multipliers of the URDF): commanded only in Gazebo
LINKAGE = (("gripper", 1.0), ("gripper_finger_1_shaft_up", 1.0), ("gripper_finger_1", -1.0),
           ("gripper_finger_2_shaft_down", -1.0), ("gripper_finger_2_shaft_up", -1.0), ("gripper_finger_2", 1.0))


class Move:
    """One goal, without ROS: step(angle, now) → (command, state); state: moving, reached, stalled, lost."""

    def __init__(self, target, angle, now):
        self.target, self.command, self.last = target, angle, now
        self.mark, self.mark_time = angle, now

    def step(self, angle, now):
        if angle is None:
            return None, "lost"
        if abs(angle - self.target) <= TOLERANCE:
            return angle, "reached"
        if abs(angle - self.mark) >= STALL_MOVE:
            self.mark, self.mark_time = angle, now
        elif now - self.mark_time >= STALL_S:
            return angle, "stalled"
        step = SPEED * min(now - self.last, 0.2)
        self.last = now
        self.command += max(-step, min(step, self.target - self.command))
        self.command = max(angle - LEAD, min(angle + LEAD, self.command))
        return self.command, "moving"


class Angle:
    """The last measured angle, and whether it can be trusted now."""

    def __init__(self):
        self.value, self.time = None, None

    def update(self, value, now):
        if value is not None and math.isfinite(value):
            self.value, self.time = float(value), now

    def current(self, now):
        return self.value if self.time is not None and now - self.time <= STALE_S else None


def clamp(target, upper) -> float:
    """What is really asked of the gripper: never outside 0…upper, also for a goal inside the margin."""
    return max(0.0, min(upper, target))


def acceptable(target, upper, angle) -> str:
    """Why a goal cannot run, or «»."""
    if not math.isfinite(target) or not -MARGIN <= target <= upper + MARGIN:
        return f"στόχος εκτός 0–{math.degrees(upper):.0f}°"
    return "" if angle is not None else "άγνωστη γωνία αρπάγης (το Pi δεν τη μετρά)"


def main():
    import rclpy
    from control_msgs.action import GripperCommand
    from rclpy.action import ActionServer, CancelResponse, GoalResponse
    from rclpy.callback_groups import ReentrantCallbackGroup
    from rclpy.executors import ExternalShutdownException, MultiThreadedExecutor
    from rclpy.node import Node
    from rclpy.qos import DurabilityPolicy, QoSProfile
    from sensor_msgs.msg import JointState
    from std_msgs.msg import Bool, Float64MultiArray

    class GripperController(Node):
        def __init__(self):
            super().__init__("gripper_controller")
            self.mode = self.declare_parameter("mode", "mock").value
            self.real, self.gazebo = self.mode == "real", self.mode == "gazebo"
            self.upper = self.declare_parameter("upper", math.radians(70.0)).value
            self.angle, self.busy, self.lock, self.known = Angle(), False, threading.Lock(), None
            if self.mode == "mock":
                self.angle.update(0.0, time.monotonic())
            group = ReentrantCallbackGroup()
            self.states = self.create_publisher(JointState, "/joint_states", 10)
            self.commands = self.create_publisher(JointState, "/base/joint_commands", 10) if self.real else None
            self.sim_commands = self.create_publisher(
                Float64MultiArray, "/gripper_position_controller/commands", 10) if self.gazebo else None
            self.known_pub = self.create_publisher(
                Bool, "~/known", QoSProfile(depth=1, durability=DurabilityPolicy.TRANSIENT_LOCAL))
            if self.real:
                self.create_subscription(JointState, "/base/joint_states", self.on_states, 10, callback_group=group)
            if self.gazebo:
                self.create_subscription(JointState, "/joint_states", self.on_states, 10, callback_group=group)
            self.create_timer(0.1, self.publish, callback_group=group)
            ActionServer(self, GripperCommand, "~/gripper_cmd", execute_callback=self.execute, callback_group=group,
                         goal_callback=self.on_goal, cancel_callback=lambda _g: CancelResponse.ACCEPT)

        def now_angle(self):
            if self.mode == "mock":             # always known
                return self.angle.value
            return self.angle.current(time.monotonic())

        def on_states(self, msg):
            self.angle.update(dict(zip(msg.name, msg.position)).get("gripper"), time.monotonic())

        def publish(self):
            # unknown: the last one, or 0, so that TF stays complete; «known» says whether to believe it
            if not self.gazebo:                 # there joint_state_broadcaster publishes it, with the others
                msg = JointState(name=["gripper"], position=[self.angle.value or 0.0])
                msg.header.stamp = self.get_clock().now().to_msg()
                self.states.publish(msg)
            known = self.now_angle() is not None
            if known != self.known:
                self.known = known
                self.known_pub.publish(Bool(data=known))

        def send(self, value):
            if self.real:
                msg = JointState(name=["gripper"], position=[value])
                msg.header.stamp = self.get_clock().now().to_msg()
                self.commands.publish(msg)
            elif self.gazebo:
                self.sim_commands.publish(Float64MultiArray(data=[float(value) * sign for _name, sign in LINKAGE]))
            else:
                self.angle.update(value, time.monotonic())

        def on_goal(self, request):
            why = acceptable(request.command.position, self.upper, self.now_angle())
            with self.lock:
                if not why and self.busy:
                    why = "τρέχει ήδη άλλη κίνηση"
                if why:
                    self.get_logger().warning(f"αρπάγη: {why}")
                    return GoalResponse.REJECT
                self.busy = True
            return GoalResponse.ACCEPT

        def execute(self, handle):
            try:
                return self.run(handle)
            finally:
                with self.lock:
                    self.busy = False

        def run(self, handle):
            result, angle, state = GripperCommand.Result(), self.now_angle(), "lost"
            if angle is not None:
                move, state = Move(clamp(handle.request.command.position, self.upper), angle, time.monotonic()), "moving"
            while state == "moving" and rclpy.ok():
                if handle.is_cancel_requested:
                    state = "cancelled"
                    break
                angle = self.now_angle()
                command, state = move.step(angle, time.monotonic())
                if state == "moving":
                    self.send(command)
                    handle.publish_feedback(GripperCommand.Feedback(position=angle))
                    time.sleep(1.0 / RATE_HZ)
            angle = self.now_angle()
            if angle is not None:
                self.send(angle)                # stay here: nothing keeps pushing
            result.position = self.angle.value or 0.0
            result.reached_goal, result.stalled = state == "reached", state == "stalled"
            if state == "cancelled":
                handle.canceled()
            elif state in ("reached", "stalled"):
                handle.succeed()
            else:
                handle.abort()
            return result

    rclpy.init()
    node = GripperController()
    executor = MultiThreadedExecutor(num_threads=4)
    executor.add_node(node)
    try:
        executor.spin()
    except (KeyboardInterrupt, ExternalShutdownException):
        pass


if __name__ == "__main__":
    main()
