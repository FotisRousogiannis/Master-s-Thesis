"""The arm as it is now, large, for Κίνηση: the meshes, the angle of every joint next to it, and the target as a dashed
line. Same drawing as the small preview of the calibration (QPainter, no OpenGL)."""

import math

import numpy as np

from .. import theme
from ..qt import Qt, QtCore, QtGui, QtWidgets
from .view_tools import ViewTools
from .calibration_widgets import ArmPreview, display_name

CHAIN = [f"joint_{i}" for i in range(1, 7)]
LABELLED = [*CHAIN, "gripper"]
TOOL_M = 0.2            # flange → between the fingers, for the dashed line


class ArmView(ArmPreview):
    MIDDLE, SPAN = np.array([0.0, 0.0, 0.62]), 1.6      # the upright arm fits; the wheel zooms
    STILL_MS, MOVED = 350, math.radians(0.3)
    LABEL_W, LABEL_H, LABEL_GAP = 104, 44, 110

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumSize(540, 460)
        self.setSizePolicy(QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Expanding)
        self._timer.stop()
        self._zoom, self._middle = 1.0, self.MIDDLE.copy()      # what is in the centre of the view: turning is about it
        self.tool, self._doing = "turn", None
        self.tools = ViewTools(self)
        self.tools.tool_chosen.connect(self._set_tool)
        self.tools.zoom_clicked.connect(lambda f: self._zoom_by(f, QtCore.QPointF(self.rect().center())))
        self.tools.fit_clicked.connect(self.fit)
        self.tools.view_clicked.connect(self.look_from)
        self.positions, self.targets = {}, {}           # rad
        self._drawn, self._image, self._still = None, None, False
        self._redraw = QtCore.QTimer(self, singleShot=True)     # at most ~12 pictures a second
        self._redraw.timeout.connect(self._refresh)
        self._settle = QtCore.QTimer(self, singleShot=True)     # at rest: once in full detail
        self._settle.timeout.connect(self._settled)
        self._seen = None                               # what was loaded at the last look
        self._loading_timer = QtCore.QTimer(self)       # another view may be the one that loads: look now and then
        self._loading_timer.timeout.connect(self._look_for_model)
        self._loading_timer.start(300)
        self.setToolTip("Ρόδα: ζουμ εκεί που δείχνεις · μεσαίο ή δεξί κουμπί (ή Shift): μετακίνηση · διπλό κλικ: αρχική όψη")

    # it shows the arm, it does not animate
    def showEvent(self, event):
        QtWidgets.QWidget.showEvent(self, event)
        self._refresh()

    def hideEvent(self, event):
        QtWidgets.QWidget.hideEvent(self, event)

    def set_state(self, positions: dict, targets: dict):
        targets = dict(targets)
        new_targets, self.targets = targets != self.targets, targets
        self.positions = dict(positions)
        moved = self._drawn is None or any(abs(self.positions.get(n, 0.0) - self._drawn.get(n, 0.0)) > self.MOVED
                                           for n in LABELLED) or set(self.positions) != set(self._drawn)
        if moved and self.isVisible() and not self._redraw.isActive():
            self._redraw.start(33 if ArmPreview._detail else 80)
        elif new_targets:
            self.update()

    def _refresh(self):
        self._image, self._still = None, False
        self._drawn = dict(self.positions)
        self._settle.stop()
        if not ArmPreview._detail:                      # with OpenGL every picture is already the full one
            self._settle.start(self.STILL_MS)
        self.update()

    def _settled(self):
        if self._drag is None:
            self._image, self._still = None, True
            self._drawn = dict(self.positions)
            self.update()

    def _look_for_model(self):
        now = ArmPreview._model is not None, ArmPreview._detail is not None
        if now != self._seen:
            self._seen = now
            if self.isVisible():
                self._refresh()
        if ArmPreview._model is False or ArmPreview._detail or (ArmPreview._model and not ArmPreview._loading):
            self._loading_timer.stop()

    def model_angles(self, joint=None, direction=None, phase=None) -> dict:
        return {n: (self._drawn or {}).get(n, 0.0) for n in LABELLED}

    # ---------------------------------------------------------------- mouse
    def _set_view(self, turn):
        self._turn = turn
        self._refresh()

    def _set_tool(self, tool: str):
        self.tool = tool
        self._cursor()

    def _cursor(self):
        shape = {"turn": Qt.OpenHandCursor, "pan": Qt.SizeAllCursor, "zoom": Qt.SizeVerCursor}[self._doing or self.tool]
        self.setCursor(Qt.ClosedHandCursor if self._doing == "turn" else shape)

    def _scale(self) -> float:
        """Pixels per metre."""
        return min(self.width(), self.height() - 24) * self._zoom / self.SPAN

    def _pan_by(self, dx, dy):
        """The arm follows the pointer; never so far that it is lost."""
        middle = self._middle - (dx * self._turn[0] - dy * self._turn[1]) / self._scale()
        away = middle - self.MIDDLE
        self._middle = self.MIDDLE + away * min(1.0, 2.0 / max(np.linalg.norm(away), 1e-9))
        self._refresh()

    def _zoom_by(self, factor, at):
        """What is under `at` stays there."""
        before = self._scale()
        self._zoom = max(0.4, min(12.0, self._zoom * factor))
        dx, dy = at.x() - self.width() / 2, at.y() - (self.height() + 24) / 2
        change = 1 / before - 1 / self._scale()
        self._middle = self._middle + change * (dx * self._turn[0] - dy * self._turn[1])
        self._refresh()

    def fit(self):
        """The whole arm, as it is now, in the middle."""
        model = ArmPreview._coarse
        if model is None:
            return
        points = model.triangles(self.model_angles())[0].reshape(-1, 3)
        x, y, away = self._view(points)
        centre = [(v.max() + v.min()) / 2 for v in (x, y, away)]
        self._middle = self._turn.T @ np.array(centre)          # the rows of _turn are perpendicular and of length one
        room_w, room_h = self.width() - 2 * self.LABEL_W - 120, self.height() - 160
        wanted = min(room_w / max(np.ptp(x), 0.05), room_h / max(np.ptp(y), 0.05))
        self._zoom = max(0.4, min(12.0, wanted * self.SPAN / min(self.width(), self.height() - 24)))
        self._refresh()

    def look_from(self, angles):
        if angles is None:
            self._zoom, self._middle = 1.0, self.MIDDLE.copy()
            self._set_view(self._home_view())
        else:
            self._set_view(self._side(*angles))
            self.fit()

    def mousePressEvent(self, event):
        other = event.button() in (Qt.MiddleButton, Qt.RightButton) or event.modifiers() & Qt.ShiftModifier
        self._doing = "pan" if other else self.tool
        self._drag = event.pos()
        self._grip = QtCore.QPointF(event.pos())
        self._cursor()

    def mouseMoveEvent(self, event):
        if self._drag is None:
            return
        d = event.pos() - self._drag
        self._drag = event.pos()
        if self._doing == "pan":
            self._pan_by(d.x(), d.y())
        elif self._doing == "zoom":
            self._zoom_by(1.008 ** -d.y(), self._grip)
        else:
            self._turn_by(d)

    def mouseReleaseEvent(self, event):
        self._drag, self._doing = None, None
        self._cursor()
        self._refresh()

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.look_from(None)

    def wheelEvent(self, event):
        event.accept()
        self._zoom_by(1.0015 ** event.angleDelta().y(), QtCore.QPointF(event.pos()))

    def changeEvent(self, event):
        if event.type() in (QtCore.QEvent.StyleChange, QtCore.QEvent.PaletteChange) and hasattr(self, "tools"):
            self.tools.retheme()
        super().changeEvent(event)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        size = self.tools.sizeHint()
        self.tools.setGeometry(max(0, (self.width() - size.width()) // 2), self.height() - size.height() - 10,
                               min(size.width(), self.width()), size.height())
        self._refresh()

    # ---------------------------------------------------------------- drawing
    def _screen(self, points):
        """Pixels of points (n, 3), as _draw_model places them."""
        middle, span = self._fit
        x, y, _ = self._view(np.atleast_2d(points))
        cx, cy, _ = self._view(middle)
        scale = min(self.width(), self.height() - 24) / span
        return self.width() / 2 + (x - cx) * scale, (self.height() + 24) / 2 - (y - cy) * scale

    def _skeleton(self, angles: dict):
        """Base, the six joints and the point between the fingers."""
        model = type(self)._model
        points = [np.zeros(3)]
        for name in CHAIN:
            found = model.joint_axis(name, angles)
            points.append(found[0])
        flange = model.poses(angles).get("tool0", model.poses(angles)["link_6"])
        points.append((flange @ [0.0, 0.0, TOOL_M, 1.0])[:3])
        return np.array(points)

    def paintEvent(self, _event):
        t = theme.current()
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.Antialiasing)
        w, h = self.width(), self.height()
        path = QtGui.QPainterPath()
        path.addRoundedRect(QtCore.QRectF(self.rect()), 24, 24)
        p.setClipPath(path)
        p.fillRect(self.rect(), QtGui.QColor(t.viewport))
        cls = type(self)
        if not cls._model:
            p.setPen(QtGui.QColor(t.muted))
            p.drawText(self.rect(), Qt.AlignCenter, "Το μοντέλο του βραχίονα δεν φορτώθηκε." if cls._model is False
                       else "Φορτώνει ο βραχίονας…")
            p.end()
            return
        self._fit = self._middle, self.SPAN / self._zoom
        if self._drawn is None:
            self._drawn = dict(self.positions)
        if self._image is None:
            self._image = self._gl_image(w, h, None, 0.0, self.model_angles(), cls._model, t)
        if self._image is None:
            self._image = QtGui.QImage(w, h, QtGui.QImage.Format_ARGB32_Premultiplied)
            self._image.fill(QtGui.QColor(t.viewport))
            q = QtGui.QPainter(self._image)
            q.setRenderHint(QtGui.QPainter.Antialiasing, self._still)
            self._draw_model(q, t, w, h, None, 0, 0.0, cls._model if self._still else cls._coarse)
            q.end()
        p.drawImage(0, 0, self._image)
        self._draw_target(p, t)
        self._draw_labels(p, t)
        self._draw_legend(p, t)
        p.end()

    def _draw_target(self, p, t):
        if not self.targets:
            return
        angles = {**self.model_angles(), **self.targets}
        xs, ys = self._screen(self._skeleton(angles))
        p.setPen(QtGui.QPen(QtGui.QColor(t.select), 3, Qt.DashLine, Qt.RoundCap, Qt.RoundJoin))
        p.setBrush(Qt.NoBrush)
        p.drawPolyline(QtGui.QPolygonF([QtCore.QPointF(x, y) for x, y in zip(xs, ys)]))
        p.setPen(Qt.NoPen)
        p.setBrush(QtGui.QColor(t.select))
        p.drawEllipse(QtCore.QPointF(xs[-1], ys[-1]), 5, 5)

    def label_places(self) -> dict:
        """{joint: (point on the arm, rectangle)}: two columns at the sides, so that no label covers another."""
        points = self._skeleton(self.model_angles())
        xs, ys = self._screen(points[1:])
        spots = {n: (float(x), float(y)) for n, x, y in zip(LABELLED, xs, ys)}
        order = sorted(spots, key=lambda n: spots[n][0])
        places, pad, top, foot = {}, 14, 56, 68         # the tools are at the foot
        left = max(pad, spots[order[0]][0] - self.LABEL_GAP - self.LABEL_W)
        right = min(self.width() - pad - self.LABEL_W, spots[order[-1]][0] + self.LABEL_GAP)
        left, right = min(left, self.width() / 2 - self.LABEL_W - pad), max(right, self.width() / 2 + pad)
        for names, x in ((order[:3], left), (order[3:], right)):
            names = sorted(names, key=lambda n: spots[n][1])
            room = max(1.0, (self.height() - top - foot - self.LABEL_H) / max(1, len(names) - 1))
            step = min(room, self.LABEL_H + 10)
            rows = []
            for i, name in enumerate(names):             # next to its joint, but below the one before it
                y = spots[name][1] - self.LABEL_H / 2
                rows.append(max(y, rows[-1] + step) if rows else max(y, top))
            over = rows[-1] + self.LABEL_H + foot - self.height() if rows else 0
            for i in range(len(rows) - 1, -1, -1):       # and back up, if the last one fell off the bottom
                limit = self.height() - foot - self.LABEL_H - (len(rows) - 1 - i) * step
                rows[i] = min(rows[i], limit) if over > 0 else rows[i]
            for name, y in zip(names, rows):
                places[name] = spots[name], QtCore.QRectF(x, y, self.LABEL_W, self.LABEL_H)
        return places

    def _draw_labels(self, p, t):
        small, big = QtGui.QFont(p.font()), QtGui.QFont(p.font())
        small.setPixelSize(12)
        big.setPixelSize(18)
        big.setBold(True)
        for name, ((x, y), rect) in self.label_places().items():
            known, target = self.positions.get(name), self.targets.get(name)
            edge = QtCore.QPointF(rect.right() if rect.left() < self.width() / 2 else rect.left(), rect.center().y())
            p.setPen(QtGui.QPen(QtGui.QColor(t.muted), 1.2))
            p.drawLine(edge, QtCore.QPointF(x, y))
            p.setPen(Qt.NoPen)
            p.setBrush(QtGui.QColor(t.fg if known is not None else t.muted))
            p.drawEllipse(QtCore.QPointF(x, y), 3.5, 3.5)
            p.setBrush(QtGui.QColor(t.info_bg if target is not None else t.surface))
            p.drawRoundedRect(rect, 10, 10)
            p.setPen(QtGui.QColor(t.select if target is not None else t.muted))
            p.setFont(small)
            title = "End effector" if name == "gripper" else display_name(name)
            if target is not None:
                title = ("EE" if name == "gripper" else title) + f" → {math.degrees(target):.0f}°"
            p.drawText(rect.adjusted(10, 4, -4, 0), Qt.AlignLeft | Qt.AlignTop, title)
            p.setPen(QtGui.QColor(t.fg if known is not None else t.muted))
            p.setFont(big)
            p.drawText(rect.adjusted(10, 0, -4, -3), Qt.AlignLeft | Qt.AlignBottom,
                       "—" if known is None else f"{math.degrees(known):.1f}°")

    def _draw_legend(self, p, t):
        font = QtGui.QFont(p.font())
        font.setPixelSize(12)
        font.setBold(False)
        p.setFont(font)
        p.setPen(QtGui.QColor(t.muted))
        p.drawText(QtCore.QRectF(18, 14, 420, 20), Qt.AlignLeft | Qt.AlignVCenter,
                   "τώρα" + ("      ┄┄ στόχος" if self.targets else ""))
