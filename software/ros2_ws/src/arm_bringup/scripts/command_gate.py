#!/usr/bin/env python3
"""Between ros2_control and the Pi (hardware:=real, docs/decisions/0028): /base/joint_commands_raw → /base/joint_commands.

The plugin sends 0 for every joint from the moment it loads, and after a lost connection the controller still holds
where the arm used to be. The gate lets commands through only when they cannot make the arm jump:
  * closed at first; opens when every joint the Pi measures is commanded within OPEN_DEG of where it is;
  * closes when the measurements stop (STALE_S), a joint the Pi measures is missing or not a number, or a command
    jumps by more than JUMP_DEG from the one before.
It also watches that the arm follows (ADR-0032): a joint that stays LAG_DEG behind its command, or does not move for
STALL_S while it is STALL_DEG or more away from it, stops the move: MoveIt is told to stop, the controller to hold the
measured position, and the reason goes to /command_gate/fault.
Closed = silence, and the Pi's watchdog stops the motors. STOP in Arm Studio (an empty trajectory) while it is closed: the
controller, which by itself would keep the old target, is told to hold the measured position, and the gate opens. Only the joints that the Pi measures are sent.
"""

import math
import time

OPEN_DEG, JUMP_DEG, STALE_S = 3.0, 5.0, 0.3
LAG_DEG, STALL_DEG, STALL_MOVE_DEG, STALL_S = 10.0, 3.0, 0.5, 2.0       # chosen, not measured on the arm
GRIPPER = "gripper"             # not commanded by ros2_control (ADR-0027)


class Gate:
    """Without ROS: measured(), command() → what to send, or None; reason says why it is closed."""

    def __init__(self):
        self.positions, self.time = {}, None
        self.last = None                        # the last command sent; None = closed
        self.reason = "καμία θέση από το Pi"
        self.fault = None                       # why the arm does not follow; whoever reads it clears it
        self._marks = {}                        # {joint: (position, since when it has not moved)}

    @property
    def open(self):
        return self.last is not None

    def close(self, reason):
        self.last, self.reason = None, reason

    def measured(self, positions, now):
        positions = {n: p for n, p in positions.items() if n != GRIPPER}
        if set(positions) != set(self.positions) and self.open:
            self.close("άλλαξαν οι αρθρώσεις που μετρά το Pi")
        self.positions, self.time = positions, now

    def check(self, now):
        if self.time is None or now - self.time > STALE_S or not self.positions:
            self.close("καμία θέση από το Pi")
            return False
        return True

    def command(self, targets, now):
        if not self.check(now):
            return None
        if any(not math.isfinite(p) for p in self.positions.values()):
            self.close("μη έγκυρη θέση από το Pi")
            return None
        mine = {n: targets[n] for n in self.positions if n in targets}
        if len(mine) < len(self.positions) or any(not math.isfinite(v) for v in mine.values()):
            self.close("λείπει ή δεν είναι έγκυρη εντολή άρθρωσης")
            return None
        if self.open:
            name, gap = self._worst(mine, self.last)
            back = math.degrees(abs(mine[name] - self.positions[name])) <= OPEN_DEG     # to where it is: no harm
            if gap > JUMP_DEG and not back:
                self.close(f"{name}: άλμα εντολής {gap:.0f}°· πάτα STOP για να κρατήσει την τωρινή θέση")
                return None
        else:
            name, gap = self._worst(mine, self.positions)
            if gap > OPEN_DEG:
                self.reason = f"{name}: η εντολή απέχει {gap:.0f}° από τη θέση· πάτα STOP για να κρατήσει την τωρινή θέση"
                return None
        fault = self._not_following(mine, now) if self.open else None
        if not self.open:
            self._marks = {}
        if fault:
            self.close(fault)
            self.fault = fault
            return None
        self.last = mine
        return mine

    def _not_following(self, targets, now):
        """Why the arm does not do what it is told, or None."""
        for name, target in targets.items():
            position = self.positions[name]
            gap = math.degrees(abs(target - position))
            label = name.replace("joint_", "Joint ")
            place = f"θέση {math.degrees(position):.1f}°, εντολή {math.degrees(target):.1f}°"
            if gap > LAG_DEG:
                return f"{label} έμεινε πίσω: {place}"
            mark, since = self._marks.get(name, (position, now))
            if gap < STALL_DEG or math.degrees(abs(position - mark)) >= STALL_MOVE_DEG:
                mark, since = position, now
            self._marks[name] = mark, since
            if now - since >= STALL_S:
                return f"{label} δεν κινείται: {place}"
        return None

    def here(self, now):
        """Where the arm is, for STOP to hold; None if the gate is open (the controller stops by itself) or unknown."""
        if self.open or not self.check(now) or any(not math.isfinite(p) for p in self.positions.values()):
            return None
        return dict(self.positions)

    @staticmethod
    def _worst(a, b):
        name = max(a, key=lambda n: abs(a[n] - b[n]))
        return name, math.degrees(abs(a[name] - b[name]))


def main():
    import rclpy
    from diagnostic_msgs.msg import DiagnosticArray, DiagnosticStatus
    from rclpy.executors import ExternalShutdownException
    from rclpy.node import Node
    from rclpy.qos import DurabilityPolicy, QoSProfile
    from std_msgs.msg import String
    from sensor_msgs.msg import JointState
    from trajectory_msgs.msg import JointTrajectory, JointTrajectoryPoint

    class CommandGate(Node):
        def __init__(self):
            super().__init__("command_gate")
            self.gate, self.said = Gate(), None
            self.commands = self.create_publisher(JointState, "/base/joint_commands", 10)
            self.diagnostics = self.create_publisher(DiagnosticArray, "/diagnostics", 10)
            self.create_subscription(JointState, "/base/joint_states", self.on_states, 10)
            self.create_subscription(JointState, "/base/joint_commands_raw", self.on_command, 10)
            self.trajectory = self.create_publisher(JointTrajectory, "/arm_controller/joint_trajectory", 10)
            self.create_subscription(JointTrajectory, "/arm_controller/joint_trajectory", self.on_trajectory, 10)
            self.faults = self.create_publisher(
                String, "~/fault", QoSProfile(depth=1, durability=DurabilityPolicy.VOLATILE))
            self.stop = self.create_publisher(String, "/trajectory_execution_event", 10)
            self.holding = 0.0
            self.create_timer(0.05, self.tick)
            self.create_timer(1.0, self.report)

        def on_states(self, msg):
            self.gate.measured(dict(zip(msg.name, msg.position)), time.monotonic())

        def on_command(self, msg):
            mine = self.gate.command(dict(zip(msg.name, msg.position)), time.monotonic())
            if mine is not None:
                out = JointState(name=list(mine), position=list(mine.values()))
                out.header.stamp = self.get_clock().now().to_msg()
                self.commands.publish(out)

        def on_trajectory(self, msg):
            if not msg.points:                          # STOP while closed: hold where the arm is
                self.hold()

        def hold(self):
            here = self.gate.here(time.monotonic())
            if here:
                point = JointTrajectoryPoint(positions=list(here.values()))
                point.time_from_start.nanosec = 200_000_000
                self.trajectory.publish(JointTrajectory(joint_names=list(here), points=[point]))

        def tick(self):
            self.gate.check(time.monotonic())
            if self.gate.fault:                         # the arm does not follow: end the move, hold where it is
                self.get_logger().error(f"ο βραχίονας δεν ακολουθεί: {self.gate.fault}")
                self.faults.publish(String(data=self.gate.fault))
                self.gate.fault, self.holding = None, time.monotonic() + 1.0
            if time.monotonic() < self.holding:         # said more than once: one that comes while starting is lost
                self.stop.publish(String(data="stop"))
                self.hold()
            now = (self.gate.open, "" if self.gate.open else self.gate.reason.split(":")[0])
            if now != self.said:
                self.said = now
                if self.gate.open:
                    self.get_logger().info("εντολές προς το Pi: ανοιχτές")
                else:
                    self.get_logger().warning(f"εντολές προς το Pi: κλειστές ({self.gate.reason})")
                self.report()

        def report(self):
            status = DiagnosticStatus(name="command_gate", hardware_id="arm_bringup")
            status.level = DiagnosticStatus.OK if self.gate.open else DiagnosticStatus.WARN
            status.message = "οι εντολές περνούν" if self.gate.open else f"εντολές κλειστές: {self.gate.reason}"
            msg = DiagnosticArray(status=[status])
            msg.header.stamp = self.get_clock().now().to_msg()
            self.diagnostics.publish(msg)

    rclpy.init()
    try:
        rclpy.spin(CommandGate())
    except (KeyboardInterrupt, ExternalShutdownException):
        pass


if __name__ == "__main__":
    main()
