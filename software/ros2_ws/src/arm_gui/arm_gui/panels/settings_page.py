"""Ρυθμίσεις: the connection with the arm (a chain of checks) and the map of the ROS 2 nodes."""

from ..qt import QtWidgets, Signal
from .node_map import NodeMapView


class SettingsPage(QtWidgets.QWidget):
    theme_requested = Signal(str)

    def __init__(self, connection: QtWidgets.QWidget, parent=None, system: QtWidgets.QWidget | None = None):
        super().__init__(parent)
        self.stack = QtWidgets.QStackedWidget()
        outer = QtWidgets.QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(self.stack)

        # page 0: the connection, and a card that leads to the map
        home = QtWidgets.QWidget()
        row = QtWidgets.QHBoxLayout(home)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(16)
        row.addWidget(connection, 3)

        side = QtWidgets.QVBoxLayout()
        side.setSpacing(16)
        nodes = QtWidgets.QFrame()
        nodes.setProperty("card", True)
        n = QtWidgets.QVBoxLayout(nodes)
        n.setContentsMargins(20, 18, 20, 20)
        n.setSpacing(10)
        title = QtWidgets.QLabel("Τα nodes του ROS 2")
        title.setProperty("heading", "2")
        text = QtWidgets.QLabel("Ποια προγράμματα τρέχουν στο PC και στο Pi, και ποια μηνύματα ανταλλάσσουν.")
        text.setWordWrap(True)
        text.setProperty("muted", True)
        self.node_count = QtWidgets.QLabel("—")
        self.node_count.setProperty("big", True)
        self.open_map = QtWidgets.QPushButton("Δες τον χάρτη")
        self.open_map.clicked.connect(lambda: self.stack.setCurrentIndex(1))
        for w in (title, text, self.node_count, self.open_map):
            n.addWidget(w)
        side.addWidget(nodes)

        look = QtWidgets.QFrame()
        look.setProperty("card", True)
        lk = QtWidgets.QHBoxLayout(look)
        lk.setContentsMargins(20, 14, 14, 14)
        label = QtWidgets.QLabel("Θέμα")
        label.setProperty("heading", "3")
        lk.addWidget(label)
        lk.addStretch(1)
        for key, name in (("dark", "Σκούρο"), ("light", "Φωτεινό")):
            b = QtWidgets.QPushButton(name)
            b.clicked.connect(lambda _=False, k=key: self.theme_requested.emit(k))
            lk.addWidget(b)
        side.addWidget(look)
        if system is not None:                         # the controllers of ros2_control
            side.addWidget(system, 1)
        else:
            side.addStretch(1)
        row.addLayout(side, 2)
        self.stack.addWidget(home)

        # page 1: the map
        page = QtWidgets.QWidget()
        col = QtWidgets.QVBoxLayout(page)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(12)
        top = QtWidgets.QHBoxLayout()
        back = QtWidgets.QPushButton("← Πίσω στη σύνδεση")
        back.clicked.connect(lambda: self.stack.setCurrentIndex(0))
        heading = QtWidgets.QLabel("Τα nodes του συστήματος")
        heading.setProperty("heading", "1")
        hint = QtWidgets.QLabel("Κάθε κουτί είναι ένα πρόγραμμα, κάθε βέλος ένα topic. "
                                "Διακεκομμένο: action. Μπλε: η σύνδεση με το Pi.")
        hint.setProperty("muted", True)
        top.addWidget(back)
        top.addSpacing(12)
        top.addWidget(heading)
        top.addStretch(1)
        col.addLayout(top)
        col.addWidget(hint)
        self.map = NodeMapView()
        col.addWidget(self.map, 1)
        self.stack.addWidget(page)

    @property
    def map_shown(self) -> bool:
        return self.isVisible() and self.stack.currentIndex() == 1
