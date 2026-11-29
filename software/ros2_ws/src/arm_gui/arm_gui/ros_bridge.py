"""The only module that talks to ROS. Widgets see Qt signals and plain Python values.

rclpy spins in its own thread; every callback hands its data to the GUI thread through a
Qt signal (queued connection), so widgets are only ever touched from the GUI thread.
"""

import json
import math
import threading
import time

import rclpy
from action_msgs.msg import GoalStatus
from builtin_interfaces.msg import Duration
from action_msgs.srv import CancelGoal
from control_msgs.action import FollowJointTrajectory, GripperCommand
from controller_manager_msgs.srv import ListControllers
from diagnostic_msgs.msg import DiagnosticArray
from rcl_interfaces.msg import ParameterType
from rcl_interfaces.srv import (
    DescribeParameters,
    GetParameters,
    ListParameters,
    SetParameters,
    SetParametersAtomically,
)
from rclpy.action import ActionClient
from rclpy.executors import ExternalShutdownException, SingleThreadedExecutor
from rclpy.node import Node
from rclpy.parameter import Parameter, parameter_value_to_python
from rclpy.qos import DurabilityPolicy, QoSProfile, ReliabilityPolicy
from sensor_msgs.msg import JointState
from std_msgs.msg import Bool, String
from std_srvs.srv import Trigger
from trajectory_msgs.msg import JointTrajectory, JointTrajectoryPoint

from . import moveit_goals
from .qt import QtCore, Signal

ARM_CONTROLLER = "arm_controller"
STATES_NODE = "_arm_gui_states"  # part of /arm_gui: not shown as a node of its own
GRIPPER_CONTROLLER = "gripper_controller"
JOINT_STATE_MAX_RATE_HZ = 20.0
SERVICE_TIMEOUT_S = 3.0
RESPONSE_TIMEOUT_S = 5.0
SETTLE_S = 4.0  # how long the arm may take to arrive after its time is over; longer than the gate needs to see a stall
MEASURED_FRESH_S = 0.5
STOP_REPEAT_S = 10.0  # longer than any planning: a plan that is on its way must not run either
PARAM_TYPES = {
    ParameterType.PARAMETER_BOOL: "bool",
    ParameterType.PARAMETER_INTEGER: "integer",
    ParameterType.PARAMETER_DOUBLE: "double",
    ParameterType.PARAMETER_STRING: "string",
}
ACTION_SUFFIX = "/_action/send_goal"
IDENTIFY_REQUEST = "/arm_pi_driver/identify/request"  # identification mode of the Pi (ADR-0023)
IDENTIFY_REPLY = "/arm_pi_driver/identify/reply"


def _full_name(name, namespace):
    return f"{namespace.rstrip('/')}/{name}"


def _split_name(full_name):
    namespace, _, name = full_name.rpartition("/")
    return name, namespace or "/"


def diagnostic_dict(status):
    level = status.level  # `byte` in the message: rclpy gives bytes
    return {
        "name": status.name,
        "level": level[0] if isinstance(level, (bytes, bytearray)) else int(level),
        "message": status.message,
        "hardware_id": status.hardware_id,
        "values": {kv.key: kv.value for kv in status.values},
    }


def _inside(value: float, limit) -> float:
    """A target on a limit, a hair inside it: the planner refuses 90.0° when the limit is 1.570796 rad. A target that is
    really outside stays outside, to be refused."""
    if limit is not None and limit[0] - 1e-3 <= value <= limit[1] + 1e-3:
        return min(max(value, limit[0] + 1e-4), limit[1] - 1e-4)
    return value


class RosBridge(QtCore.QObject):
    description_received = Signal(str)  # URDF xml
    joint_state = Signal(object)  # {name: (position, velocity, effort)}
    controllers_changed = Signal(object)  # [(name, state)] or None if controller_manager is not running
    nodes_changed = Signal(object)  # sorted list of node names
    goal_status = Signal(str)  # human readable status of the last motion command
    log = Signal(str)
    graph_changed = Signal(object)  # {"nodes": [full names], "topics": [(name, types, n_pub, n_sub)]}
    parameters_loaded = Signal(str, object)  # node, [param dicts] (see _param_dict)
    parameters_set = Signal(str, object)  # node, [(name, ok, reason)]
    service_result = Signal(str, bool, str)  # service, success, message
    diagnostics = Signal(object)  # [{"name", "level" 0 ok/1 warn/2 error/3 stale, "message", "hardware_id", "values"}]
    identify_reply = Signal(object)  # one JSON reply of the Pi's identification mode (dict)
    semantic_received = Signal(str)  # the SRDF that move_group publishes (ADR-0025)
    gripper_angle = Signal(float)  # rad, from gripper_controller (ADR-0027)
    gripper_known = Signal(bool)  # whether that angle is a measurement
    gripper_ready = Signal(bool)
    gripper_status = Signal(str)
    moveit_status = Signal(str)  # human readable status of the last MoveIt goal

    def __init__(self, parent=None, start=True):
        super().__init__(parent)
        rclpy.init()
        self._node = Node("arm_gui")
        latched = QoSProfile(depth=1, durability=DurabilityPolicy.TRANSIENT_LOCAL, reliability=ReliabilityPolicy.RELIABLE)
        self._node.create_subscription(String, "/robot_description", self._on_description, latched)
        # The topics that come many times a second, on a node of their own: every message wakes its executor, and in
        # Python that costs in proportion to everything the node has (measured: 80 % of a core, with one node for all).
        self._states = Node(STATES_NODE)
        latest = QoSProfile(depth=1, reliability=ReliabilityPolicy.BEST_EFFORT)
        self._states.create_subscription(JointState, "/joint_states", self._on_joint_state, 5)
        self._states.create_subscription(JointState, "/base/joint_states", self._on_measured, latest)
        self._node.create_subscription(DiagnosticArray, "/diagnostics", self._on_diagnostics, 10)
        self._action = ActionClient(self._node, FollowJointTrajectory, f"/{ARM_CONTROLLER}/follow_joint_trajectory")
        self._gripper = ActionClient(self._node, GripperCommand, f"/{GRIPPER_CONTROLLER}/gripper_cmd")
        self._gripper_cancel = self._node.create_client(
            CancelGoal, f"/{GRIPPER_CONTROLLER}/gripper_cmd/_action/cancel_goal")
        self._node.create_subscription(Bool, f"/{GRIPPER_CONTROLLER}/known",
                                       lambda msg: self.gripper_known.emit(msg.data), latched)
        self._measured, self._measured_at, self._joint_now = {}, 0.0, {}     # /base/joint_states, /joint_states
        self._fault, self._real = "", False
        self._node.create_subscription(String, "/command_gate/fault", self._on_fault, 10)
        self._logbook_pub = self._node.create_publisher(String, "/logbook/event", 10)  # ADR-0020
        self._trajectory_pub = self._node.create_publisher(JointTrajectory, f"/{ARM_CONTROLLER}/joint_trajectory", 10)
        self._stop_pub = self._node.create_publisher(String, "/trajectory_execution_event", 10)
        self._list_controllers = self._node.create_client(ListControllers, "/controller_manager/list_controllers")
        self._node.create_timer(1.0, self._poll_graph)
        self._identify_pub = self._node.create_publisher(String, IDENTIFY_REQUEST, 10)
        self._node.create_subscription(String, IDENTIFY_REPLY, self._on_identify_reply, 10)
        self._node.create_subscription(String, "/robot_description_semantic",
                                       lambda msg: self.semantic_received.emit(msg.data), latched)
        self._moveit = None              # ActionClient of move_group, made on the first goal
        self._moveit_handle = None
        self._moving, self._stops = False, 0

        self._param_clients = {}
        self._goal_handle = None
        self._goal_lock = threading.Lock()
        self._last_joint_emit = 0.0

        self._executor = SingleThreadedExecutor()               # every callback is short, and none waits for another
        self._executor.add_node(self._node)
        self._states_executor = SingleThreadedExecutor()
        self._states_executor.add_node(self._states)
        if start:
            self.start()

    def start(self):
        """Listen. After the window has connected its signals: what is sent once (the model, the poses, whether the
        gripper is known) arrives in the first moments, and a signal that nobody hears is lost."""
        self._thread = threading.Thread(target=self._spin, name="rclpy", daemon=True)
        self._thread.start()
        self._states_thread = threading.Thread(target=self._spin_states, name="rclpy_states", daemon=True)
        self._states_thread.start()

    # ---------------------------------------------------------------- ROS thread
    def _spin(self):
        try:
            self._executor.spin()
        except ExternalShutdownException:
            pass

    def _spin_states(self):
        try:
            self._states_executor.spin()
        except ExternalShutdownException:
            pass

    def _on_description(self, msg):
        self.description_received.emit(msg.data)

    def _on_joint_state(self, msg):
        if list(msg.name) == ["gripper"]:  # its own message: must not take the arm's turn
            self.gripper_angle.emit(msg.position[0])
            return
        self._joint_now = dict(zip(msg.name, msg.position))
        in_gazebo = self._joint_now.get("gripper")           # there it comes together with the arm
        now = time.monotonic()
        if now - self._last_joint_emit < 1.0 / JOINT_STATE_MAX_RATE_HZ:
            return
        self._last_joint_emit = now
        if in_gazebo is not None:
            self.gripper_angle.emit(in_gazebo)
        n = len(msg.name)
        vel = list(msg.velocity) + [float("nan")] * (n - len(msg.velocity))
        eff = list(msg.effort) + [float("nan")] * (n - len(msg.effort))
        self.joint_state.emit({name: (msg.position[i], vel[i], eff[i]) for i, name in enumerate(msg.name)})

    def _on_measured(self, msg):
        self._measured, self._measured_at = dict(zip(msg.name, msg.position)), time.monotonic()

    def _on_fault(self, msg):
        """command_gate stopped the arm because it does not follow (ADR-0032)."""
        self._fault = msg.data
        self.moveit_status.emit(f"Σταμάτησε: {msg.data}")

    def _positions(self) -> dict:
        """What the encoders say now. On the real arm only what the Pi measures, and only if it is fresh: /joint_states
        shows 0 for a joint that nobody measures. In simulation, the simulated position."""
        if not self._real:
            return dict(self._joint_now)
        return dict(self._measured) if time.monotonic() - self._measured_at < MEASURED_FRESH_S else {}

    def _on_diagnostics(self, msg):
        self.diagnostics.emit([diagnostic_dict(s) for s in msg.status])

    def _on_identify_reply(self, msg):
        try:
            self.identify_reply.emit(json.loads(msg.data))
        except ValueError:
            self.log.emit(f"αναγνώριση: μη έγκυρη απάντηση {msg.data[:80]}")

    def _poll_graph(self):
        nodes = sorted(_full_name(n, ns) for n, ns in self._node.get_node_names_and_namespaces() if n != STATES_NODE)
        self._real = "/command_gate" in nodes                   # it runs only with hardware:=real
        self.nodes_changed.emit(nodes)
        topics = [
            (name, types, self._node.count_publishers(name), self._node.count_subscribers(name))
            for name, types in sorted(self._node.get_topic_names_and_types())
        ]
        self.graph_changed.emit({"nodes": nodes, "topics": topics})
        self.gripper_ready.emit(self._gripper.server_is_ready())
        if self._moving and self._moveit is not None and not self._moveit.server_is_ready():
            self._done_moving("Το move_group σταμάτησε")       # its answer will never come
        if not self._list_controllers.service_is_ready():
            self.controllers_changed.emit(None)
            return
        future = self._list_controllers.call_async(ListControllers.Request())
        future.add_done_callback(self._on_controllers)

    def _on_controllers(self, future):
        result = future.result()
        if result is not None:
            self.controllers_changed.emit([(c.name, c.state) for c in result.controller])

    # ---------------------------------------------------------------- graph (any thread)
    def node_info(self, full_name: str) -> dict:
        """Publishers, subscriptions, services, clients and actions of a node, with their types."""
        name, namespace = _split_name(full_name)
        n = self._node
        try:
            services = n.get_service_names_and_types_by_node(name, namespace)
            info = {
                "Δημοσιεύει": n.get_publisher_names_and_types_by_node(name, namespace),
                "Συνδρομές": n.get_subscriber_names_and_types_by_node(name, namespace),
                "Actions": [
                    (s[: -len(ACTION_SUFFIX)], [t.replace("_SendGoal", "") for t in types])
                    for s, types in services
                    if s.endswith(ACTION_SUFFIX)
                ],
                "Services": [(s, t) for s, t in services if "/_action/" not in s],
                "Clients": [(s, t) for s, t in n.get_client_names_and_types_by_node(name, namespace) if "/_action/" not in s],
            }
        except Exception as exc:  # node disappeared between listing and query
            return {"Σφάλμα": [(str(exc), [])]}
        return {k: sorted(v) for k, v in info.items()}

    # ---------------------------------------------------------------- parameters (GUI thread starts, ROS thread finishes)
    def _client(self, srv_type, service):
        key = (srv_type, service)
        if key not in self._param_clients:
            self._param_clients[key] = self._node.create_client(srv_type, service)
        return self._param_clients[key]

    def _call(self, srv_type, service, request, on_done, on_error):
        client = self._client(srv_type, service)
        if not client.wait_for_service(timeout_sec=SERVICE_TIMEOUT_S):
            on_error(f"Η υπηρεσία {service} δεν απαντά")
            return

        finished = threading.Event()

        def done(future):
            if finished.is_set() or future.cancelled():
                return
            finished.set()
            exc = future.exception()
            on_error(str(exc)) if exc else on_done(future.result())

        future = client.call_async(request)
        future.add_done_callback(done)

        def give_up():
            # DDS can drop a response to a client that was just created ("failed to send response
            # (timeout)" in the server's log): without this the caller would wait forever.
            if not finished.is_set():
                finished.set()
                future.cancel()
                on_error(f"Η υπηρεσία {service} δεν απάντησε (χάθηκε η απάντηση· ξαναδοκίμασε)")

        timer = threading.Timer(RESPONSE_TIMEOUT_S, give_up)
        timer.daemon = True
        timer.start()

    def request_parameters(self, node: str):
        def fail(msg):
            self.parameters_loaded.emit(node, msg)

        def on_list(result):
            names = sorted(result.result.names)
            self._call(
                DescribeParameters, f"{node}/describe_parameters", DescribeParameters.Request(names=names),
                lambda d: on_describe(names, d.descriptors), fail,
            )

        def on_describe(names, descriptors):
            self._call(
                GetParameters, f"{node}/get_parameters", GetParameters.Request(names=names),
                lambda g: self.parameters_loaded.emit(
                    node, [self._param_dict(n, d, v) for n, d, v in zip(names, descriptors, g.values)]
                ),
                fail,
            )

        threading.Thread(
            target=self._call,
            args=(ListParameters, f"{node}/list_parameters", ListParameters.Request(depth=0), on_list, fail),
            daemon=True,
        ).start()

    @staticmethod
    def _param_dict(name, descriptor, value):
        item = {
            "name": name,
            "type": PARAM_TYPES.get(value.type, "other"),
            "value": parameter_value_to_python(value),
            "description": descriptor.description,
            "read_only": descriptor.read_only,
            "min": None,
            "max": None,
        }
        if descriptor.integer_range:
            item["min"], item["max"] = descriptor.integer_range[0].from_value, descriptor.integer_range[0].to_value
        elif descriptor.floating_point_range:
            r = descriptor.floating_point_range[0]
            item["min"], item["max"] = r.from_value, r.to_value
        return item

    def set_parameters(self, node: str, values: dict):
        """values: {name: python value of the parameter's own type}. Each is accepted or rejected by the node."""
        names = list(values)
        request = SetParameters.Request(parameters=[Parameter(n, value=v).to_parameter_msg() for n, v in values.items()])
        threading.Thread(
            target=self._call,
            args=(
                SetParameters, f"{node}/set_parameters", request,
                lambda r: self.parameters_set.emit(
                    node, [(n, res.successful, res.reason) for n, res in zip(names, r.results)]
                ),
                lambda msg: self.parameters_set.emit(node, [(n, False, msg) for n in names]),
            ),
            daemon=True,
        ).start()

    def set_parameters_atomically(self, node: str, values: dict):
        """All or none: the node validates them together (e.g. two joints exchanging encoders)."""
        names = list(values)
        request = SetParametersAtomically.Request(
            parameters=[Parameter(n, value=v).to_parameter_msg() for n, v in values.items()]
        )
        threading.Thread(
            target=self._call,
            args=(
                SetParametersAtomically, f"{node}/set_parameters_atomically", request,
                lambda r: self.parameters_set.emit(
                    node, [(n, r.result.successful, r.result.reason) for n in names]
                ),
                lambda msg: self.parameters_set.emit(node, [(n, False, msg) for n in names]),
            ),
            daemon=True,
        ).start()

    def identify(self, request: dict):
        """One request to the Pi's identification mode (arm_pi_driver/identify.py)."""
        self._identify_pub.publish(String(data=json.dumps(request, ensure_ascii=False)))

    def call_trigger(self, service: str):
        threading.Thread(
            target=self._call,
            args=(
                Trigger, service, Trigger.Request(),
                lambda r: self.service_result.emit(service, r.success, r.message),
                lambda msg: self.service_result.emit(service, False, msg),
            ),
            daemon=True,
        ).start()

    # ---------------------------------------------------------------- commands (GUI thread)
    def log_event(self, event: dict):
        """One entry for the logbook (arm_logbook node, ADR-0020)."""
        self._logbook_pub.publish(String(data=json.dumps(event, ensure_ascii=False)))

    def send_joint_goal(self, targets: dict, duration_s: float):
        """Move the given joints (SI units) to their targets in duration_s, all arriving together."""
        if not self._action.server_is_ready():
            self.goal_status.emit(f"Ο {ARM_CONTROLLER} δεν είναι διαθέσιμος")
            return
        point = JointTrajectoryPoint(positions=[float(v) for v in targets.values()])
        point.time_from_start = Duration(sec=int(duration_s), nanosec=int((duration_s % 1.0) * 1e9))
        goal = FollowJointTrajectory.Goal()
        goal.trajectory = JointTrajectory(joint_names=list(targets), points=[point])
        self.goal_status.emit(f"Αποστολή κίνησης ({duration_s:.1f} s)…")
        self._action.send_goal_async(goal).add_done_callback(self._on_goal_response)

    def send_gripper_goal(self, angle: float):
        """Gripper to an angle (radians, 0 = closed)."""
        if not self._gripper.server_is_ready():
            self.gripper_status.emit(f"Ο {GRIPPER_CONTROLLER} δεν είναι διαθέσιμος")
            return
        goal = GripperCommand.Goal()
        goal.command.position = float(angle)
        self.gripper_status.emit("Η αρπάγη κινείται…")
        self._gripper.send_goal_async(goal).add_done_callback(self._on_gripper_response)

    def _on_gripper_response(self, future):
        handle = future.result()
        if handle is None or not handle.accepted:
            self.gripper_status.emit("Η αρπάγη δεν δέχτηκε τον στόχο (άγνωστη γωνία, ή κινείται ήδη)")
            return
        handle.get_result_async().add_done_callback(self._on_gripper_result)

    def _on_gripper_result(self, future):
        result = future.result().result
        angle = f"{math.degrees(result.position):.1f}°"
        if result.reached_goal:
            text = f"Η αρπάγη έφτασε: {angle}"
        elif result.stalled:
            text = f"Η αρπάγη σταμάτησε στις {angle} (αντικείμενο ή όριο)"
        else:
            text = f"Η κίνηση της αρπάγης διακόπηκε στις {angle}"
        self.gripper_status.emit(text)

    def move_with_moveit(self, goal: dict):
        """A goal of moveit_goals → move_group plans (with collision checking), we check the limits, it executes."""
        from moveit_msgs.action import ExecuteTrajectory, MoveGroup

        if self._moveit is None:
            self._moveit = ActionClient(self._node, MoveGroup, "/move_action")
            self._execute = ActionClient(self._node, ExecuteTrajectory, "/execute_trajectory")
            self._moveit.wait_for_server(timeout_sec=1.0)       # just made: it has not met move_group yet
        if not self._moveit.server_is_ready():
            self.moveit_status.emit("Το move_group δεν είναι διαθέσιμο (bringup με moveit:=true;)")
            return
        with self._goal_lock:
            if self._moving:
                self.moveit_status.emit("Τρέχει ήδη κίνηση· πρώτα STOP ή περίμενε")
                return
            self._moving = True
            stops = self._stops
            self._fault = ""
        limits = goal.get("limits", {})
        if goal["kind"] == "joints":
            self.moveit_status.emit("Σχεδιασμός…")
            self._plan(self._joint_request(goal["joints"], goal["speed"], limits), limits, stops, [])
        else:
            x, y, z = goal["xyz"]
            self.moveit_status.emit(f"Σχεδιασμός: εργαλείο στο ({x:.3f}, {y:.3f}, {z:.3f}) m…")
            self._find_poses(self._point_request(goal), goal, stops, [], moveit_goals.POSE_TRIES)

    @staticmethod
    def _request(speed: float, constraints):
        from moveit_msgs.action import MoveGroup

        goal = MoveGroup.Goal()
        goal.request.group_name = moveit_goals.GROUP
        goal.request.max_velocity_scaling_factor = speed
        goal.request.max_acceleration_scaling_factor = speed
        goal.request.start_state.is_diff = True                # from where the arm is now
        goal.request.goal_constraints.append(constraints)
        goal.planning_options.plan_only = True                 # looked at first, executed after (_on_plan)
        goal.planning_options.planning_scene_diff.is_diff = True
        goal.planning_options.planning_scene_diff.robot_state.is_diff = True
        return goal

    def _joint_request(self, joints: dict, speed: float, limits: dict):
        """Straight from here to there in the joints (Pilz PTP), or not at all."""
        from moveit_msgs.msg import Constraints, JointConstraint

        tolerance = moveit_goals.JOINT_TOLERANCE_RAD
        goal = self._request(speed, Constraints(joint_constraints=[
            JointConstraint(joint_name=name, position=_inside(value, limits.get(name)), tolerance_above=tolerance,
                            tolerance_below=tolerance, weight=1.0) for name, value in joints.items()]))
        goal.request.pipeline_id, goal.request.planner_id = "pilz_industrial_motion_planner", "PTP"
        goal.request.num_planning_attempts, goal.request.allowed_planning_time = 1, 5.0
        return goal

    def _point_request(self, goal: dict):
        from geometry_msgs.msg import Pose
        from moveit_msgs.msg import BoundingVolume, Constraints, PositionConstraint
        from shape_msgs.msg import SolidPrimitive

        region = BoundingVolume()
        region.primitives.append(SolidPrimitive(type=SolidPrimitive.SPHERE,
                                                dimensions=[moveit_goals.POSITION_TOLERANCE_M]))
        pose = Pose()
        pose.position.x, pose.position.y, pose.position.z = goal["xyz"]
        pose.orientation.w = 1.0
        region.primitive_poses.append(pose)
        position = PositionConstraint(link_name=moveit_goals.TOOL_LINK, constraint_region=region, weight=1.0)
        position.header.frame_id = moveit_goals.FRAME
        request = self._request(goal["speed"], Constraints(position_constraints=[position]))
        request.request.pipeline_id = "ompl"
        request.request.num_planning_attempts, request.request.allowed_planning_time = 1, 2.0
        return request

    def _plan(self, request, limits: dict, stops: int, others: list):
        """others: goals to try if this one cannot be reached."""
        self._moveit.send_goal_async(request).add_done_callback(
            lambda f: self._on_moveit_response(f, "Σχεδιασμός", lambda r: self._on_plan(r, limits, stops, others), stops))

    def _find_poses(self, request, goal: dict, stops: int, found: list, tries: int):
        """A point can be reached in many ways: ask for some poses, keep those inside the limits, go straight to the
        one that moves the joints least (the planner's own path to it may wander, so it is not executed)."""
        def on_pose(response):
            if self._stops != stops:
                self._done_moving("Ακυρώθηκε πριν κινηθεί")
                return
            code = response.result.error_code.val if response is not None else -6
            if code == 1:
                path = response.result.planned_trajectory.joint_trajectory
                pose = moveit_goals.pose_inside(list(path.joint_names), [list(p.positions) for p in path.points],
                                                goal.get("limits", {}))
                if pose is not None:
                    found.append(pose)
            # no pose at all (not «outside the limits») takes the planner 2 s to say: it counts for three
            left = tries if code == 1 else tries - 2
            enough = len(found) >= moveit_goals.POSES_WANTED or left <= 1
            if not enough:
                self._find_poses(request, goal, stops, found, left - 1)
            elif not found:
                self._done_moving("Δεν κινήθηκε: δεν βρέθηκε στάση για αυτό το σημείο, μέσα στα όρια και χωρίς σύγκρουση")
            else:
                found.sort(key=lambda f: f[0])
                requests = [self._joint_request(pose, goal["speed"], goal.get("limits", {})) for _cost, pose in found]
                self._plan(requests[0], goal.get("limits", {}), stops, requests[1:])

        self._moveit.send_goal_async(request).add_done_callback(
            lambda f: self._on_moveit_response(f, "Σχεδιασμός", on_pose, stops))

    def _done_moving(self, text: str):
        with self._goal_lock:
            self._moveit_handle, self._moving = None, False
        self.moveit_status.emit(text)

    def _on_moveit_response(self, future, what: str, on_result, stops: int):
        handle = future.result()
        if handle is None or not handle.accepted:
            self._done_moving(f"{what}: απορρίφθηκε")
            return
        with self._goal_lock:
            self._moveit_handle = handle
            stopped = self._stops != stops
        if stopped:                                            # STOP came before the answer
            handle.cancel_goal_async()
        handle.get_result_async().add_done_callback(lambda f: on_result(f.result()))

    def _on_plan(self, response, limits: dict, stops: int, others: list):
        """A plan came back: executed only if it stays inside the limits and nobody pressed STOP meanwhile."""
        from moveit_msgs.action import ExecuteTrajectory

        if response is None or response.result.error_code.val != 1:
            if others and self._stops == stops:
                self._plan(others[0], limits, stops, others[1:])
                return
            error = response.result.error_code if response is not None else None
            self._done_moving("Ακυρώθηκε πριν κινηθεί" if self._stops != stops else
                              f"Δεν κινήθηκε: {moveit_goals.refusal(error.val, error.message) if error else 'χωρίς απάντηση'}")
            return
        path = response.result.planned_trajectory
        why = moveit_goals.outside_limits(list(path.joint_trajectory.joint_names),
                                          [list(p.positions) for p in path.joint_trajectory.points], limits)
        if why:
            self._done_moving(f"Δεν κινήθηκε: {why}, έξω από τα όρια του arm.yaml")
            return
        if not self._execute.server_is_ready():
            self._done_moving("Δεν κινήθηκε: το move_group δεν εκτελεί")
            return
        with self._goal_lock:
            if self._stops != stops:
                stopped = True
            else:
                stopped, sent = False, self._execute.send_goal_async(ExecuteTrajectory.Goal(trajectory=path))
        if stopped:
            self._done_moving("Ακυρώθηκε πριν κινηθεί")
            return
        self.moveit_status.emit("Κινείται…")
        sent.add_done_callback(lambda f: self._on_moveit_response(f, "Κίνηση",
                                                                   lambda r: self._on_executed(r, stops, path), stops))

    def _on_executed(self, response, stops: int, path):
        code = response.result.error_code.val if response is not None else -6
        if self._stops != stops:
            self._done_moving("STOP: η κίνηση σταμάτησε")
            return
        if self._fault:
            self._done_moving(f"Σταμάτησε: {self._fault}")
        elif code != 1:
            self._done_moving(f"Η κίνηση σταμάτησε: {moveit_goals.error_text(code)}")
        else:                                                  # the time is over: now ask the encoders
            threading.Thread(target=self._check_arrival, args=(path.joint_trajectory, stops), daemon=True).start()

    def _check_arrival(self, path, stops: int):
        target = dict(zip(path.joint_names, path.points[-1].positions)) if path.points else {}
        end = time.monotonic() + SETTLE_S
        while True:
            arrived, text = moveit_goals.arrival(target, self._positions())
            if arrived or self._fault or self._stops != stops or time.monotonic() > end or not rclpy.ok():
                break
            time.sleep(0.05)
        if self._stops != stops:
            text = "STOP: η κίνηση σταμάτησε"
        elif self._fault:
            text = f"Σταμάτησε: {self._fault}"
        self._done_moving(text)

    def stop(self):
        """Software stop: cancel the running trajectory; the controller holds the current position.
        This is NOT a safety function: the hardware E-stop cuts the servo power."""
        with self._goal_lock:
            handle, self._goal_handle = self._goal_handle, None
            moveit, self._moveit_handle = self._moveit_handle, None
            self._stops += 1                                    # a plan that comes back later is not executed
        if moveit is not None:
            moveit.cancel_goal_async()                  # move_group stops executing its plan
        if handle is not None:
            handle.cancel_goal_async()
        if self._gripper_cancel.service_is_ready():      # an empty id: every goal of the gripper, whoever sent it
            self._gripper_cancel.call_async(CancelGoal.Request())
        # A cancel that reaches move_group while it is only starting to execute is lost: ask until the move has ended.
        if self._moving:
            threading.Thread(target=self._keep_stopping, args=(self._stops,), daemon=True).start()
        # An empty trajectory also makes the controller stop and hold (covers goals sent by others).
        self._trajectory_pub.publish(JointTrajectory())
        self.goal_status.emit("STOP: η κίνηση ακυρώθηκε")
        self.log.emit("STOP από τον χρήστη")

    def _keep_stopping(self, stops: int):
        end = time.monotonic() + STOP_REPEAT_S
        while self._moving and self._stops == stops and time.monotonic() < end and rclpy.ok():
            with self._goal_lock:
                handle = self._moveit_handle
            if handle is not None:
                handle.cancel_goal_async()
            self._stop_pub.publish(String(data="stop"))         # move_group: stop executing, whoever asked for it
            self._trajectory_pub.publish(JointTrajectory())
            time.sleep(0.05)

    def shutdown(self):
        self._states_executor.shutdown()
        self._executor.shutdown()
        self._states.destroy_node()
        self._node.destroy_node()
        if rclpy.ok():
            rclpy.shutdown()

    # ---------------------------------------------------------------- action callbacks (ROS thread)
    def _on_goal_response(self, future):
        handle = future.result()
        if handle is None or not handle.accepted:
            self.goal_status.emit("Η κίνηση απορρίφθηκε από τον controller")
            return
        with self._goal_lock:
            self._goal_handle = handle
        self.goal_status.emit("Σε κίνηση…")
        handle.get_result_async().add_done_callback(self._on_result)

    def _on_result(self, future):
        response = future.result()
        status = response.status if response is not None else GoalStatus.STATUS_UNKNOWN
        text = {
            GoalStatus.STATUS_SUCCEEDED: "Η κίνηση ολοκληρώθηκε",
            GoalStatus.STATUS_CANCELED: "Η κίνηση ακυρώθηκε",
            GoalStatus.STATUS_ABORTED: "Η κίνηση διακόπηκε από τον controller",
        }.get(status, f"Η κίνηση τερμάτισε (κατάσταση {status})")
        if response is not None and response.result.error_code != 0:
            text += f": {response.result.error_string or response.result.error_code}"
        self.goal_status.emit(text)
