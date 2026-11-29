"""The gripper's quick buttons and state (Κίνηση); its slider is the «End effector» row of the joints panel (docs/decisions/0027)."""

import math

from ..qt import QtWidgets, Signal

MAX_DEG = 70            # the limit of the URDF


class GripperPanel(QtWidgets.QWidget):
    goal_requested = Signal(float)      # radians
    usable_changed = Signal(bool)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._ready = self._known = False
        self.close_button = QtWidgets.QPushButton("Κλείσε")
        self.open_button = QtWidgets.QPushButton("Άνοιξε")
        self.close_button.clicked.connect(lambda: self.goal_requested.emit(0.0))
        self.open_button.clicked.connect(lambda: self.goal_requested.emit(math.radians(MAX_DEG)))
        self.status = QtWidgets.QLabel()
        self.status.setProperty("muted", True)
        row = QtWidgets.QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        for w in (QtWidgets.QLabel("End effector"), self.close_button, self.open_button):
            row.addWidget(w)
        row.addWidget(self.status, 1)
        self.status.setWordWrap(True)
        self._update()

    def set_ready(self, ready: bool):
        if ready != self._ready:
            self._ready = ready
            self._update()

    def set_known(self, known: bool):
        self._known = known
        self._update()

    def set_status(self, text: str):
        self.status.setText(text)

    def _update(self):
        usable = self._ready and self._known
        self.close_button.setEnabled(usable)
        self.open_button.setEnabled(usable)
        self.status.setText("" if usable else "Ο gripper_controller δεν τρέχει." if not self._ready
                            else "Άγνωστη γωνία: το Pi δεν μετρά την αρπάγη (βαθμονόμηση, enabled).")
        self.usable_changed.emit(usable)
