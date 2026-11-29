"""Main window (redesign 2026-11, mockup «Arm Studio — νέο UI»): a top bar and four tabs, one per task.

    top bar      logo · tabs · connection (PC — ROS 2 — Pi) · mode · Εκκίνηση / Τερματισμός · STOP
    Κίνηση       system (windows, controllers), joints, MoveIt
    Βαθμονόμηση  the calibration panel (ADR-0023) and the devices that are alive
    Μετρήσεις    recording with a note, and the recordings made (ADR-0020)
    Ρυθμίσεις    the connection with the arm as a chain of checks, and the map of the ROS 2 nodes
    bottom       the last message, and «Όλα τα μηνύματα» (history + the log of every program)

RViz and Gazebo stay separate windows, placed by the layouts (ADR-0016, ADR-0018).
"""

import json
import os
import time
from pathlib import Path

from . import APP_NAME, theme
from .layouts import APP, Rect, WindowPlacer, fit_to_screens, preset_layout
from .model import limits_rad, parse_gripper, parse_joints
from .panels.arm_view import ArmView
from .panels.calibration_panel import CalibrationPanel
from .panels.connection_panel import PI_NODE, ConnectionPanel
from .panels.devices_panel import DevicesPanel
from .panels.graph_panel import GraphPanel
from .panels.gripper_panel import GripperPanel
from .panels.joints_panel import JointsPanel
from .panels.motion_page import MotionPage
from .panels.moveit_panel import MoveItPanel
from .panels.log_panel import LogPanel
from .panels.messages import MessagesStrip
from .panels.node_map import build_map
from .panels.parameters_panel import CALIBRATION_NODE, ParametersPanel
from .panels.recordings_page import RecordingsPage
from .panels.settings_page import SettingsPage
from .panels.system_panel import SystemPanel
from .panels.tools_panel import ToolsPanel
from .processes import ProcessManager
from .qt import QtCore, QtGui, QtWidgets, Qt, Signal
from .tools import PiTarget, command_for, load_catalog

SYSTEM_PROCESS = "system"
WINDOW_PROCESSES = ("rviz", "gazebo")  # same keys as the window layouts
RECORD_PROCESS = "record"
TOOL_PROCESS = "tool"
DRIVER_PROCESS = "driver"   # docker compose start / stop on the Pi, over SSH
# What a recording keeps (ADR-0020): enough to replay the motion in RViz and plot it.
RECORD_TOPICS = [
    "/joint_states", "/tf", "/tf_static", "/robot_description", "/diagnostics",
    "/arm_controller/joint_trajectory", "/arm_controller/controller_state", "/clock",
]
ICON = Path(__file__).resolve().parent / "resources" / "arm_studio.png"
PLACE_POLL_MS = 1000
STOP_WAIT_ON_EXIT_MS = 10000


def config_dir() -> Path:
    """Outside the container image when ARM_GUI_CONFIG_DIR is set (compose.yaml), so layouts survive `docker compose down`."""
    return Path(os.environ.get("ARM_GUI_CONFIG_DIR", Path.home() / ".config" / "arm_gui"))


def data_dir() -> Path:
    """Logbook and recordings (ADR-0020): <repo>/.local in Docker (ARM_DATA_DIR), on the host disk, outside git."""
    return Path(os.environ.get("ARM_DATA_DIR", Path.home() / ".local" / "share" / "arm_studio"))


class _Page(QtWidgets.QWidget):
    """Holds a page in its scroll area at its minimum size or more. Without a layout on purpose: with one, the scroll
    area asks for the height of every wrapped text (height-for-width) and pushes «Διακοπή» off the screen."""

    def __init__(self, page):
        super().__init__()
        self._page = page
        page.setParent(self)

    def minimumSizeHint(self):
        return self._page.minimumSizeHint()

    def sizeHint(self):
        return self._page.minimumSizeHint()

    def resizeEvent(self, event):
        self._page.setGeometry(self.rect())


HEADER_CHAIN_WIDTH = 1450       # narrower: without the connection too (Ρυθμίσεις shows it)
HEADER_FULL_WIDTH = 1650        # narrower: without the title and «Λειτουργία»


class TabBar(QtWidgets.QWidget):
    """The tabs in the top bar: one button per task, one checked."""

    currentRowChanged = Signal(int)

    def __init__(self, labels, parent=None):
        super().__init__(parent)
        self.setObjectName("nav")
        self.setAttribute(Qt.WA_StyledBackground, True)
        layout = QtWidgets.QHBoxLayout(self)
        layout.setContentsMargins(4, 4, 4, 4)
        layout.setSpacing(4)
        self._group = QtWidgets.QButtonGroup(self)
        self._group.setExclusive(True)
        for i, label in enumerate(labels):
            button = QtWidgets.QPushButton(label)
            button.setObjectName("nav_tab")
            button.setCheckable(True)
            button.setToolTip(f"{label} (Ctrl+{i + 1})")
            self._group.addButton(button, i)
            layout.addWidget(button)
        self._group.idClicked.connect(self.setCurrentRow)
        self._current = -1

    def count(self) -> int:
        return len(self._group.buttons())

    def currentRow(self) -> int:
        return self._current

    def setCurrentRow(self, row: int):
        self._group.button(row).setChecked(True)
        if row != self._current:
            self._current = row
            self.currentRowChanged.emit(row)


def _rect(q) -> Rect:
    return Rect(q.x(), q.y(), q.width(), q.height())


def expected_devices(values: dict) -> list:
    """servo/<servo> and encoder/<joint> of the enabled joints, from the /arm_calibration parameters.
    A servo of a disabled joint, or one without a channel (-1), is not driven, so it never reports."""
    expected = set()
    for name, value in values.items():
        parts = name.split(".")
        if parts[0] != "joints" or not values.get(f"joints.{parts[1]}.enabled", True):
            continue
        if len(parts) == 3 and parts[2] == "encoder":
            expected.add(f"encoder/{parts[1]}")
        if len(parts) == 4 and parts[2] == "servos" and values.get(f"servos.{parts[3]}.channel", -1) != -1:
            expected.add(f"servo/{parts[3]}")
    return sorted(expected)


def chain_html(states: dict, t) -> tuple[str, str]:
    """(rich text, overall state) of the connection in the top bar: PC — ROS 2 — Pi, each green or not."""
    parts = []
    for i, (key, label) in enumerate((("pc", "PC"), ("ros", "ROS 2"), ("pi", "Pi"))):
        colour = t.ok if states.get(key) else t.muted
        line = f"<span style='color:{colour}'>&nbsp;—&nbsp;</span>" if i else ""
        parts.append(f"{line}<span style='color:{colour}'>●&nbsp;{label}</span>")
    on = sum(bool(states.get(k)) for k in ("pc", "ros", "pi"))
    return "".join(parts), ("ok" if on == 3 else "warn" if on else "off")


class MainWindow(QtWidgets.QMainWindow):
    def __init__(self, bridge, processes=None, placer=None, settings_file=None):
        super().__init__()
        self.setWindowTitle(f"{APP_NAME} — ρομποτικός βραχίονας")
        self.setWindowIcon(QtGui.QIcon(str(ICON)))
        self._bridge = bridge
        self._processes = processes or ProcessManager(self)
        self._placer = placer or WindowPlacer()
        settings_file = settings_file or str(config_dir() / "settings.ini")
        self._settings = QtCore.QSettings(settings_file, QtCore.QSettings.IniFormat)
        theme.apply(self._settings.value("ui/theme", "dark"))
        self._targets: dict[str, Rect] = {}  # where the external windows should go
        self._placed: set[str] = set()  # window ids already placed for the current targets
        self._hardware = "mock"
        self._recording = None  # path of the running recording
        self._chain = {"pc": False, "ros": False, "pi": False}
        self._graph = {"nodes": [], "topics": []}

        self.system = SystemPanel()
        self.joints = JointsPanel()
        self.gripper = GripperPanel()
        self.moveit = MoveItPanel(self.gripper)
        self.devices = DevicesPanel()
        self.parameters = ParametersPanel()      # not on screen any more: the calibration edits arm.yaml
        self.calibration = CalibrationPanel(progress_file=data_dir() / "calibration_progress.json")
        self.graph = GraphPanel(bridge.node_info)  # not on screen: the node map replaces it
        self.log = LogPanel()                    # in «Όλα τα μηνύματα»
        self.tools = ToolsPanel()                # not on screen: its Pi commands run from the Connection
        self.connection = ConnectionPanel(data_dir() / "ssh")
        self.messages = MessagesStrip()
        self._build_buttons()
        self._build_pages()
        self._build_header()
        self._build_shortcuts()
        self._connect()

        self._place_timer = QtCore.QTimer(self)
        self._place_timer.timeout.connect(self._place_external_windows)
        self._place_timer.start(PLACE_POLL_MS)
        self._restore_session()
        self._load_pi()

    # ------------------------------------------------------------------ construction
    TABS = (
        ("run", "Κίνηση"),
        ("cal", "Βαθμονόμηση"),
        ("rec", "Μετρήσεις"),
        ("set", "Ρυθμίσεις"),
    )

    def _build_buttons(self):
        self.rec_button = QtWidgets.QPushButton("●  Ξεκίνα καταγραφή")
        self.rec_button.setObjectName("rec_button")
        self.rec_button.setCheckable(True)
        self.rec_button.setEnabled(False)
        self.rec_button.setToolTip("Καταγραφή (rosbag) των αρθρώσεων, του tf και των διαγνωστικών· "
                                   "μόνο όσο τρέχει το σύστημα")
        self.rec_button.toggled.connect(self.set_recording)
        self.rec_button.toggled.connect(
            lambda on: self.rec_button.setText("■  Σταμάτα καταγραφή" if on else "●  Ξεκίνα καταγραφή"))

        self.stop_button = QtWidgets.QPushButton("STOP")
        self.stop_button.setObjectName("stop_button")
        self.stop_button.setToolTip(
            "Ακύρωση κίνησης και κράτημα θέσης (Esc). Λογισμικό: ΔΕΝ αντικαθιστά το E-stop της τροφοδοσίας."
        )
        self.stop_button.clicked.connect(self._bridge.stop)

    def _build_pages(self):
        self.arm_view = ArmView()
        box = self.system._windows["rviz"].parentWidget()        # the old group box, empty once its buttons moved
        run = MotionPage(self.arm_view, [*self.system._windows.values(), self.system._auto_open], self.joints, self.moveit)
        box.hide()
        self.joints.speed = lambda: self.moveit.speed_factor
        self.motion = run
        self.calibration.tabs.addTab(self.devices, "Συσκευές")       # what is alive: part of setting up
        self.recordings = RecordingsPage(self.rec_button, data_dir() / "recordings")
        self.settings_page = SettingsPage(self.connection, system=self.system)
        pages = {"run": run, "cal": self.calibration, "rec": self.recordings, "set": self.settings_page}
        self.stack = QtWidgets.QStackedWidget()
        self._section_keys = [key for key, _label in self.TABS]
        for key in self._section_keys:
            # a small screen scrolls instead of cutting the window; each page by its own size
            scroll = QtWidgets.QScrollArea()
            scroll.setWidgetResizable(True)
            scroll.setFrameShape(QtWidgets.QFrame.NoFrame)
            scroll.setWidget(_Page(pages[key]))
            self.stack.addWidget(scroll)
        self.nav = TabBar([label for _key, label in self.TABS])
        self.nav.currentRowChanged.connect(self.stack.setCurrentIndex)
        self.nav.setCurrentRow(0)

    def _build_header(self):
        bar = QtWidgets.QWidget()
        bar.setObjectName("top_bar")
        bar.setSizePolicy(QtWidgets.QSizePolicy.Ignored, QtWidgets.QSizePolicy.Fixed)   # the window may be narrower
        bar.setAttribute(Qt.WA_StyledBackground, True)
        row = QtWidgets.QHBoxLayout(bar)
        row.setSizeConstraint(QtWidgets.QLayout.SetNoConstraint)
        row.setContentsMargins(18, 10, 12, 10)
        row.setSpacing(14)
        logo = QtWidgets.QLabel()
        logo.setPixmap(QtGui.QIcon(str(ICON)).pixmap(30, 30))
        title = QtWidgets.QLabel(APP_NAME)
        title.setObjectName("app_title")
        row.addWidget(logo)
        row.addWidget(title)
        row.addSpacing(8)
        row.addWidget(self.nav)
        row.addStretch(1)
        self._chain_label = QtWidgets.QLabel()
        self._chain_label.setObjectName("chain")
        self._chain_label.setTextFormat(Qt.RichText)
        self._chain_label.setToolTip("Σύνδεση: σύστημα στο PC, ROS 2, driver στο Pi. Λεπτομέρειες: Ρυθμίσεις.")
        row.addWidget(self._chain_label)
        mode = QtWidgets.QLabel("Λειτουργία")
        mode.setProperty("muted", True)
        row.addWidget(mode)
        self._header_extras = (title, mode)              # hidden on a narrow window: STOP must always fit
        hardware_box = self.system._hardware.parentWidget()     # its old group box, empty once moved
        self.system._hardware.setMinimumContentsLength(6)
        self.system._hardware.setSizePolicy(QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Fixed)
        self.system._hardware.setMaximumWidth(320)
        row.addWidget(self.system._hardware, 4)
        hardware_box.hide()
        self.system._start.setText("Εκκίνηση")
        self.system._stop.setText("Τερματισμός")
        row.addWidget(self.system._start)
        row.addWidget(self.system._stop)
        row.addSpacing(6)
        row.addWidget(self.stop_button)

        central = QtWidgets.QWidget()
        layout = QtWidgets.QVBoxLayout(central)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(16)
        layout.addWidget(bar)
        layout.addWidget(self.stack, 1)
        layout.addWidget(self.messages)
        self.setCentralWidget(central)
        self.setMinimumSize(1200, 560)                  # below this the header would be cut
        self._update_chain()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        for widget in self._header_extras:
            widget.setVisible(event.size().width() >= HEADER_FULL_WIDTH)
        self._chain_label.setVisible(event.size().width() >= HEADER_CHAIN_WIDTH)

    def _build_shortcuts(self):
        QtWidgets.QShortcut(QtGui.QKeySequence(Qt.Key_Escape), self, activated=self._bridge.stop)
        QtWidgets.QShortcut(QtGui.QKeySequence.Quit, self, activated=self.close)
        for number, (key, _label) in enumerate(self.TABS, start=1):
            QtWidgets.QShortcut(QtGui.QKeySequence(f"Ctrl+{number}"), self,
                                activated=lambda k=key: self.show_section(k))

    @property
    def section(self) -> str:
        return self._section_keys[self.nav.currentRow()]

    def show_section(self, key: str):
        self.nav.setCurrentRow(self._section_keys.index(key))

    def _update_chain(self):
        text, state = chain_html(self._chain, theme.current())
        self._chain_label.setText(text)
        theme.set_state(self._chain_label, state)

    def show_all_messages(self):
        """The history of messages and the full log of every program, in one window."""
        dialog = QtWidgets.QDialog(self)
        dialog.setWindowTitle("Όλα τα μηνύματα")
        dialog.resize(900, 560)
        tabs = QtWidgets.QTabWidget(dialog)
        history = QtWidgets.QListWidget()
        history.addItems(self.messages.texts())
        history.scrollToBottom()
        tabs.addTab(history, "Μηνύματα")
        tabs.addTab(self.log, "Log όλων των προγραμμάτων")
        QtWidgets.QVBoxLayout(dialog).addWidget(tabs)
        dialog.finished.connect(lambda _r: self.log.setParent(None))   # the log lives on: not deleted with the dialog
        dialog.open()
        return dialog

    def _rebuild_layout_menu(self):
        """Layouts are kept (session, saved ones); the redesign has no menu bar to list them in."""

    def _connect(self):
        b = self._bridge
        b.description_received.connect(self._on_description)
        b.joint_state.connect(self.joints.set_current)
        b.gripper_angle.connect(self.joints.set_gripper_current)
        self.gripper.usable_changed.connect(self.joints.set_gripper_usable)
        self.joints.gripper_requested.connect(b.send_gripper_goal)
        b.gripper_known.connect(self.gripper.set_known)
        b.gripper_ready.connect(self.gripper.set_ready)
        b.gripper_status.connect(self.gripper.set_status)
        b.gripper_status.connect(lambda text: self.messages.add("info", text))
        self.gripper.goal_requested.connect(b.send_gripper_goal)
        b.controllers_changed.connect(self.system.set_controllers)
        b.nodes_changed.connect(self.parameters.set_nodes)
        b.nodes_changed.connect(self._on_nodes)
        b.graph_changed.connect(self.graph.set_graph)
        b.parameters_loaded.connect(self.parameters.show_parameters)
        b.parameters_loaded.connect(self._on_parameters)
        b.diagnostics.connect(self.devices.update_diagnostics)
        b.diagnostics.connect(self.parameters.update_diagnostics)
        b.parameters_set.connect(self.parameters.show_set_results)
        b.parameters_loaded.connect(self.calibration.show_parameters)
        b.parameters_set.connect(self.calibration.show_set_results)
        b.diagnostics.connect(self.calibration.update_diagnostics)
        b.identify_reply.connect(self.calibration.on_identify_reply)
        b.nodes_changed.connect(self.calibration.set_nodes)
        self.calibration.load_requested.connect(b.request_parameters)
        self.calibration.apply_requested.connect(b.set_parameters_atomically)
        self.calibration.identify_requested.connect(b.identify)
        self.calibration.service_requested.connect(b.call_trigger)
        self.calibration.restart_driver_requested.connect(lambda: self.run_driver("restart"))
        b.service_result.connect(self.calibration.show_service_result)
        b.service_result.connect(self.parameters.show_service_result)
        b.service_result.connect(lambda srv, ok, msg: self.log.append("υπηρεσία", f"{srv}: {msg}"))
        b.service_result.connect(lambda srv, ok, msg: self.messages.add("info" if ok else "error", f"{srv}: {msg}"))
        b.diagnostics.connect(self.messages.update_diagnostics)
        self.messages.show_all_requested.connect(self.show_all_messages)
        self.connection.driver_start_requested.connect(lambda: self.run_driver("start"))
        self.connection.driver_stop_requested.connect(lambda: self.run_driver("stop"))
        self.settings_page.theme_requested.connect(self.set_theme)
        b.graph_changed.connect(self._on_graph)
        self.settings_page.stack.currentChanged.connect(lambda _i: self._refresh_map())
        self.parameters.load_requested.connect(b.request_parameters)
        self.parameters.apply_requested.connect(b.set_parameters)
        self.parameters.service_requested.connect(b.call_trigger)
        b.goal_status.connect(self._on_goal_status)
        b.log.connect(lambda line: self.log.append("app", line))
        b.log.connect(lambda line: self.messages.add("info", line))
        self.joints.move_requested.connect(self._move)
        self.moveit.move_requested.connect(self._move)
        b.semantic_received.connect(self.moveit.set_semantic)
        b.moveit_status.connect(self.moveit.set_status)
        b.moveit_status.connect(lambda text: self.messages.add("info", text))
        self.system.start_requested.connect(self.start_system)
        self.system.window_requested.connect(self.set_window)
        self.tools.run_requested.connect(self.run_tool)
        self.tools.stop_requested.connect(lambda: self._processes.stop(TOOL_PROCESS))
        self.connection.pi_changed.connect(self._save_pi)
        self.connection.pi_changed.connect(self.tools.set_pi)
        b.nodes_changed.connect(self.connection.set_nodes)
        self._processes.output.connect(lambda name, line: self.tools.append(line) if name == TOOL_PROCESS else None)
        self.system.stop_requested.connect(lambda: self._processes.stop(SYSTEM_PROCESS))
        self._processes.output.connect(self.log.append)
        self._processes.running_changed.connect(self._on_process_running)

    # ------------------------------------------------------------------ system
    def start_system(self, hardware: str, open_windows: bool):
        """The stack starts without windows; RViz and Gazebo are separate programs, opened and closed on demand."""
        self._hardware = hardware
        self._processes.start(
            SYSTEM_PROCESS,
            "ros2",
            ["launch", "arm_bringup", "bringup.launch.py", f"hardware:={hardware}", "rviz:=false", "gui:=false"],
        )
        if open_windows:
            self.set_window("rviz", True)
            if hardware == "gazebo":
                self.set_window("gazebo", True)

    def set_window(self, key: str, wanted: bool):
        if not wanted:
            self._processes.stop(key)
        elif not self._processes.is_running(key):
            self._placed.clear()  # a new window: place it again
            launch = {
                "rviz": ["rviz.launch.py", f"use_sim_time:={str(self._hardware == 'gazebo').lower()}"],
                "gazebo": ["gazebo_gui.launch.py"],
            }[key]
            self._processes.start(key, "ros2", ["launch", "arm_bringup", *launch])

    # ------------------------------------------------------------------ tools
    def run_tool(self, tool):
        try:
            program, args = command_for(tool, self.tools.pi, data_dir() / "ssh")
        except ValueError as exc:
            self.tools.append(f"✖ {exc}")
            return
        self._processes.start(TOOL_PROCESS, program, args)

    def run_driver(self, action: str):
        """«Ξεκίνα / Σταμάτα τον driver»: docker compose start|stop on the Pi over SSH (tools.yaml)."""
        tool = next(t for t in load_catalog() if t.id == f"driver_{action}")
        if action in ("stop", "restart") and not self.confirm(
                "Σταμάτημα του driver" if action == "stop" else "Επανεκκίνηση του driver",
                "Οι παλμοί σβήνουν και τα servo δεν κρατούν: στήριξε τον βραχίονα (joint_2) πριν. Συνέχεια;"):
            return
        try:
            program, args = command_for(tool, self.connection.pi, data_dir() / "ssh")
        except ValueError as exc:
            self.connection.driver_note(f"✖ {exc}: συμπλήρωσε διεύθυνση και χρήστη πιο κάτω.")
            return
        self.connection.driver_note({"start": "Ξεκινά ο driver στο Pi…", "stop": "Σταματά ο driver στο Pi…",
                                     "restart": "Ξαναξεκινά ο driver στο Pi…"}[action])
        self.calibration.note("info", {"start": "Ξεκινά ο driver στο Pi…", "stop": "Σταματά ο driver στο Pi…",
                                       "restart": "Ξαναξεκινά ο driver: διαβάζει ξανά το arm.yaml…"}[action])
        self._processes.start(DRIVER_PROCESS, program, args)

    def confirm(self, title: str, text: str) -> bool:
        answer = QtWidgets.QMessageBox.question(self, title, text,
                                                QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.Cancel)
        return answer == QtWidgets.QMessageBox.Yes

    def _save_pi(self, pi: PiTarget):
        for key in ("host", "user", "repo"):
            self._settings.setValue(f"pi/{key}", getattr(pi, key))

    def _load_pi(self):
        s = self._settings
        pi = PiTarget(s.value("pi/host", PiTarget.host), s.value("pi/user", ""), s.value("pi/repo", PiTarget.repo))
        self.connection.set_pi(pi)
        self.tools.set_pi(pi)

    # ------------------------------------------------------------------ recording (ADR-0020)
    def set_recording(self, wanted: bool):
        if not wanted:
            self._processes.stop(RECORD_PROCESS)
            return
        if self._processes.is_running(RECORD_PROCESS):
            return
        note = self.ask_note()
        if note is None:
            self._set_rec_checked(False)
            return
        path = data_dir() / "recordings" / time.strftime("%Y-%m-%d_%H-%M-%S")
        path.parent.mkdir(parents=True, exist_ok=True)
        self._recording = str(path)
        self._processes.start(RECORD_PROCESS, "ros2", ["bag", "record", "-o", str(path), *RECORD_TOPICS])
        self._bridge.log_event({"kind": "recording_start", "path": str(path), "note": note, "topics": RECORD_TOPICS})

    def ask_note(self):
        """What is being tested (the field of the Μετρήσεις page, or asked now); None = cancelled."""
        if self.recordings.note_text():
            return self.recordings.note_text()
        text, ok = QtWidgets.QInputDialog.getText(self, "Καταγραφή", "Σημείωση (τι δοκιμάζεις, ρυθμίσεις):")
        return text.strip() if ok else None

    def _set_rec_checked(self, checked: bool):
        self.rec_button.blockSignals(True)
        self.rec_button.setChecked(checked)
        self.rec_button.blockSignals(False)
        self.rec_button.setText("■  Σταμάτα καταγραφή" if checked else "●  Ξεκίνα καταγραφή")

    def _on_process_running(self, name, running):
        if name == TOOL_PROCESS:
            self.tools.set_running(running)
            if not running:
                self.tools.append("— τέλος —")
        elif name == RECORD_PROCESS:
            self._set_rec_checked(running)
            if not running and self._recording:
                self._bridge.log_event({"kind": "recording_stop", "path": self._recording})
                self.log.append("app", f"Καταγραφή αποθηκεύτηκε: {self._recording}")
                self.messages.add("ok", f"Η καταγραφή αποθηκεύτηκε: {Path(self._recording).name}")
                self._recording = None
                self.recordings.refresh()
        elif name == DRIVER_PROCESS:
            if not running:
                self.connection.driver_note("Έγινε. Το node του Pi εμφανίζεται σε λίγα δευτερόλεπτα "
                                            "(αλλιώς: «Όλα τα μηνύματα» → Log).")
        elif name == SYSTEM_PROCESS:
            self.system.set_running(running)
            self._chain["pc"] = running
            self._update_chain()
            self.messages.add("info", "Σύστημα σε λειτουργία" if running else "Σύστημα σταματημένο")
            self.rec_button.setEnabled(running)
            if not running:
                for key in (*WINDOW_PROCESSES, RECORD_PROCESS):
                    self._processes.stop(key)
        elif name in WINDOW_PROCESSES:
            self.system.set_window_open(name, running)

    def _on_nodes(self, nodes):
        others = [n for n in nodes if n != "/arm_gui"]
        self._chain["ros"] = bool(others)
        self._chain["pi"] = PI_NODE in nodes
        self.joints.set_planner("/move_group" in nodes)
        self.moveit.set_ready("/move_group" in nodes)
        self._update_chain()
        self.settings_page.node_count.setText(f"{len(others)} nodes" if others else "κανένα node")

    def _on_graph(self, graph):
        self._graph = graph
        self._refresh_map()

    def _refresh_map(self):
        """Only while the map is on screen: each node is asked what it publishes and listens to."""
        if self.settings_page.map_shown:
            self.settings_page.map.show_map(*build_map(self._graph["nodes"], self._bridge.node_info))

    def _on_parameters(self, node, params):
        """Devices we expect to hear from (arm.yaml, ADR-0023): the servos and the encoder of every
        enabled joint (the Pi reports them as servo/<servo> and encoder/<joint>)."""
        if node == CALIBRATION_NODE and not isinstance(params, str):
            values = {p["name"]: p["value"] for p in params}
            self.devices.set_expected(expected_devices(values))
            self.joints.set_limits(limits_rad(values))

    def set_theme(self, name: str):
        theme.apply(name)
        self._settings.setValue("ui/theme", name)
        self.system.set_controllers(self.system.controllers)
        self._update_chain()
        self.settings_page.map._signature = None      # redraw in the new colours
        self._refresh_map()

    def _on_description(self, urdf):
        try:
            self.joints.set_joints(parse_joints(urdf), parse_gripper(urdf))
        except Exception as exc:  # malformed model: report, keep running
            self.log.append("app", f"Μη έγκυρο /robot_description: {exc}")

    def _move(self, goal: dict):
        """Every move of the arm: planned, checked against the limits of arm.yaml, and only then executed."""
        self._bridge.move_with_moveit({**goal, "limits": self.joints.limits})

    def _on_goal_status(self, text):
        self.moveit.set_status(text)
        self.log.append("κίνηση", text)
        self.messages.add("info", text)

    # ------------------------------------------------------------------ layouts
    def screens(self) -> list[Rect]:
        primary = QtGui.QGuiApplication.primaryScreen()
        others = [s for s in QtGui.QGuiApplication.screens() if s is not primary]
        return [_rect(s.availableGeometry()) for s in [primary, *others]]

    def apply_preset(self, key: str):
        self.apply_targets(preset_layout(key, self.screens()))

    def apply_targets(self, targets: dict[str, Rect], move_app: bool = True):
        screens = self.screens()
        targets = {k: fit_to_screens(r, screens) for k, r in targets.items()}
        if move_app and APP in targets:
            self._set_frame_geometry(targets[APP])
        self._targets = {k: r for k, r in targets.items() if k != APP}
        self._placed.clear()
        self._place_external_windows()

    def _set_frame_geometry(self, rect: Rect):
        """Position the window including its title bar, like wmctrl does for the others."""
        self.showNormal()
        frame, inner = self.frameGeometry(), self.geometry()
        left, top = inner.x() - frame.x(), inner.y() - frame.y()
        right, bottom = frame.width() - inner.width() - left, frame.height() - inner.height() - top
        self.setGeometry(rect.x + left, rect.y + top, rect.w - left - right, rect.h - top - bottom)

    def _place_external_windows(self):
        if not self._targets:
            return
        for key, (win_id, _geometry) in self._placer.windows().items():
            if key in self._targets and win_id not in self._placed:
                self._placer.move(win_id, self._targets[key])
                self._placed.add(win_id)

    def _current_layout(self) -> dict:
        external = {k: g.to_dict() for k, (_id, g) in self._placer.windows().items()}
        # A window that is not open keeps its last known target.
        for key, rect in self._targets.items():
            external.setdefault(key, rect.to_dict())
        return {
            "app": _rect(self.frameGeometry()).to_dict(),
            "external": external,
            "section": self.section,
        }

    def _apply_layout(self, data: dict):
        if data.get("section") in self._section_keys:   # older layouts had "docks": ignored
            self.show_section(data["section"])
        targets = {k: Rect.from_dict(v) for k, v in data.get("external", {}).items()}
        if "app" in data:
            targets[APP] = Rect.from_dict(data["app"])
        self.apply_targets(targets)

    def _saved_layout_names(self) -> list[str]:
        self._settings.beginGroup("layouts")
        names = sorted(self._settings.childKeys())
        self._settings.endGroup()
        return names

    def save_layout(self, name: str):
        self._settings.setValue(f"layouts/{name}", json.dumps(self._current_layout()))
        self._settings.sync()
        self._rebuild_layout_menu()

    def load_layout(self, name: str):
        raw = self._settings.value(f"layouts/{name}")
        if raw:
            self._apply_layout(json.loads(raw))

    def delete_layout(self, name: str):
        self._settings.remove(f"layouts/{name}")
        self._rebuild_layout_menu()

    def _ask_save_layout(self):
        name, ok = QtWidgets.QInputDialog.getText(self, "Αποθήκευση διάταξης", "Όνομα:")
        name = name.strip().replace("/", "_")
        if ok and name:
            self.save_layout(name)

    def _restore_session(self):
        raw = self._settings.value("session/last")
        if raw:
            self._apply_layout(json.loads(raw))
        else:
            self.apply_preset("two_screens" if len(self.screens()) >= 2 else "laptop")
        self._fit_timer = QtCore.QTimer(self, singleShot=True)  # once the window manager has placed it
        self._fit_timer.timeout.connect(self._keep_on_screen)
        self._fit_timer.start(400)

    def _keep_on_screen(self):
        """The whole window, with its frame, inside its screen (a saved layout may be from another one)."""
        if self.isMaximized() or self.isFullScreen():
            return
        handle = self.windowHandle()
        screen = (handle.screen() if handle else None) or QtGui.QGuiApplication.primaryScreen()
        area, frame = screen.availableGeometry(), self.frameGeometry()
        if area.contains(frame):
            return
        extra_w, extra_h = frame.width() - self.width(), frame.height() - self.height()
        self.resize(min(self.width(), area.width() - extra_w), min(self.height(), area.height() - extra_h))
        frame = self.frameGeometry()
        self.move(max(area.left(), min(frame.left(), area.right() - frame.width() + 1)),
                  max(area.top(), min(frame.top(), area.bottom() - frame.height() + 1)))

    def save_session(self):
        self._settings.setValue("session/last", json.dumps(self._current_layout()))
        self._settings.sync()

    # ------------------------------------------------------------------ exit
    def closeEvent(self, event):
        if self._processes.any_running():
            answer = QtWidgets.QMessageBox.question(
                self,
                APP_NAME,
                "Το σύστημα τρέχει. Να τερματιστεί και να κλείσει η εφαρμογή;",
                QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.Cancel,
            )
            if answer != QtWidgets.QMessageBox.Yes:
                event.ignore()
                return
        self.save_session()  # before stopping, while Gazebo/RViz windows still exist
        self._processes.stop_all(wait_ms=STOP_WAIT_ON_EXIT_MS)
        event.accept()
