"""The buttons of a CAD view, on the 3D view itself: turn, move, zoom, fit and the standard sides."""

import math

from .. import theme
from ..qt import Qt, QtCore, QtGui, QtWidgets, Signal

TOOLS = (("turn", "Γύρισε"), ("pan", "Μετακίνησε"), ("zoom", "Ζουμ"))
VIEWS = (("Αρχική", None), ("Μπροστά", (90.0, 0.0)), ("Πίσω", (-90.0, 0.0)), ("Δεξιά", (0.0, 0.0)),
         ("Αριστερά", (180.0, 0.0)), ("Πάνω", (0.0, 90.0)))


def icon(kind: str, colour: str) -> QtGui.QIcon:
    size = 22
    image = QtGui.QPixmap(2 * size, 2 * size)
    image.fill(Qt.transparent)
    p = QtGui.QPainter(image)
    p.setRenderHint(QtGui.QPainter.Antialiasing)
    p.scale(2, 2)
    p.setPen(QtGui.QPen(QtGui.QColor(colour), 1.8, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
    c = size / 2

    def line(*xy):
        p.drawPolyline(QtGui.QPolygonF([QtCore.QPointF(xy[i], xy[i + 1]) for i in range(0, len(xy), 2)]))

    if kind == "turn":
        p.drawArc(QtCore.QRectF(3, 3, 16, 16), 40 * 16, 280 * 16)
        x, y = c + 8 * math.cos(math.radians(40)), c - 8 * math.sin(math.radians(40))
        line(x - 5, y, x, y, x, y - 5)
    elif kind == "pan":
        line(c, 3, c, 19)
        line(3, c, 19, c)
        for a, b in ((0, -1), (0, 1), (-1, 0), (1, 0)):
            x, y = c + 8 * a, c + 8 * b
            line(x - 2.6 * (a + b), y - 2.6 * (b + a), x, y, x - 2.6 * (a - b), y - 2.6 * (b - a))
    elif kind in ("zoom", "in", "out"):
        p.drawEllipse(QtCore.QRectF(3, 3, 12, 12))
        line(13.5, 13.5, 19, 19)
        if kind != "zoom":
            line(6.5, 9, 11.5, 9)
        if kind == "in":
            line(9, 6.5, 9, 11.5)
    elif kind == "fit":
        for x, y, a, b in ((3, 3, 1, 1), (19, 3, -1, 1), (3, 19, 1, -1), (19, 19, -1, -1)):
            line(x + 5 * a, y, x, y, x, y + 5 * b)
        p.drawRect(QtCore.QRectF(8.5, 8.5, 5, 5))
    elif kind == "view":
        line(c, 2.5, 18.5, 6.5, 18.5, 15, c, 19.5, 3.5, 15, 3.5, 6.5, c, 2.5)
        line(3.5, 6.5, c, 10.8, 18.5, 6.5)
        line(c, 10.8, c, 19.5)
    p.end()
    image.setDevicePixelRatio(2)
    return QtGui.QIcon(image)


class ViewTools(QtWidgets.QFrame):
    tool_chosen = Signal(str)
    zoom_clicked = Signal(float)     # times bigger
    fit_clicked = Signal()
    view_clicked = Signal(object)    # (view, tilt) in degrees, or None: the first view

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("view_tools")
        row = QtWidgets.QHBoxLayout(self)
        row.setContentsMargins(6, 6, 6, 6)
        row.setSpacing(4)
        self.buttons = {}
        group = QtWidgets.QButtonGroup(self)
        for key, text in TOOLS:
            b = self._button(key, text, f"{text} με το αριστερό κουμπί του ποντικιού")
            b.setCheckable(True)
            b.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
            b.setText(text)
            b.clicked.connect(lambda _=False, k=key: self.tool_chosen.emit(k))
            group.addButton(b)
            row.addWidget(b)
        self.buttons["turn"].setChecked(True)
        for key, text, action in (("out", "Μικρότερο", lambda: self.zoom_clicked.emit(1 / 1.25)),
                                  ("in", "Μεγαλύτερο", lambda: self.zoom_clicked.emit(1.25)),
                                  ("fit", "Χώρεσε όλο τον βραχίονα", self.fit_clicked.emit)):
            b = self._button(key, text, text)
            b.clicked.connect(lambda _=False, a=action: a())
            row.addWidget(b)
        b = self._button("view", "Όψη", "Έτοιμες όψεις")
        b.setPopupMode(QtWidgets.QToolButton.InstantPopup)
        b.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        b.setText("Όψη")
        self.menu = QtWidgets.QMenu(b)
        for text, angles in VIEWS:
            self.menu.addAction(text).triggered.connect(lambda _=False, a=angles: self.view_clicked.emit(a))
        b.setMenu(self.menu)
        row.addWidget(b)
        self.retheme()

    def _button(self, key, text, tip):
        b = self.buttons[key] = QtWidgets.QToolButton()
        b.setToolTip(tip)
        b.setAccessibleName(text)
        b.setIconSize(QtCore.QSize(22, 22))
        b.setAutoRaise(True)
        return b

    def retheme(self):
        for key, button in self.buttons.items():
            button.setIcon(icon(key, theme.current().fg))

    def mousePressEvent(self, event):
        event.accept()               # between the buttons: not a drag of the view

    def choose(self, key: str):
        self.buttons[key].setChecked(True)
        self.tool_chosen.emit(key)
