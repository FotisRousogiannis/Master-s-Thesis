"""Builds the whole window with a fake ROS bridge (no ROS needed) and drives it like a user would."""

import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
qt = pytest.importorskip("arm_gui.qt")
from arm_gui.layouts import Rect  # noqa: E402
from arm_gui.qt import QtCore, QtWidgets, Signal  # noqa: E402

URDF = """<robot name="r"><link name="a"/><link name="b"/><link name="c"/>
  <joint name="j1" type="revolute"><parent link="a"/><child link="b"/>
    <limit lower="-1.5" upper="1.5" effort="10" velocity="0.5"/></joint>
  <joint name="j2" type="revolute"><parent link="b"/><child link="c"/>
    <limit lower="-1.0" upper="1.0" effort="10" velocity="0.5"/></joint></robot>"""


class FakeBridge(QtCore.QObject):
    description_received = Signal(str)
    joint_state = Signal(object)
    controllers_changed = Signal(object)
    nodes_changed = Signal(object)
    goal_status = Signal(str)
    log = Signal(str)
    graph_changed = Signal(object)
    parameters_loaded = Signal(str, object)
    parameters_set = Signal(str, object)
    service_result = Signal(str, bool, str)
    diagnostics = Signal(object)
    identify_reply = Signal(object)
    semantic_received = Signal(str)
    moveit_status = Signal(str)
    gripper_angle = Signal(float)
    gripper_known = Signal(bool)
    gripper_ready = Signal(bool)
    gripper_status = Signal(str)

    def __init__(self):
        super().__init__()
        self.goals, self.stops = [], 0
        self.param_requests, self.param_sets, self.triggers = [], [], []
        self.events = []
        self.identify_requests, self.atomic_sets = [], []
        self.moveit_goals = []
        self.gripper_goals = []

    def send_gripper_goal(self, angle):
        self.gripper_goals.append(angle)

    def identify(self, request):
        self.identify_requests.append(request)

    def set_parameters_atomically(self, node, values):
        self.atomic_sets.append((node, values))

    def log_event(self, event):
        self.events.append(event)

    def node_info(self, name):
        return {"Δημοσιεύει": [("/joint_states", ["sensor_msgs/msg/JointState"])], "Συνδρομές": []} if name else {}

    def request_parameters(self, node):
        self.param_requests.append(node)

    def set_parameters(self, node, values):
        self.param_sets.append((node, values))

    def call_trigger(self, service):
        self.triggers.append(service)

    def send_joint_goal(self, targets, duration):
        self.goals.append((targets, duration))

    def move_with_moveit(self, goal):
        self.moveit_goals.append(goal)

    def stop(self):
        self.stops += 1


class FakeProcesses(QtCore.QObject):
    output = Signal(str, str)
    running_changed = Signal(str, bool)

    def __init__(self):
        super().__init__()
        self.started, self.alive = [], set()

    @property
    def running(self):
        return bool(self.alive)

    @running.setter
    def running(self, value):
        assert not value
        self.alive.clear()

    def is_running(self, name):
        return name in self.alive

    def start(self, name, program, args):
        self.started.append([program, *args])
        self.alive.add(name)
        self.running_changed.emit(name, True)

    def stop(self, name):
        if name in self.alive:
            self.alive.discard(name)
            self.running_changed.emit(name, False)

    def any_running(self):
        return self.running

    def stop_all(self, wait_ms=0):
        self.alive.clear()


class FakePlacer:
    available = True

    def __init__(self):
        self.moves = []
        self.open = {}

    def windows(self):
        return self.open

    def move(self, win_id, rect):
        self.moves.append((win_id, rect))
        return True


@pytest.fixture
def app():
    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


@pytest.fixture
def window(app, tmp_path, monkeypatch):
    from arm_gui.main_window import MainWindow

    monkeypatch.setenv("ARM_DATA_DIR", str(tmp_path / "data"))    # never the real .local (calibration progress…)
    w = MainWindow(FakeBridge(), FakeProcesses(), FakePlacer(), str(tmp_path / "settings.ini"))
    w.show()
    yield w
    w._processes.running = False
    w.close()


def test_joint_rows_are_built_from_the_urdf_and_send_a_goal(window):
    b, joints = window._bridge, window.joints
    b.description_received.emit(URDF)
    assert list(joints.joints) == ["j1", "j2"]
    joints._rows["j1"].spin.setValue(30.0)
    joints.send()
    b.nodes_changed.emit(["/move_group"])
    joints.send()
    assert b.moveit_goals == [] and not joints._send.isEnabled()           # nobody knows where the arm is
    b.joint_state.emit({"j1": (0.0, 0.0, 0.0), "j2": (0.1, 0.0, 0.0)})
    joints.send()
    goal = b.moveit_goals[-1]
    assert goal["joints"]["j1"] == pytest.approx(0.5236, abs=1e-3)
    assert goal["joints"]["j2"] == 0.1                                     # untouched: stays where it is
    assert goal["speed"] == 0.3 and set(goal["limits"]) == {"j1", "j2"}
    joints._rows["j2"].spin.setValue(-5.0)
    joints.send_joint("j2")                                                # one joint: the other's target waits
    goal = b.moveit_goals[-1]["joints"]
    assert goal["j1"] == 0.0 and goal["j2"] == pytest.approx(-0.0873, abs=1e-3)
    b.nodes_changed.emit(["/arm_gui"])                                     # MoveIt is gone: nothing unchecked is sent
    count = len(b.moveit_goals)
    joints.send_joint("j2")
    assert len(b.moveit_goals) == count and "MoveIt" in joints.why.text()


def test_motion_page_shows_its_buttons_whole(window):
    from arm_gui.qt import QtCore, QtWidgets
    window._fit_timer.stop()
    b, joints = window._bridge, window.joints
    b.description_received.emit(URDF)
    for size in ((1877, 940), (1366, 700)):
        window.resize(*size)
        window.show_section("run")
        QtWidgets.QApplication.processEvents()
        speed = window.moveit.speed
        place = speed.mapTo(window, QtCore.QPoint(0, speed.height()))
        assert speed.isVisible() and 0 < place.y() < window.messages.mapTo(window, QtCore.QPoint(0, 0)).y()
        for button in (joints._rows["j1"].button, joints._sync, window.moveit.move_tool):
            area = next(p for p in _parents(button) if isinstance(p, QtWidgets.QScrollArea)).viewport()
            right = button.mapTo(area, QtCore.QPoint(button.width(), 0)).x()
            assert right <= area.width() and button.width() >= button.minimumSizeHint().width()


def _parents(widget):
    while widget is not None:
        widget = widget.parentWidget()
        yield widget


def test_targets_follow_the_arm_until_they_are_touched(window):
    b, joints = window._bridge, window.joints
    b.description_received.emit(URDF)
    b.joint_state.emit({"j1": (0.2, 0.0, 0.0), "j2": (0.1, 0.0, 0.0)})
    assert joints._rows["j1"].spin.value() == pytest.approx(11.5) and joints.targets() == {}
    joints._rows["j1"].spin.setValue(20.0)
    b.joint_state.emit({"j1": (0.25, 0.0, 0.0), "j2": (0.15, 0.0, 0.0)})
    assert joints._rows["j1"].spin.value() == 20.0 and joints._rows["j2"].spin.value() == pytest.approx(8.6)
    assert list(joints.targets()) == ["j1"]
    joints.sync_to_current()
    assert joints.targets() == {} and joints._rows["j1"].spin.value() == pytest.approx(14.3)
    b.joint_state.emit({"j1": (float("nan"), 0.0, 0.0)})                   # not a number: not a position
    assert joints.current()["j1"] == 0.25


def test_a_path_outside_the_limits_is_refused():
    from arm_gui.moveit_goals import outside_limits
    limits = {"joint_1": (-0.5, 0.9)}
    assert outside_limits(["joint_1"], [[0.0], [0.8]], limits) == ""
    assert "Joint 1" in outside_limits(["joint_1"], [[0.0], [1.2], [0.8]], limits)      # also in the middle
    assert outside_limits(["joint_1"], [[1.2], [0.8]], limits) == ""                    # starts outside: may come back
    assert outside_limits(["joint_1"], [[1.2], [1.4]], limits) != ""
    from arm_gui.moveit_goals import pose_inside, refusal
    from arm_gui.ros_bridge import _inside
    assert pose_inside(["joint_1"], [[0.0], [0.5]], limits) == (0.5, {"joint_1": 0.5})
    assert pose_inside(["joint_1"], [[0.0], [1.5]], limits) is None
    assert "χτυπούσε" in refusal(99999, "PlanningResponseAdapter 'ValidateSolution' failed")
    assert _inside(0.9, (-0.5, 0.9)) < 0.9 and _inside(1.4, (-0.5, 0.9)) == 1.4     # really outside: refused, not moved


def test_arm_view_shows_angles_targets_and_its_labels_do_not_overlap(app):
    import math
    from arm_gui.panels.arm_view import ArmView, LABELLED
    from arm_gui.panels.calibration_widgets import ArmPreview
    view = ArmView()
    view.load_model(wait=True)
    if not ArmPreview._model:
        pytest.skip("arm_description not found")
    for size in ((900, 700), (540, 480)):
        view.resize(*size)
        for pose in ({}, {n: 0.0 for n in LABELLED}, {"joint_2": -1.2, "joint_3": 1.4, "joint_5": -0.8}):
            view.set_state(pose, {"joint_1": 0.5})
            view._refresh()
            view.grab()
            rects = [r for _spot, r in view.label_places().values()]
            assert len(rects) == 7 and all(view.rect().contains(r.toAlignedRect()) for r in rects)
            assert not any(a.intersects(b) for i, a in enumerate(rects) for b in rects[:i])
    before = view.grab().toImage()
    view.set_state({n: 0.0 for n in LABELLED} | {"joint_2": math.radians(30)}, {})
    view._refresh()
    assert view.grab().toImage() != before


def test_stop_button_and_escape_reach_the_bridge(window):
    window.stop_button.click()
    assert window._bridge.stops == 1


def test_start_runs_bringup_without_windows_and_opens_them_separately(window):
    window.system._hardware.setCurrentIndex(1)  # gazebo
    window.system._start.click()
    launch = ["ros2", "launch", "arm_bringup"]
    assert window._processes.started == [
        [*launch, "bringup.launch.py", "hardware:=gazebo", "rviz:=false", "gui:=false"],
        [*launch, "rviz.launch.py", "use_sim_time:=true"],
        [*launch, "gazebo_gui.launch.py"],
    ]
    assert not window.system._start.isEnabled()


def test_windows_open_and_close_without_stopping_the_system(window):
    system, procs = window.system, window._processes
    rviz, gazebo = system._windows["rviz"], system._windows["gazebo"]
    assert not rviz.isEnabled()  # nothing to show before the system runs
    system._auto_open.setChecked(False)
    system._start.click()  # mock
    assert procs.alive == {"system"} and rviz.isEnabled() and not gazebo.isEnabled()

    rviz.click()
    assert procs.started[-1][-2:] == ["rviz.launch.py", "use_sim_time:=false"] and rviz.isChecked()
    procs.stop("rviz")  # the user closed the RViz window itself
    assert not rviz.isChecked() and procs.alive == {"system"}

    rviz.click()
    system._stop.click()  # stopping the system closes its windows
    assert procs.alive == set() and not rviz.isChecked() and not rviz.isEnabled()


def test_real_hardware_is_selectable(window):
    combo = window.system._hardware
    assert combo.itemData(2) == "real" and combo.model().item(2).isEnabled()


def test_external_windows_are_placed_once_when_they_appear(window):
    window.apply_targets({"gazebo": Rect(0, 0, 400, 300), "rviz": Rect(400, 0, 400, 300)}, move_app=False)
    window._placer.open = {"gazebo": ("0x1", Rect(9, 9, 9, 9))}
    window._place_external_windows()
    window._place_external_windows()
    assert [m[0] for m in window._placer.moves] == ["0x1"]


def test_saved_layout_round_trip(window):
    window._targets = {"rviz": Rect(10, 20, 300, 200)}
    window.save_layout("δοκιμή")
    assert "δοκιμή" in window._saved_layout_names()
    window._targets = {}
    window.load_layout("δοκιμή")
    assert "rviz" in window._targets
    window.delete_layout("δοκιμή")
    assert window._saved_layout_names() == []


CAL_PARAMS = [
    {"name": "file", "type": "string", "value": "/x/arm.yaml", "description": "Αρχείο", "read_only": True,
     "min": None, "max": None},
    {"name": "servos.servo_7.neutral_us", "type": "integer", "value": 1600, "description": "Νεκρό σημείο",
     "read_only": False, "min": 500, "max": 2500},
    {"name": "servos.servo_7.description", "type": "string", "value": "καρπός", "description": "Περιγραφή",
     "read_only": False, "min": None, "max": None},
    {"name": "safety.max_duration_s", "type": "double", "value": 3.0, "description": "Διάρκεια",
     "read_only": False, "min": 0.1, "max": 30.0},
    *({"name": f"joints.{j}.zero_deg", "type": "double", "value": 0.0, "description": "Μηδέν",
       "read_only": False, "min": 0.0, "max": 360.0} for j in ("joint_1", "joint_2", "joint_3")),
    *({"name": f"joints.{j}.encoder", "type": "string", "value": f"enc_{j[-1]}", "description": "Encoder",
       "read_only": False, "min": None, "max": None} for j in ("joint_1", "joint_2", "joint_3")),
]


def test_calibration_node_is_opened_automatically_and_edits_are_applied(window):
    b = window._bridge
    b.nodes_changed.emit(["/arm_calibration", "/arm_gui", "/controller_manager"])
    assert b.param_requests == ["/arm_calibration"]
    b.parameters_loaded.emit("/arm_calibration", CAL_PARAMS)
    panel = window.parameters
    editor = panel._editors["servos.servo_7.neutral_us"]
    assert editor.widget.suffix() == " µs" and editor.widget.maximum() == 2500
    assert not panel._editors["file"].widget.isEnabled()  # read-only
    editor.widget.setValue(1605)
    assert panel._apply.isEnabled() and not panel._save.isEnabled()  # apply before saving
    panel.apply()
    assert b.param_sets[-1] == ("/arm_calibration", {"servos.servo_7.neutral_us": 1605})
    b.parameters_set.emit("/arm_calibration", [("servos.servo_7.neutral_us", True, "")])
    assert not panel._apply.isEnabled() and panel._save.isEnabled()
    panel._save.click()
    assert b.triggers == ["/arm_calibration/save"]


def test_encoder_zeros_for_the_ticked_joints_then_reloaded(window):
    b, panel = window._bridge, window.parameters
    b.nodes_changed.emit(["/arm_calibration"])
    b.parameters_loaded.emit("/arm_calibration", CAL_PARAMS)
    assert panel._set_zero.isVisibleTo(panel)
    joints = panel.zero_joints()
    assert joints and all(not j.startswith("servos") for j in joints)
    b.diagnostics.emit([{"name": f"encoder/{joints[0]}", "level": 0, "message": "OK", "hardware_id": "",
                         "values": {"raw_deg": "10.0"}}])
    seen = {}
    choices = [None, joints, [joints[0]]]
    panel.choose_joints = lambda js, states: seen.update(states) or choices.pop(0)
    panel._set_zero.click()  # cancelled: nothing is sent
    assert b.triggers == []
    assert seen[joints[0]] == "ok" and all(seen[j] == "silent" for j in joints[1:])
    panel._set_zero.click()  # every joint: one all-or-none call
    assert b.triggers == ["/arm_calibration/set_zero"]
    panel.show_service_result("/arm_calibration/set_zero", False, "Δεν άλλαξε κανένα μηδέν: joint_1: ο encoder δεν έχει αναφέρει")
    assert "joint_1" in panel._status.text() and b.param_requests == ["/arm_calibration"]
    panel._set_zero.click()  # only the joints that report (before every encoder is connected)
    assert b.triggers[-1] == f"/arm_calibration/set_zero/{joints[0]}"
    panel.show_service_result(f"/arm_calibration/set_zero/{joints[0]}", True, "Νέα μηδενικά: …")
    assert panel._status.text().startswith(f"✔ {joints[0]}:")
    assert b.param_requests == ["/arm_calibration", "/arm_calibration"]  # shows the new zeros
    panel._editors["servos.servo_7.neutral_us"].widget.setValue(1605)
    assert not panel._set_zero.isEnabled()  # unapplied edits first


def test_rejected_parameter_stays_modified_and_shows_the_reason(window):
    b = window._bridge
    b.nodes_changed.emit(["/arm_calibration"])
    b.parameters_loaded.emit("/arm_calibration", CAL_PARAMS)
    window.parameters._editors["safety.max_duration_s"].widget.setValue(5.0)
    window.parameters.apply()
    b.parameters_set.emit("/arm_calibration", [("safety.max_duration_s", False, "εκτός ορίων")])
    assert window.parameters._editors["safety.max_duration_s"].modified
    assert "εκτός ορίων" in window.parameters._status.text()


def test_graph_panel_lists_nodes_topics_and_node_details(window):
    window._bridge.graph_changed.emit({
        "nodes": ["/arm_calibration", "/controller_manager"],
        "topics": [("/joint_states", ["sensor_msgs/msg/JointState"], 1, 2)],
    })
    g = window.graph
    assert g._nodes.count() == 2 and g._topics.rowCount() == 1
    g._nodes.setCurrentRow(1)
    assert g._info.topLevelItem(0).text(0).startswith("Δημοσιεύει")
    g._filter.setText("calib")
    assert g._nodes.count() == 1 and g._topics.rowCount() == 0


def test_theme_can_be_switched_and_is_remembered(window):
    from arm_gui import theme

    window.set_theme("light")
    assert theme.current().name == "light"
    assert window._settings.value("ui/theme") == "light"
    window.set_theme("dark")


def _status(name, level=0, message="", **values):
    return {"name": name, "level": level, "message": message, "hardware_id": "", "values": values}


def test_devices_panel_shows_which_devices_are_active(window):
    b, panel = window._bridge, window.devices
    now = [100.0]
    panel._clock = lambda: now[0]
    params = [
        {"name": f"servos.{s}.channel", "type": "integer", "value": 9, "description": "", "read_only": False,
         "min": 0, "max": 15}
        for s in ("wrist_diff_a", "wrist_diff_b")
    ] + [{"name": "joints.joint_5.encoder", "type": "string", "value": "enc_5", "description": "", "read_only": False,
          "min": None, "max": None},
         {"name": "joints.joint_5.enabled", "type": "bool", "value": True, "description": "", "read_only": False,
          "min": None, "max": None}] + [
        {"name": f"joints.joint_5.servos.{s}", "type": "integer", "value": 1, "description": "", "read_only": False,
         "min": None, "max": None}
        for s in ("wrist_diff_a", "wrist_diff_b")]
    window.parameters._node = "/arm_calibration"
    b.parameters_loaded.emit("/arm_calibration", params)
    assert panel.counts() == {"Servos": (0, 2), "Encoders": (0, 1)}  # configured, never reported
    assert panel.state_of("servo/wrist_diff_a") == "expected"

    b.diagnostics.emit([
        _status("servo/wrist_diff_a", pulse_us="1600"),
        _status("encoder/joint_5", 1, "ασθενής μαγνήτης"),
        _status("sensor/ina219", 2, "δεν απαντά στο I2C"),
        _status("controller_manager: arm_controller"),
    ])
    assert panel.counts() == {"Servos": (1, 2), "Encoders": (1, 1), "Αισθητήρες": (1, 1), "Άλλα": (1, 1)}
    assert [panel.state_of(n) for n in ("servo/wrist_diff_a", "encoder/joint_5", "sensor/ina219")] == [
        "ok", "warn", "error"]
    assert "Servos</b> 1/2" in panel._summary.text()

    now[0] += 10  # reports stopped: the devices stay listed, as silent
    b.diagnostics.emit([_status("servo/wrist_diff_a")])
    assert panel.state_of("servo/wrist_diff_a") == "ok"
    assert panel.state_of("encoder/joint_5") == "silent"
    assert panel.counts()["Encoders"] == (0, 1)

    panel._only_active.setChecked(True)
    shown = [panel._tree.topLevelItem(i).child(j).text(0)
             for i in range(panel._tree.topLevelItemCount()) for j in range(panel._tree.topLevelItem(i).childCount())]
    assert shown == ["wrist_diff_a"]


def test_recording_runs_only_with_the_system_and_is_logged(window, tmp_path, monkeypatch):
    monkeypatch.setenv("ARM_DATA_DIR", str(tmp_path))
    procs, b, rec = window._processes, window._bridge, window.rec_button
    assert not rec.isEnabled()  # nothing to record yet
    window.system._auto_open.setChecked(False)
    window.system._start.click()
    assert rec.isEnabled()

    window.ask_note = lambda: None  # cancelled: nothing starts
    rec.click()
    assert not rec.isChecked() and "record" not in procs.alive

    window.ask_note = lambda: "PID joint_2"
    rec.click()
    assert rec.isChecked() and "record" in procs.alive
    cmd = procs.started[-1]
    assert cmd[:4] == ["ros2", "bag", "record", "-o"] and "/joint_states" in cmd
    path = cmd[4]
    assert path.startswith(str(tmp_path / "recordings")) and (tmp_path / "recordings").is_dir()
    assert b.events[-1]["kind"] == "recording_start" and b.events[-1]["note"] == "PID joint_2"

    procs.stop("system")  # stopping the system also ends the recording
    assert not rec.isChecked() and not rec.isEnabled() and "record" not in procs.alive
    assert b.events[-1] == {"kind": "recording_stop", "path": path}


def test_tools_catalog_is_valid_and_pi_tools_go_through_ssh(tmp_path):
    from arm_gui.tools import PiTarget, command_for, load_catalog
    tools = {t.id: t for t in load_catalog()}
    assert {"driver_logs", "driver_restart", "controllers", "logbook_position"} <= set(tools)
    assert not any("wrist_bench" in t.command for t in tools.values())    # only the driver talks to I2C
    assert tools["driver_restart"].moves and not tools["driver_logs"].moves
    assert command_for(tools["controllers"], PiTarget(), tmp_path) == ("bash", ["-c", "ros2 control list_controllers"])
    with pytest.raises(ValueError):
        command_for(tools["driver_logs"], PiTarget(), tmp_path)  # no Pi configured
    program, args = command_for(tools["driver_logs"], PiTarget("pi.local", "fotis", "Master-s-Thesis"), tmp_path)
    assert program == "ssh" and "BatchMode=yes" in args and "fotis@pi.local" in args
    assert args[-1] == "cd ~/Master-s-Thesis && cd software/pi/docker && docker compose logs --no-color --tail 60"
    assert command_for(tools["driver_logs"], PiTarget("h", "u", "/opt/repo"), tmp_path)[1][-1].startswith(
        "cd /opt/repo && ")


def test_tools_panel_runs_the_selected_tool_and_asks_before_moving(window, tmp_path, monkeypatch):
    monkeypatch.setenv("ARM_DATA_DIR", str(tmp_path))
    panel, procs = window.tools, window._processes
    panel._filter.setText("μηνύματα")
    panel.select("driver_logs")
    assert panel.selected().id == "driver_logs"
    conn = window.connection
    conn._user.setText("")
    conn._on_edited()
    panel.run_selected()  # no Pi user yet: nothing starts
    assert "tool" not in procs.alive and "Σύνδεση" in panel._output.toPlainText()

    conn._host.setText("pi.local")
    conn._user.setText("fotis")
    conn._on_edited()  # set once in the Connection panel, used by the Tools panel
    assert window._settings.value("pi/host") == "pi.local"  # remembered for next time
    panel.run_selected()
    assert procs.started[-1][0] == "ssh" and "tool" in procs.alive and not panel._run.isEnabled()
    procs.output.emit("tool", "arm-pi  | [INFO] ... 50 Hz")
    assert "50 Hz" in panel._output.toPlainText()
    procs.stop("tool")
    assert panel._run.isEnabled()

    panel._filter.setText("")
    panel.select("driver_restart")
    panel.confirm = lambda *_: False
    n = len(procs.started)
    panel.run_selected()
    assert len(procs.started) == n  # moving tool refused
    panel.confirm = lambda *_: True
    panel.run_selected()
    assert procs.started[-1][-1].endswith("docker compose restart")


def test_connection_panel_reports_each_step(window, monkeypatch):
    from arm_gui import link
    panel = window.connection
    panel._run_async = False
    assert panel._host.text() == ""  # found by "Εύρεση και έλεγχος" (UDP discovery)
    monkeypatch.setattr(link, "has_local_address", lambda ip: True)
    monkeypatch.setattr(link, "port_open", lambda ip, port=22, timeout=1.0: False)
    monkeypatch.setattr(link, "find_pi", lambda name="armpi": ("192.168.1.20", "δίκτυο (armpi.local)"))
    monkeypatch.setattr(link, "check_ssh", lambda host, user, d: (True, f"SSH χωρίς κωδικό προς {host}"))
    monkeypatch.setattr(link, "measure_link", lambda host, count, timeout_s: (FakeStats([300_000] * count), ""))
    panel._user.setText("fotis")
    panel._on_edited()
    panel.check_all()
    assert panel._pills["cable"].property("state") == "ok"
    assert panel._pills["pi"].text() == "192.168.1.20" and panel._host.text() == "192.168.1.20"
    assert window.tools.pi.host == "192.168.1.20"  # the Tools panel follows
    assert panel._pills["udp"].property("state") == "ok" and "0 % απώλειες" in panel._texts["udp"].text()
    assert panel._pills["ssh"].property("state") == "ok"

    monkeypatch.setattr(link, "find_pi", lambda name="armpi": (None, ""))
    panel._host.setText("")
    panel._on_edited()
    panel.check_all()
    assert panel._pills["pi"].property("state") == "warn"
    assert "εύρεση UDP" in panel._texts["pi"].text() and panel._pills["udp"].text() == "—"

    calls = []
    monkeypatch.setattr(link, "install_key", lambda h, u, p, d: calls.append((h, u, p)) or (True, "ok"))
    panel._host.setText("10.42.0.2")
    panel._on_edited()
    panel.ask_password = lambda: None  # cancelled
    panel.setup_key()
    panel.ask_password = lambda: "secret"
    panel.setup_key()
    assert calls == [("10.42.0.2", "fotis", "secret")]

    window._bridge.nodes_changed.emit(["/arm_pi_driver", "/arm_gui"])
    assert panel._pills["ros"].property("state") == "ok"


class FakeStats:
    """Stands in for arm_link.stats.LinkStats: rtts in ns, `lost` pings without an answer."""

    def __init__(self, rtts_ns, lost=0):
        self.rtts_ns = list(rtts_ns)
        self.sent_count = len(self.rtts_ns) + lost
        self.pending = set(range(lost))
        self.loss_percent = 100.0 * lost / self.sent_count if self.sent_count else 0.0
        ms = [r / 1e6 for r in self.rtts_ns] or [0.0]
        self.avg_ms, self.max_ms, self.jitter_ms = sum(ms) / len(ms), max(ms), 0.0


def test_connection_panel_measures_the_link(window, monkeypatch):
    from arm_gui import link
    panel = window.connection
    panel._run_async = False
    panel._host.setText("")
    panel._on_edited()
    panel.measure()
    assert panel._pills["udp"].property("state") == "warn"  # no host yet

    panel._host.setText("10.42.0.116")
    panel._on_edited()
    results = iter([
        (FakeStats([170_000, 400_000]), ""),
        (FakeStats([170_000], lost=1), ""),
        (FakeStats([170_000, 25_000_000]), ""),
        (FakeStats([], lost=5), ""),
        (None, link.NO_ARM_LINK),
    ])
    monkeypatch.setattr(link, "measure_link", lambda host, count, timeout_s: next(results))
    states = []
    for _ in range(5):
        panel.measure()
        states.append((panel._pills["udp"].property("state"), panel._pills["udp"].text()))
        assert panel._measure.isEnabled()
    assert states == [("ok", "καλή"), ("warn", "ασταθής"), ("warn", "ασταθής"),
                      ("warn", "δεν απαντά"), ("warn", "όχι")]
    assert "arm_link" in panel._texts["udp"].text()


def test_four_tabs_in_the_top_bar(window):
    assert window.section == "run"
    assert window.nav.count() == 4
    window.show_section("cal")
    assert window.stack.currentWidget().isAncestorOf(window.calibration)
    window.show_section("set")
    assert window.stack.currentWidget().isAncestorOf(window.settings_page)
    tabs = window.calibration.tabs
    assert [tabs.tabText(i) for i in range(tabs.count())][-1] == "Συσκευές"
    assert not hasattr(window.system, "_conn_box")              # no placeholder for the ESP32 link
    assert window.system._start.parent() is not window.system   # mode and start live in the top bar
    window.save_layout("x")
    window.show_section("run")
    window.load_layout("x")
    assert window.section == "set"                                       # the tab is part of a layout


def test_connection_chain_in_the_top_bar(window):
    label = window._chain_label
    assert label.property("state") == "off"
    window._bridge.nodes_changed.emit(["/arm_gui", "/controller_manager"])
    assert label.property("state") == "warn" and "ROS 2" in label.text()
    window._processes.start("system", "ros2", [])
    window._bridge.nodes_changed.emit(["/arm_gui", "/controller_manager", "/arm_pi_driver"])
    assert label.property("state") == "ok"
    assert window.settings_page.node_count.text() == "2 nodes"


def test_driver_starts_and_stops_on_the_pi_over_ssh(window, tmp_path, monkeypatch):
    monkeypatch.setenv("ARM_DATA_DIR", str(tmp_path))
    conn, procs = window.connection, window._processes
    conn._host.setText("")
    conn._user.setText("")
    conn._on_edited()
    conn._driver_start.click()                                 # no Pi yet: nothing runs, the reason is shown
    assert "driver" not in procs.alive and "χρήστη" in conn._texts["ros"].text()
    conn._host.setText("10.42.0.116")
    conn._user.setText("fotis")
    conn._on_edited()
    conn._driver_start.click()
    assert procs.started[-1][0] == "ssh" and procs.started[-1][-1].endswith("docker compose start")
    procs.stop("driver")
    assert "λίγα δευτερόλεπτα" in conn._texts["ros"].text()
    window.confirm = lambda *_: False                          # stopping drops the pulses: asked first
    n = len(procs.started)
    conn._driver_stop.click()
    assert len(procs.started) == n
    window.confirm = lambda *_: True
    conn._driver_stop.click()
    assert procs.started[-1][-1].endswith("docker compose stop")
    window._bridge.nodes_changed.emit(["/arm_pi_driver"])
    assert conn._pills["ros"].property("state") == "ok" and conn._driver_start.isHidden()


def test_node_map_hides_helpers_and_draws_one_arrow_per_pair():
    from arm_gui.panels.node_map import build_map

    info = {
        "/controller_manager": {"Δημοσιεύει": [("/base/joint_commands", []), ("/rosout", [])], "Συνδρομές": []},
        "/arm_pi_driver": {"Δημοσιεύει": [("/base/joint_states", [])], "Συνδρομές": [("/base/joint_commands", [])]},
        "/arm_controller": {"Δημοσιεύει": [("/arm_controller/follow_joint_trajectory/_action/status", [])],
                            "Συνδρομές": [("/base/joint_states", [])]},
        "/arm_gui": {"Δημοσιεύει": [],
                     "Συνδρομές": [("/arm_controller/follow_joint_trajectory/_action/status", []), ("/rosout", [])]},
        "/moveit_123": {"Δημοσιεύει": [("/base/joint_commands", [])], "Συνδρομές": []},
        "/camera": {"Δημοσιεύει": [], "Συνδρομές": []},
    }
    boxes, edges = build_map(list(info), lambda n: info[n])
    names = {b.name for b in boxes}
    assert "/moveit_123" not in names and "/camera" in names
    assert next(b for b in boxes if b.name == "/arm_pi_driver").on_pi
    pairs = {(e.src, e.dst): e for e in edges}
    assert pairs[("/controller_manager", "/arm_pi_driver")].labels == ["/base/joint_commands"]
    assert ("/arm_pi_driver", "/arm_controller") in pairs
    action = pairs[("/arm_gui", "/arm_controller")]           # action: from the client to the server
    assert action.action and action.labels == ["follow_joint_trajectory (action)"]
    assert not any("/rosout" in e.labels for e in edges)


def test_node_map_is_drawn_only_when_shown(window):
    page = window.settings_page
    window._bridge.graph_changed.emit({"nodes": ["/arm_gui", "/controller_manager"], "topics": []})
    assert page.map.boxes == []                                # not on screen: nobody is asked
    window.show_section("set")
    page.open_map.click()
    window._bridge.graph_changed.emit({"nodes": ["/arm_gui", "/controller_manager"], "topics": []})
    assert {b.name for b in page.map.boxes} == {"/arm_gui", "/controller_manager"}


def test_recording_note_comes_from_the_recordings_page(window):
    window.recordings.note.setText("joint_3 βήμα 20°")
    assert window.ask_note() == "joint_3 βήμα 20°"


def test_all_messages_dialog_keeps_the_log(window):
    window.messages.add("warning", "κάτι")
    dialog = window.show_all_messages()
    dialog.close()
    window.log.append("app", "μετά")                            # the log still works after the dialog


def test_messages_show_only_changes_of_devices(window):
    b, strip = window._bridge, window.messages
    status = {"name": "encoder/joint_1", "level": 2, "message": "NO_MAGNET", "hardware_id": "", "values": {}}
    b.diagnostics.emit([status])
    b.diagnostics.emit([status])                                          # same state again: no new message
    assert sum("encoder/joint_1: NO_MAGNET" in t for t in strip.texts()) == 1
    assert strip.warnings_label.text() == "1 συσκευή με προειδοποίηση"
    assert strip.property("state") == "error"
    b.diagnostics.emit([{**status, "level": 0, "message": "OK"}])
    assert "encoder/joint_1: εντάξει" in strip.texts()[-1]
    assert strip.warnings_label.text() == ""


def test_expected_devices_are_the_driven_ones():
    """Only servos with a channel, of enabled joints, ever report (bench: servo_7..11 waited forever)."""
    from arm_calibration import arm_config
    from arm_gui.main_window import expected_devices

    names = expected_devices(arm_config.parameters(arm_config.load()))
    assert names == ["encoder/joint_1", "encoder/joint_2", "servo/servo_1", "servo/servo_2"]


def test_moveit_poses_from_the_srdf_and_a_tool_target(window):
    """Named poses come from the SRDF that move_group publishes; the tool target is a point (ADR-0025)."""
    from pathlib import Path

    srdf = (Path(__file__).resolve().parents[2] / "arm_moveit_config" / "config" / "arm.srdf").read_text()
    b, panel = window._bridge, window.moveit
    b.semantic_received.emit(srdf)
    assert list(panel.poses) == ["home", "ready"]
    panel.speed.setValue(50)
    panel.move_to_pose("ready")
    assert {k: v for k, v in b.moveit_goals[-1].items() if k != "limits"} == {"kind": "joints", "speed": 0.5, "joints": {
        "joint_1": 0.0, "joint_2": 0.5, "joint_3": 1.0, "joint_4": 0.0, "joint_5": 0.5, "joint_6": 0.0}}
    panel.xyz[0].setValue(0.25)
    panel.move_tool.click()                                     # MoveIt is not running: locked
    b.nodes_changed.emit(["/move_group"])
    assert len(b.moveit_goals) == 1
    panel.move_tool.click()
    assert {k: v for k, v in b.moveit_goals[-1].items() if k != "limits"} == {"kind": "position", "xyz": (0.25, 0.0, 0.5), "speed": 0.5}
    b.moveit_status.emit("MoveIt: ολοκληρώθηκε")
    assert panel.status.text() == "MoveIt: ολοκληρώθηκε"
    b.semantic_received.emit("<not xml")
    assert panel.status.text().startswith("SRDF:") and list(panel.poses) == ["home", "ready"]


def test_moveit_error_codes_and_speed():
    from arm_gui import moveit_goals as g

    assert g.error_text(-31).startswith("δεν υπάρχει λύση") and g.error_text(42) == "κωδικός MoveIt 42"
    assert g.clamp_speed(0) == 0.01 and g.clamp_speed(3) == 1.0


def test_gripper_is_the_end_effector_row_and_moves_only_when_its_angle_is_known(window):
    import math
    bridge, panel, joints = window._bridge, window.gripper, window.joints
    def joint(name, upper):
        return (f'<joint name="{name}" type="revolute"><parent link="a"/><child link="{name}"/>'
                f'<limit lower="0" upper="{upper}" velocity="0.5"/></joint>')
    control = "".join(f'<joint name="joint_{i}"><command_interface name="position"/></joint>' for i in range(1, 7))
    arm = "".join(joint(f"joint_{i}", 1.0) for i in range(1, 7))
    bridge.description_received.emit(
        f"<robot>{arm}{joint('gripper', math.radians(70))}<ros2_control>{control}</ros2_control></robot>")
    row = joints._gripper
    labels = [r.name.text() for _n, r in joints._all_rows()]
    assert labels == [f"Joint {i}" for i in range(1, 7)] + ["End effector"]
    bridge.gripper_ready.emit(True)
    bridge.gripper_angle.emit(0.5)
    assert not row.slider.isEnabled() and not panel.open_button.isEnabled() and row.current.text() == "—"
    assert "Άγνωστη" in panel.status.text()
    bridge.gripper_known.emit(True)
    bridge.gripper_angle.emit(math.radians(30))
    assert row.slider.isEnabled() and row.current.text() == "30.0 °" and row.spin.value() == 30.0
    panel.open_button.click()
    panel.close_button.click()
    row.spin.setValue(40)
    joints.send()
    assert [round(math.degrees(g)) for g in bridge.gripper_goals] == [70, 0, 40]
    bridge.gripper_angle.emit(math.radians(39))                 # already there: nothing to send
    joints.send()
    assert len(bridge.gripper_goals) == 3
    bridge.gripper_known.emit(False)
    row.spin.setValue(10)
    joints.send()
    assert len(bridge.gripper_goals) == 3 and not row.slider.isEnabled()


def test_motion_sliders_offer_only_the_limits_of_arm_yaml(window):
    from arm_gui.model import limits_rad
    from test_calibration import params
    bridge, joints = window._bridge, window.joints
    def joint(name):
        return (f'<joint name="{name}" type="revolute"><parent link="a"/><child link="{name}"/>'
                '<limit lower="-3.1416" upper="3.1416" velocity="0.5"/></joint>')
    bridge.description_received.emit(f"<robot>{joint('joint_1')}{joint('gripper')}</robot>")
    values = params()
    limits = next(p["value"] for p in values if p["name"] == "joints.joint_1.limits_deg")
    bridge.parameters_loaded.emit("/arm_calibration", values)
    spin = joints._rows["joint_1"].spin
    assert [spin.minimum(), spin.maximum()] == pytest.approx(limits)
    assert joints._gripper.spin.maximum() == pytest.approx(70.0)             # [0, 0]: not calibrated, its own 0–70° stays
    assert limits_rad({"joints.joint_1.limits_deg": None, "other": 1}) == {}


def test_window_fits_a_small_screen(window):
    from arm_gui.qt import QtCore, QtWidgets
    window._fit_timer.stop()                                     # the offscreen «screen» is 800×600
    window.resize(1366, 700)
    window.show()
    QtWidgets.QApplication.processEvents()
    assert (window.width(), window.height()) == (1366, 700)
    stop = window.stop_button
    corner = stop.mapTo(window, QtCore.QPoint(stop.width(), stop.height()))
    assert corner.x() <= window.width() and corner.y() <= window.height()       # STOP is whole, on screen
    window.resize(1776, 900)                                     # his window: the wizard's own stop is on screen too
    window.show_section("cal")
    QtWidgets.QApplication.processEvents()
    bar = window.messages.mapTo(window, QtCore.QPoint(0, 0)).y()
    for button in window.calibration.findChildren(QtWidgets.QPushButton):
        if "Διακοπή" in button.text() and button.isVisible():
            assert button.mapTo(window, QtCore.QPoint(0, button.height())).y() <= bar
            break
    else:
        raise AssertionError("no «Διακοπή» on screen")
    window.resize(1366, 700)
    QtWidgets.QApplication.processEvents()
    shown = [window.system._start, window.system._stop, window.nav]
    assert all(w.width() >= w.minimumSizeHint().width() for w in [stop, *shown])


def test_calibration_does_not_claim_a_pi_that_is_not_there(window):
    cal = window.calibration
    window._bridge.nodes_changed.emit(["/arm_calibration"])
    cal._refresh()
    assert cal.mode.text() == "Pi: δεν είναι συνδεδεμένο"
    window._bridge.nodes_changed.emit(["/arm_calibration", "/arm_pi_driver"])
    assert cal.mode.text() == "Pi: κανονικός έλεγχος"
    assert cal.power.text().startswith("Το βήμα θέλει") and cal.power.property("state") != "ok"


def test_arrival_is_what_the_encoders_say():
    import math
    from arm_gui.moveit_goals import arrival
    target = {"joint_1": math.radians(20), "joint_2": 0.0}
    assert arrival(target, {"joint_1": math.radians(19), "joint_2": 0.0}) == (True, "Έφτασε στον στόχο")
    ok, text = arrival(target, {"joint_1": math.radians(9.4), "joint_2": 0.0})
    assert not ok and "Joint 1 9.4° αντί για 20.0°" in text
    ok, text = arrival(target, {"joint_1": math.radians(20)})
    assert ok and "δεν μετριέται: Joint 2" in text                          # never «arrived» for what nobody measures
    ok, text = arrival(target, {"joint_1": float("nan")})
    assert not ok and "Άγνωστο" in text
    assert arrival(target, {})[0] is False


def test_the_3d_view_moves_turns_and_zooms_like_a_cad_view(app):
    import numpy as np
    from arm_gui.panels.arm_view import ArmView
    from arm_gui.panels.calibration_widgets import ArmPreview
    from arm_gui.qt import QtCore, QtGui
    view = ArmView()
    view.load_model(wait=True)
    if not ArmPreview._model:
        pytest.skip("arm_description not found")
    view.resize(900, 700)
    view.show()
    view.grab()
    Q = QtCore.Qt

    def drag(dx, dy, button=Q.LeftButton, modifiers=Q.NoModifier):
        def send(kind, x, y, b):
            return QtGui.QMouseEvent(kind, QtCore.QPointF(x, y), b, button, modifiers)
        view.mousePressEvent(send(QtCore.QEvent.MouseButtonPress, 400, 300, button))
        view.mouseMoveEvent(send(QtCore.QEvent.MouseMove, 400 + dx, 300 + dy, Q.NoButton))
        view.mouseReleaseEvent(send(QtCore.QEvent.MouseButtonRelease, 400 + dx, 300 + dy, button))
        view.grab()

    def where(point=(0.0, 0.0, 0.3)):
        view.grab()
        x, y = view._screen(np.array([point]))
        return np.array([x[0], y[0]])

    home, start = view._turn.copy(), where()
    view.tools.buttons["pan"].click()
    drag(60, -40)
    assert np.allclose(where() - start, [60, -40], atol=0.5) and np.allclose(view._turn, home)      # follows the pointer
    view.tools.buttons["turn"].click()
    for how in ({"button": Q.MiddleButton}, {"button": Q.RightButton}, {"modifiers": Q.ShiftModifier}):
        before = where()
        drag(-20, 10, **how)                                                  # pan, whatever the tool
        assert np.allclose(where() - before, [-20, 10], atol=0.5) and np.allclose(view._turn, home)
    drag(50, 0)
    assert not np.allclose(view._turn, home)
    target = where()
    view._zoom_by(2.0, QtCore.QPointF(*target))                               # what is under the pointer stays there
    assert np.allclose(where(), target, atol=0.5) and view._zoom == 2.0
    for _ in range(40):
        drag(400, 0, button=Q.MiddleButton)
    assert np.linalg.norm(view._middle - view.MIDDLE) <= 2.0 + 1e-6           # cannot be lost
    view.tools.buttons["fit"].click()
    view.grab()
    x, y = view._screen(view._skeleton(view.model_angles()))
    assert x.min() > 0 and x.max() < 900 and y.min() > 0 and y.max() < 700
    for action in view.tools.menu.actions():
        action.trigger()
        view.grab()
    view.look_from(None)
    assert np.allclose(view._turn, home) and np.allclose(where(), start)
    assert view.rect().contains(view.tools.geometry())


def test_the_bridge_listens_only_after_the_window_is_connected():
    from pathlib import Path
    main = (Path(__file__).resolve().parents[1] / "arm_gui" / "main.py").read_text()
    assert main.index("RosBridge(start=False)") < main.index("MainWindow(bridge)") < main.index("bridge.start()")


def test_fast_topics_have_a_node_of_their_own():
    """One node for everything cost 80 % of a core: each of 100 messages a second woke all of it."""
    from pathlib import Path
    bridge = (Path(__file__).resolve().parents[1] / "arm_gui" / "ros_bridge.py").read_text()
    for topic in ("/joint_states", "/base/joint_states"):
        assert f'self._states.create_subscription(JointState, "{topic}"' in bridge
        assert f'self._node.create_subscription(JointState, "{topic}"' not in bridge
    assert "MultiThreadedExecutor" not in bridge
