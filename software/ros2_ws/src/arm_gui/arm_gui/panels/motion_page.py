"""Κίνηση: the arm in 3D, and at its side the joints and «Πήγαινε σε» (docs/decisions/0029)."""

from ..qt import QtWidgets


SIDE_WIDTH = 524


class MotionPage(QtWidgets.QWidget):
    def __init__(self, view, windows: list, joints, moveit, parent=None):
        super().__init__(parent)
        row = QtWidgets.QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(16)
        left = QtWidgets.QVBoxLayout()
        left.setSpacing(10)
        left.addWidget(view, 1)
        tools = QtWidgets.QHBoxLayout()
        for w in windows:
            tools.addWidget(w)
        tools.addStretch(1)
        left.addLayout(tools)
        row.addLayout(left, 1)
        side = QtWidgets.QWidget()
        column = QtWidgets.QVBoxLayout(side)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(16)
        column.addWidget(joints)
        column.addWidget(moveit)
        column.addStretch(1)
        scroll = QtWidgets.QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QtWidgets.QFrame.NoFrame)
        scroll.setHorizontalScrollBarPolicy(1)                  # never: the column has a fixed width
        scroll.setWidget(side)
        scroll.setFixedWidth(SIDE_WIDTH)
        moveit.speed_box.setMaximumWidth(SIDE_WIDTH - 14)
        joints.setMaximumWidth(SIDE_WIDTH - 14)                 # the scroll bar never covers «Στείλε»
        moveit.setMaximumWidth(SIDE_WIDTH - 14)
        right = QtWidgets.QVBoxLayout()                         # the speed stays on screen, whatever is scrolled
        right.setSpacing(12)
        right.addWidget(moveit.speed_box)
        right.addWidget(scroll, 1)
        row.addLayout(right)
        self.view, self.joints = view, joints
        joints.state_changed.connect(lambda: view.set_state(joints.current(), joints.targets()))
