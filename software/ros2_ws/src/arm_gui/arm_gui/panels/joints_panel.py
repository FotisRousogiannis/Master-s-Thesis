"""The joints of Κίνηση: where each one is (read only), its target, and «Στείλε» (docs/decisions/0029).

Every move of the arm is a goal for MoveIt, which checks limits and collisions before anything moves. A goal always
names all the joints: those that are not being sent stay where they are. A target that nobody touched follows the arm.
"""

import math
from dataclasses import replace

from .. import moveit_goals
from ..model import JointInfo
from ..qt import Qt, QtCore, QtWidgets, Signal

GRIPPER_TOLERANCE = 0.0349  # rad (2°): closer than this its controller calls it «arrived»
SLIDER_STEPS_PER_UNIT = 10  # 0.1° (or 0.1 mm) resolution


class _JointRow(QtWidgets.QFrame):
    edited = Signal()
    send_clicked = Signal()

    def __init__(self, joint: JointInfo, label: str = ""):
        super().__init__()
        self.joint, self.touched = joint, False
        lo, hi = joint.to_display(joint.lower), joint.to_display(joint.upper)
        self.slider = QtWidgets.QSlider(Qt.Horizontal)
        self.slider.setRange(round(lo * SLIDER_STEPS_PER_UNIT), round(hi * SLIDER_STEPS_PER_UNIT))
        self.spin = QtWidgets.QDoubleSpinBox()
        self.spin.setRange(lo, hi)
        self.spin.setDecimals(1)
        self.spin.setSuffix(f" {joint.unit}")
        self.spin.setKeyboardTracking(False)
        self.spin.setMinimumWidth(96)
        self.spin.setToolTip("Στόχος")
        self.name = QtWidgets.QLabel(label or joint.name.replace("joint_", "Joint "))
        self.name.setProperty("heading", "3")
        self.current = QtWidgets.QLabel("—")
        self.current.setProperty("readout", True)
        self.current.setMinimumWidth(84)
        self.current.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.current.setToolTip("Τρέχουσα θέση (μόνο για ανάγνωση)")
        self.button = QtWidgets.QPushButton("Στείλε")
        self.button.setProperty("primary", True)
        top = QtWidgets.QHBoxLayout()
        top.setSpacing(8)
        top.addWidget(self.name, 1)
        for w in (self.current, self.spin, self.button):
            top.addWidget(w)
        bottom = QtWidgets.QHBoxLayout()
        bottom.setSpacing(8)
        for text, widget in ((f"{lo:.0f}", None), ("", self.slider), (f"{hi:.0f}", None)):
            if widget is None:
                widget = QtWidgets.QLabel(text)
                widget.setProperty("muted", True)
                widget.setMinimumWidth(32)
                widget.setAlignment(Qt.AlignCenter)
                bottom.addWidget(widget)
            else:
                bottom.addWidget(widget, 1)
        column = QtWidgets.QVBoxLayout(self)
        column.setContentsMargins(0, 2, 0, 2)
        column.setSpacing(0)
        column.addLayout(top)
        column.addLayout(bottom)
        self.slider.valueChanged.connect(lambda v: self._changed(v / SLIDER_STEPS_PER_UNIT))
        self.spin.valueChanged.connect(self._changed)
        self.button.clicked.connect(self.send_clicked.emit)

    def _changed(self, value):
        self.touched = True
        self._show(value)
        self.edited.emit()

    def _show(self, value):
        for widget, v in ((self.spin, value), (self.slider, round(value * SLIDER_STEPS_PER_UNIT))):
            widget.blockSignals(True)
            widget.setValue(v)
            widget.blockSignals(False)

    def set_enabled(self, enabled: bool):
        self.slider.setEnabled(enabled)
        self.spin.setEnabled(enabled)
        if not enabled:
            self.current.setText("—")

    @property
    def target(self) -> float:
        """Target in SI units."""
        return self.joint.clamp(self.joint.from_display(self.spin.value()))

    def set_target(self, si_value: float, touched: bool = True):
        self._show(self.joint.to_display(self.joint.clamp(si_value)))
        self.touched = touched

    def show_current(self, si_value: float):
        self.current.setText(f"{self.joint.to_display(si_value):.1f} {self.joint.unit}")
        if not self.touched:
            self.set_target(si_value, touched=False)


class JointsPanel(QtWidgets.QFrame):
    move_requested = Signal(object)  # a goal of moveit_goals (dict)
    gripper_requested = Signal(float)  # rad: the gripper has its own controller (ADR-0027)
    state_changed = Signal()  # the arm moved, or a target was edited: the 3D view follows

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setProperty("card", True)
        self._rows: dict[str, _JointRow] = {}
        self._current: dict[str, float] = {}
        self._gripper, self._gripper_usable = None, False
        self._model, self._limits = ([], None), {}     # joints of the URDF; {joint: (low, high) rad} of arm.yaml
        self._planner = False
        self.speed = lambda: 0.3
        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(20, 16, 20, 16)
        layout.setSpacing(6)
        head = QtWidgets.QHBoxLayout()
        title = QtWidgets.QLabel("Αρθρώσεις")
        title.setProperty("heading", "2")
        head.addWidget(title, 1)
        for text in ("Τώρα", "Στόχος"):
            label = QtWidgets.QLabel(text)
            label.setProperty("muted", True)
            label.setFixedWidth(88)
            label.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
            head.addWidget(label)
        head.addSpacing(96)
        layout.addLayout(head)
        self._placeholder = QtWidgets.QLabel("Πάτα «Εκκίνηση» για να εμφανιστούν οι αρθρώσεις.")
        self._placeholder.setProperty("muted", True)
        layout.addWidget(self._placeholder)
        self._list = QtWidgets.QVBoxLayout()
        self._list.setSpacing(6)
        layout.addLayout(self._list)
        buttons = QtWidgets.QHBoxLayout()
        self._send = QtWidgets.QPushButton("Στείλε όλα")
        self._send.setProperty("primary", True)
        self._sync = QtWidgets.QPushButton("Άκυρο στόχων")
        self._sync.setToolTip("Οι στόχοι γίνονται η τρέχουσα θέση")
        self._send.clicked.connect(lambda: self.send())
        self._sync.clicked.connect(self.sync_to_current)
        buttons.addWidget(self._send, 1)
        buttons.addWidget(self._sync)
        layout.addLayout(buttons)
        self.why = QtWidgets.QLabel()
        self.why.setWordWrap(True)
        self.why.setProperty("muted", True)
        layout.addWidget(self.why)
        self._update()

    # ---------------------------------------------------------------- the model
    def set_limits(self, limits: dict):
        """The limits of arm.yaml (rad), which the Pi enforces: the sliders offer no more than that."""
        if limits != self._limits:
            self._limits = dict(limits)
            self.set_joints(*self._model)

    def _limited(self, joint: JointInfo) -> JointInfo:
        low, high = self._limits.get(joint.name, (joint.lower, joint.upper))
        low, high = max(low, joint.lower), min(high, joint.upper)
        return replace(joint, lower=low, upper=high) if low < high else joint      # [0, 0]: not calibrated yet

    def set_joints(self, joints: list[JointInfo], gripper: JointInfo | None = None):
        self._model = (joints, gripper)
        joints, gripper = [self._limited(j) for j in joints], gripper and self._limited(gripper)
        if [r.joint for r in self._rows.values()] == joints and gripper == (self._gripper and self._gripper.joint):
            return
        while self._list.count():
            old = self._list.takeAt(0).widget()
            old.hide()                                  # deleted later: until then it must not show
            old.deleteLater()
        self._rows, self._gripper = {}, None
        for joint in joints:
            row = self._rows[joint.name] = _JointRow(joint)
            row.send_clicked.connect(lambda n=joint.name: self.send_joint(n))
            row.edited.connect(self.state_changed.emit)
            self._list.addWidget(row)
        if gripper is not None:
            row = self._gripper = _JointRow(gripper, "End effector")
            row.send_clicked.connect(self._send_gripper)
            row.edited.connect(self.state_changed.emit)
            row.set_enabled(self._gripper_usable)
            self._list.addWidget(row)
        self._placeholder.setVisible(not joints)
        self.sync_to_current()
        for name, row in self._all_rows():
            if name in self._current:
                row.show_current(self._current[name])
        self._update()

    def _all_rows(self):
        return [*self._rows.items(), *([("gripper", self._gripper)] if self._gripper else [])]

    @property
    def joints(self):
        return {name: row.joint for name, row in self._rows.items()}

    @property
    def limits(self) -> dict:
        """{joint: (low, high)} that a move may not leave."""
        return {name: (row.joint.lower, row.joint.upper) for name, row in self._rows.items()}

    # ---------------------------------------------------------------- where the arm is
    def set_current(self, state: dict):
        before = self._known()
        for name, (position, _vel, _eff) in state.items():
            if math.isfinite(position):
                self._current[name] = position
                if name in self._rows:
                    self._rows[name].show_current(position)
        if self._known() != before:
            self._update()
        self.state_changed.emit()

    def set_gripper_current(self, angle: float):
        if self._gripper_usable:
            self._current["gripper"] = angle
            if self._gripper is not None:
                self._gripper.show_current(angle)
            self.state_changed.emit()

    def set_gripper_usable(self, usable: bool):
        """Its controller runs and its angle is measured; otherwise its row is locked and never sent."""
        self._gripper_usable = usable
        if not usable:
            self._current.pop("gripper", None)
        if self._gripper is not None:
            self._gripper.set_enabled(usable)
        self._update()

    def set_planner(self, ready: bool):
        """move_group runs: without it nothing is sent, because nothing would be checked."""
        if ready != self._planner:
            self._planner = ready
            self._update()

    def current(self) -> dict:
        return dict(self._current)

    def targets(self) -> dict:
        """{joint: rad} of the targets somebody touched and that differ from where the arm is."""
        return {n: r.target for n, r in self._all_rows()
                if r.touched and abs(r.target - self._current.get(n, math.inf)) > math.radians(0.5)}

    def _known(self) -> bool:
        return bool(self._rows) and all(n in self._current for n in self._rows)

    def _update(self):
        ready = self._planner and self._known()
        for row in self._rows.values():
            row.button.setEnabled(ready)
        if self._gripper is not None:
            self._gripper.button.setEnabled(self._gripper_usable)
        self._send.setEnabled(ready)
        self._sync.setEnabled(bool(self._rows))
        self.why.setText("" if ready or not self._rows else "Περιμένει το MoveIt (move_group): χωρίς αυτό δεν "
                         "ελέγχονται συγκρούσεις, και δεν στέλνεται κίνηση." if not self._planner
                         else "Περιμένει τη θέση όλων των αρθρώσεων.")
        self.why.setVisible(bool(self.why.text()))

    # ---------------------------------------------------------------- sending
    def _request(self, targets: dict):
        if not (self._planner and self._known()):
            return
        goal = {name: targets.get(name, self._current[name]) for name in self._rows}
        self.move_requested.emit(moveit_goals.joints_goal(goal, self.speed()))

    def send_joint(self, name: str):
        """One joint; the others stay where they are, whatever their targets say."""
        self._request({name: self._rows[name].target})

    def send(self):
        """Every target that was touched, the arm through MoveIt and the gripper through its controller."""
        targets = {n: r.target for n, r in self._rows.items() if r.touched}
        if targets:
            self._request(targets)
        if self._gripper is not None and self._gripper.touched:
            self._send_gripper()

    def _send_gripper(self):
        row, current = self._gripper, self._current.get("gripper")
        if row is not None and self._gripper_usable and current is not None \
                and abs(row.target - current) > GRIPPER_TOLERANCE:
            self.gripper_requested.emit(row.target)

    def sync_to_current(self):
        for name, row in self._all_rows():
            row.set_target(self._current.get(name, 0.0), touched=False)
        self.state_changed.emit()
