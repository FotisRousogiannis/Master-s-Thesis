"""System panel: choose the hardware, start/stop the stack, see what is running."""

from .. import theme
from ..qt import QtGui, QtWidgets, Signal

HARDWARE = [
    # (key, label, available)
    ("mock", "Προσομοίωση χωρίς φυσική (mock)", True),
    ("gazebo", "Προσομοίωση Gazebo", True),
    ("real", "Πραγματικός βραχίονας (Pi)", True),
]
WINDOWS = [("rviz", "RViz"), ("gazebo", "Gazebo")]  # same keys as layouts.py
# The transport to the ESP32 boards (micro-ROS over WiFi/USB, ADR-0016) is chosen here once they exist.


class SystemPanel(QtWidgets.QWidget):
    start_requested = Signal(str, bool)  # hardware, open the windows too
    window_requested = Signal(str, bool)  # "rviz" | "gazebo", open or close
    stop_requested = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        layout = QtWidgets.QVBoxLayout(self)

        hw_box = QtWidgets.QGroupBox("Υλικό")
        hw_layout = QtWidgets.QVBoxLayout(hw_box)
        self._hardware = QtWidgets.QComboBox()
        self._hardware.setSizeAdjustPolicy(QtWidgets.QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self._hardware.setMinimumContentsLength(16)
        for key, label, available in HARDWARE:
            self._hardware.addItem(label, key)
            self._hardware.model().item(self._hardware.count() - 1).setEnabled(available)
        hw_layout.addWidget(self._hardware)
        layout.addWidget(hw_box)

        # RViz and Gazebo are separate programs: they open and close here without stopping the system.
        win_box = QtWidgets.QGroupBox("Παράθυρα")
        win_layout = QtWidgets.QVBoxLayout(win_box)
        row = QtWidgets.QHBoxLayout()
        self._windows = {}
        for key, label in WINDOWS:
            button = QtWidgets.QPushButton(label)
            button.setCheckable(True)
            button.clicked.connect(lambda checked, k=key: self.window_requested.emit(k, checked))
            self._windows[key] = button
            row.addWidget(button)
        win_layout.addLayout(row)
        self._auto_open = QtWidgets.QCheckBox("Άνοιγμα μαζί με την εκκίνηση")
        self._auto_open.setChecked(True)
        win_layout.addWidget(self._auto_open)
        layout.addWidget(win_box)

        buttons = QtWidgets.QHBoxLayout()
        self._start = QtWidgets.QPushButton("▶  Εκκίνηση")
        self._start.setProperty("primary", True)
        self._stop = QtWidgets.QPushButton("Τερματισμός")
        self._start.clicked.connect(lambda: self.start_requested.emit(self.hardware, self._auto_open.isChecked()))
        self._stop.clicked.connect(self.stop_requested.emit)
        buttons.addWidget(self._start)
        buttons.addWidget(self._stop)
        layout.addLayout(buttons)
        self._status = QtWidgets.QLabel()
        self._status.setProperty("muted", True)
        layout.addWidget(self._status)
        self.controllers = None

        self._controllers = QtWidgets.QTableWidget(0, 2)
        self._controllers.setHorizontalHeaderLabels(["Controller", "Κατάσταση"])
        self._controllers.horizontalHeader().setSectionResizeMode(0, QtWidgets.QHeaderView.Stretch)
        self._controllers.horizontalHeader().setSectionResizeMode(1, QtWidgets.QHeaderView.ResizeToContents)
        self._controllers.verticalHeader().setVisible(False)
        self._controllers.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
        ctrl_box = QtWidgets.QGroupBox("Controllers")
        QtWidgets.QVBoxLayout(ctrl_box).addWidget(self._controllers)
        layout.addWidget(ctrl_box, 1)

        self.set_running(False)

    @property
    def hardware(self) -> str:
        return self._hardware.currentData()

    def set_running(self, running: bool):
        self._start.setEnabled(not running)
        self._stop.setEnabled(running)
        self._hardware.setEnabled(not running)
        for key, button in self._windows.items():
            usable = running and (key != "gazebo" or self.hardware == "gazebo")
            button.setEnabled(usable)
            button.setToolTip("" if usable else self._window_hint(key, running))
            if not usable:
                button.setChecked(False)
        self._status.setText("Το σύστημα τρέχει" if running else "Το σύστημα είναι σταματημένο")

    def _window_hint(self, key, running):
        if not running:
            return "Πρώτα «Εκκίνηση» του συστήματος"
        return "Μόνο με «Προσομοίωση Gazebo»" if key == "gazebo" else ""

    def set_window_open(self, key: str, is_open: bool):
        """Follows the real program: also unchecks when the user closes the window itself."""
        if key in self._windows:
            self._windows[key].setChecked(is_open)
            self._windows[key].setText(dict(WINDOWS)[key] + ("  ✓" if is_open else ""))

    def set_controllers(self, controllers):
        self.controllers = controllers
        if controllers is None:
            controllers = [("controller_manager", "μη διαθέσιμος")]
        t = theme.current()
        colours = {"active": t.ok, "inactive": t.warn, "unconfigured": t.warn}
        self._controllers.setRowCount(len(controllers))
        for row, (name, state) in enumerate(controllers):
            self._controllers.setItem(row, 0, QtWidgets.QTableWidgetItem(name))
            item = QtWidgets.QTableWidgetItem(f"●  {state}")
            item.setForeground(QtGui.QColor(colours.get(state, t.muted)))
            self._controllers.setItem(row, 1, item)
