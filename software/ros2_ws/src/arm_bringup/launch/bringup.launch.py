"""Start the arm's control stack on the selected hardware (docs/decisions/0016).

Usage:
    ros2 launch arm_bringup bringup.launch.py                      # mock hardware + RViz
    ros2 launch arm_bringup bringup.launch.py hardware:=gazebo     # Gazebo Harmonic + RViz
    ros2 launch arm_bringup bringup.launch.py hardware:=real       # the arm: arm_pi_driver on the Pi (ADR-0024)
    ros2 launch arm_bringup bringup.launch.py moveit:=false        # without MoveIt (move_group, ADR-0025)
    ros2 launch arm_bringup bringup.launch.py rviz:=false gui:=false   # no windows (Arm Studio opens them itself
                                                                       # with rviz.launch.py / gazebo_gui.launch.py)

Everything above ros2_control (controllers, GUI, MoveIt) is identical for every hardware.
"""

from launch import LaunchDescription
from launch.actions import (
    AppendEnvironmentVariable,
    DeclareLaunchArgument,
    ExecuteProcess,
    IncludeLaunchDescription,
    LogInfo,
    OpaqueFunction,
    RegisterEventHandler,
)
from launch.event_handlers import OnProcessExit
from launch.launch_description_sources import PythonLaunchDescriptionSource
from launch.substitutions import Command, LaunchConfiguration
from launch_ros.actions import Node
from launch_ros.parameter_descriptions import ParameterValue
from launch_ros.substitutions import FindPackageShare

SUPPORTED_HARDWARE = ("mock", "gazebo", "real")
CONTROLLERS = ("joint_state_broadcaster", "arm_controller")
REAL_STATES_TOPIC = "/base/joint_states"  # same as arm.ros2_control.xacro


def _spawner(name, sim):
    return Node(
        package="controller_manager",
        executable="spawner",
        arguments=[name, "--controller-manager", "/controller_manager", "--controller-manager-timeout", "60"],
        parameters=[{"use_sim_time": sim}],
        output="screen",
    )


def _after_first_state(action):
    """Start `action` only once the arm has reported its position (ADR-0024).

    The trajectory controller holds the position it reads when it starts. Before the first
    /base/joint_states the plugin reads 0 for every joint, so starting earlier would send the
    real arm to zero: a sudden move. `ros2 topic echo --once` exits on the first message."""
    wait = ExecuteProcess(cmd=["ros2", "topic", "echo", "--once", REAL_STATES_TOPIC], output="log")
    return [
        LogInfo(msg=f"arm_controller: περιμένει την πρώτη θέση από το {REAL_STATES_TOPIC} (Pi)…"),
        wait,
        RegisterEventHandler(OnProcessExit(target_action=wait, on_exit=[action])),
    ]


def _stack(context):
    hardware = LaunchConfiguration("hardware").perform(context)
    if hardware not in SUPPORTED_HARDWARE:
        raise RuntimeError(
            f"hardware:={hardware} is not supported yet; choose one of {', '.join(SUPPORTED_HARDWARE)}"
        )
    sim = hardware == "gazebo"

    description_share = FindPackageShare("arm_description").perform(context)
    bringup_share = FindPackageShare("arm_bringup").perform(context)
    controllers_file = f"{bringup_share}/config/controllers.yaml"
    # -s: simulation server only; the window is then a separate program that can be closed and reopened.
    gz_server_only = "" if LaunchConfiguration("gui").perform(context).lower() in ("true", "1") else "-s "

    robot_description = ParameterValue(
        Command(
            [
                "xacro ",
                f"{description_share}/urdf/arm.urdf.xacro",
                f" hardware:={hardware}",
                f" table:={'false' if sim else 'true'}",  # Gazebo has its own ground; MoveIt always has the table
                f" physics:={'true' if sim else 'false'}",  # light shapes for Gazebo; MoveIt has the precise ones
                f" controllers_file:={controllers_file}",
            ]
        ),
        value_type=str,
    )

    actions = [
        # Servo calibration and safety limits (ADR-0017): same node on every hardware, editable from Arm Studio.
        Node(package="arm_calibration", executable="calibration_node", output="screen"),
        # Logbook (ADR-0020). The last position is kept only for the real arm: a simulated
        # position must never become the start-up reference of the real one.
        Node(
            package="arm_logbook",
            executable="logbook_node",
            output="screen",
            parameters=[{"track_position": hardware == "real"}],
        ),
        Node(
            package="robot_state_publisher",
            executable="robot_state_publisher",
            parameters=[{"robot_description": robot_description, "use_sim_time": sim}],
            output="screen",
        ),
    ]

    if sim:
        # Gazebo loads controller_manager itself (gz_ros2_control plugin in the URDF).
        actions += [
            # Let Gazebo resolve package://arm_description/... meshes.
            AppendEnvironmentVariable("GZ_SIM_RESOURCE_PATH", f"{description_share}/.."),
            IncludeLaunchDescription(
                PythonLaunchDescriptionSource(
                    [FindPackageShare("ros_gz_sim").perform(context), "/launch/gz_sim.launch.py"]
                ),
                launch_arguments={"gz_args": f"-r {gz_server_only}-v 2 {bringup_share}/worlds/arm_world.sdf"}.items(),
            ),
            Node(
                package="ros_gz_sim",
                executable="create",
                arguments=["-topic", "robot_description", "-name", "robotic_arm"],
                output="screen",
            ),
            Node(
                package="ros_gz_bridge",
                executable="parameter_bridge",
                arguments=["/clock@rosgraph_msgs/msg/Clock[gz.msgs.Clock"],
                output="screen",
            ),
        ]
    else:
        actions.append(
            Node(
                package="controller_manager",
                executable="ros2_control_node",
                parameters=[controllers_file],
                # controller_manager reads the URDF from the topic published by robot_state_publisher.
                remappings=[("~/robot_description", "/robot_description")],
                output="screen",
            )
        )

    actions.append(Node(package="arm_bringup", executable="gripper_controller.py", output="screen",
                        parameters=[{"mode": hardware, "use_sim_time": sim}]))
    if sim:
        actions.append(_spawner("gripper_position_controller", sim))
    if hardware == "real":  # what ros2_control sends reaches the Pi only through the gate (ADR-0028)
        actions.append(Node(package="arm_bringup", executable="command_gate.py", output="screen"))
    actions.append(_spawner("joint_state_broadcaster", sim))
    if hardware == "real":
        actions += _after_first_state(_spawner("arm_controller", sim))
    else:
        actions.append(_spawner("arm_controller", sim))

    moveit = LaunchConfiguration("moveit").perform(context).lower() == "true"
    rviz = LaunchConfiguration("rviz").perform(context).lower() == "true"
    if moveit:
        # move_group, and RViz with the MotionPlanning panel (ADR-0025)
        actions.append(
            IncludeLaunchDescription(
                PythonLaunchDescriptionSource(
                    [FindPackageShare("arm_moveit_config").perform(context), "/launch/moveit.launch.py"]
                ),
                launch_arguments={
                    "hardware": hardware,
                    "use_sim_time": str(sim).lower(),
                    "move_group": "true",
                    "rviz": str(rviz).lower(),
                }.items(),
            )
        )
    elif rviz:
        actions.append(
            Node(
                package="rviz2",
                executable="rviz2",
                arguments=["-d", f"{description_share}/rviz/display.rviz"],
                parameters=[{"use_sim_time": sim}],
            )
        )
    return actions


def generate_launch_description():
    return LaunchDescription(
        [
            DeclareLaunchArgument(
                "hardware",
                default_value="mock",
                description="Hardware behind ros2_control: mock | gazebo | real (the Pi, ADR-0024).",
            ),
            DeclareLaunchArgument("rviz", default_value="true", description="Open RViz."),
            DeclareLaunchArgument("moveit", default_value="true", description="Start MoveIt 2 (move_group)."),
            DeclareLaunchArgument("gui", default_value="true", description="Open the Gazebo window (hardware:=gazebo)."),
            OpaqueFunction(function=_stack),
        ]
    )
