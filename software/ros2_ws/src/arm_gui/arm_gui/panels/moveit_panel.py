"""«Πήγαινε σε»: named poses of the SRDF, a point for the tool, the gripper, and the speed of every move
(docs/decisions/0025, 0029). Planned and checked by move_group."""

from .. import moveit_goals
from ..qt import Qt, QtWidgets, Signal

POSE_NAMES = {"home": "Όρθιος", "ready": "Έτοιμος"}


class MoveItPanel(QtWidgets.QFrame):
    move_requested = Signal(object)  # a goal of moveit_goals (dict)

    def __init__(self, gripper: QtWidgets.QWidget | None = None, parent=None):
        super().__init__(parent)
        self.setProperty("card", True)
        self._ready = False
        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(20, 16, 20, 16)
        layout.setSpacing(10)
        title = QtWidgets.QLabel("Πήγαινε σε")
        title.setProperty("heading", "2")
        layout.addWidget(title)

        self._poses_row = QtWidgets.QHBoxLayout()
        self._no_poses = QtWidgets.QLabel("Περιμένει το MoveIt…")
        self._no_poses.setProperty("muted", True)
        self._poses_row.addWidget(self._no_poses)
        layout.addLayout(self._poses_row)
        self._pose_buttons = {}
        self.poses = {}
        if gripper is not None:
            layout.addWidget(gripper)

        label = QtWidgets.QLabel("Σημείο εργαλείου (m)")
        label.setProperty("heading", "3")
        layout.addWidget(label)
        target = QtWidgets.QHBoxLayout()
        self.xyz = []
        for axis, value in zip("xyz", (0.3, 0.0, 0.5)):
            box = QtWidgets.QDoubleSpinBox()
            box.setRange(-1.5, 1.5)
            box.setDecimals(3)
            box.setSingleStep(0.01)
            box.setValue(value)
            box.setPrefix(f"{axis} ")
            self.xyz.append(box)
            target.addWidget(box, 1)
        self.move_tool = QtWidgets.QPushButton("Στείλε")
        self.move_tool.setProperty("primary", True)
        self.move_tool.clicked.connect(self._move_tool)
        target.addWidget(self.move_tool)
        layout.addLayout(target)

        self.speed_box = QtWidgets.QFrame()             # a card of its own: the page puts it where it always shows
        self.speed_box.setProperty("card", True)
        speed = QtWidgets.QHBoxLayout(self.speed_box)
        speed.setContentsMargins(20, 12, 20, 12)
        label = QtWidgets.QLabel("Ταχύτητα")
        label.setProperty("heading", "3")
        self.speed = QtWidgets.QSlider(Qt.Horizontal)
        self.speed.setRange(1, 100)
        self.speed_text = QtWidgets.QLabel()
        self.speed_text.setMinimumWidth(44)
        self.speed_text.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.speed.valueChanged.connect(lambda v: self.speed_text.setText(f"{v} %"))
        self.speed.setValue(30)
        self.speed.setToolTip("Του ορίου κάθε άρθρωσης (joint_limits.yaml), για κάθε κίνηση του βραχίονα")
        speed.addWidget(label)
        speed.addWidget(self.speed, 1)
        speed.addWidget(self.speed_text)

        self.status = QtWidgets.QLabel("")
        self.status.setWordWrap(True)
        self.status.setMinimumHeight(36)
        layout.addWidget(self.status)
        self.set_ready(False)

    def set_ready(self, ready: bool):
        self._ready = ready
        self.move_tool.setEnabled(ready)
        for button in self._pose_buttons.values():
            button.setEnabled(ready)

    def set_semantic(self, srdf: str):
        """The SRDF that move_group publishes: one button per named pose."""
        try:
            poses = moveit_goals.named_poses(srdf)
        except Exception as exc:                       # a broken SRDF must not take the window down
            self.status.setText(f"SRDF: {exc}")
            return
        for button in self._pose_buttons.values():
            button.hide()
            button.deleteLater()
        self._pose_buttons, self.poses = {}, poses
        self._no_poses.setVisible(not poses)
        for name in poses:
            button = QtWidgets.QPushButton(POSE_NAMES.get(name, name))
            button.clicked.connect(lambda _=False, n=name: self.move_to_pose(n))
            button.setEnabled(self._ready)
            self._poses_row.addWidget(button, 1)
            self._pose_buttons[name] = button

    @property
    def speed_factor(self) -> float:
        return self.speed.value() / 100

    def move_to_pose(self, name: str):
        self.move_requested.emit(moveit_goals.joints_goal(self.poses[name], self.speed_factor))

    def _move_tool(self):
        x, y, z = (box.value() for box in self.xyz)
        self.move_requested.emit(moveit_goals.position_goal(x, y, z, self.speed_factor))

    def set_status(self, text: str):
        self.status.setText(text)
