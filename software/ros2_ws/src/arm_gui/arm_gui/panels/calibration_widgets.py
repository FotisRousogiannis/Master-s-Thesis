"""Small widgets of the calibration wizard: move a joint while a button is held, and the graph of a
servo's deadband sweep (pulse → how far the encoder moved)."""

import math

import numpy as np

from .. import theme
from ..gl_renderer import GLRenderer
from ..qt import QtCore, QtGui, QtWidgets, Qt, Signal

SPEEDS = (("Αργά", 0.25), ("Μέτρια", 0.45))
MOVE_LIMIT_DEG = 0.5      # the Pi's min_move_deg: a step that moves more found the edge


class JogBox(QtWidgets.QFrame):
    """◀ Αρνητικά · γωνία · Θετικά ▶: the joint moves while a button is held, stops when released."""

    held = Signal(int)          # +1 / −1
    released = Signal()
    hovered = Signal(int)       # +1 / −1 while the mouse is over an arrow, 0 when it leaves

    def __init__(self, text="Φέρε την άρθρωση σε σημείο που να μπορεί να κινηθεί", parent=None):
        super().__init__(parent)
        self.setProperty("inset", True)
        row = QtWidgets.QHBoxLayout(self)
        row.setContentsMargins(16, 12, 16, 12)
        row.setSpacing(12)
        words = QtWidgets.QVBoxLayout()
        title = QtWidgets.QLabel(text)
        title.setProperty("heading", "3")
        title.setWordWrap(True)
        hint = QtWidgets.QLabel("Κράτα πατημένο για κίνηση, άφησε για στάση. Πλήκτρα ← →, Space = διακοπή.")
        hint.setProperty("muted", True)
        hint.setWordWrap(True)
        words.addWidget(title)
        words.addWidget(hint)
        row.addLayout(words, 1)
        self.minus = self._button("◀  Αρνητικά", -1)
        self.angle = QtWidgets.QLabel("—")
        self.angle.setProperty("big", True)
        self.angle.setMinimumWidth(110)
        self.angle.setAlignment(Qt.AlignCenter)
        self.plus = self._button("Θετικά  ▶", 1)
        self.speed = QtWidgets.QComboBox()
        for label, value in SPEEDS:
            self.speed.addItem(label, value)
        row.addWidget(self.minus)
        row.addWidget(self.angle)
        row.addWidget(self.plus)
        row.addWidget(self.speed)

    def _button(self, text, direction):
        button = QtWidgets.QPushButton(text)
        button.setMinimumHeight(48)
        button.setAutoRepeat(False)
        button.pressed.connect(lambda: self.held.emit(direction))
        button.released.connect(self.released.emit)
        button.setProperty("direction", direction)
        button.installEventFilter(self)
        return button

    def eventFilter(self, obj, event):
        if event.type() == QtCore.QEvent.Enter:
            self.hovered.emit(obj.property("direction") or 0)
        elif event.type() == QtCore.QEvent.Leave:
            self.hovered.emit(0)
        return False

    def set_angle(self, degrees):
        self.angle.setText("—" if degrees is None else f"{degrees:+.1f}°")

    def set_enabled(self, enabled: bool, why: str = ""):
        for b in (self.minus, self.plus):
            b.setEnabled(enabled)
            b.setToolTip("" if enabled else why)


def display_name(joint: str) -> str:
    """joint_1 → Joint 1, gripper → Αρπάγη (what the user reads; the file keeps its names)."""
    if joint == "gripper":
        return "Αρπάγη"
    return joint.replace("_", " ").capitalize()


def _mix(a: str, b: str, f: float) -> str:
    ca, cb = QtGui.QColor(a), QtGui.QColor(b)
    return QtGui.QColor(round(ca.red() + (cb.red() - ca.red()) * f), round(ca.green() + (cb.green() - ca.green()) * f),
                        round(ca.blue() + (cb.blue() - ca.blue()) * f)).name()


def step_colour(index: int, steps: int, t) -> str:
    """The colour of dash `index` of `steps`: graded from red (first) through yellow to green (last)."""
    f = index / max(steps - 1, 1)
    return _mix(t.error, t.warn, f * 2) if f <= 0.5 else _mix(t.warn, t.ok, (f - 0.5) * 2)


def progress_colour(done: int, steps: int, t) -> str:
    """The colour of the progress so far: that of the last dash done (red → yellow → green)."""
    return t.raised if done <= 0 else step_colour(min(done, steps) - 1, steps, t)


class JointRow(QtWidgets.QWidget):
    """One joint in the list: a dot, its name, and a bar of one dash per step that fills as steps are done
    (red → yellow → green); the dot turns green when all are done."""

    def __init__(self, joint: str, steps: int, parent=None):
        super().__init__(parent)
        self.joint, self.steps, self.done = joint, steps, set()
        self.setAttribute(Qt.WA_TransparentForMouseEvents, True)    # clicks select the list item
        row = QtWidgets.QHBoxLayout(self)
        row.setContentsMargins(12, 8, 12, 8)
        row.setSpacing(12)
        self.dot = QtWidgets.QLabel()
        self.dot.setFixedSize(12, 12)
        row.addWidget(self.dot)
        column = QtWidgets.QVBoxLayout()
        column.setSpacing(6)
        self.name = QtWidgets.QLabel(display_name(joint))
        self.name.setProperty("heading", "3")
        column.addWidget(self.name)
        bar = QtWidgets.QHBoxLayout()
        bar.setSpacing(4)
        self.dashes = []
        for _ in range(steps):
            dash = QtWidgets.QFrame()
            dash.setFixedHeight(5)
            bar.addWidget(dash)
            self.dashes.append(dash)
        column.addLayout(bar)
        row.addLayout(column, 1)
        self.set_done(set())

    def set_done(self, done):
        self.done = set(done)
        t = theme.current()
        count = len(self.done)
        for i, dash in enumerate(self.dashes):
            colour = step_colour(i, self.steps, t) if i in self.done else t.raised
            dash.setStyleSheet(f"background: {colour}; border-radius: 2px;")
        dot = t.ok if count >= self.steps else progress_colour(count, self.steps, t)
        self.dot.setStyleSheet(f"background: {dot}; border-radius: 6px;")
        self.setToolTip(f"{count} από {self.steps} βήματα")


class ArmPreview(QtWidgets.QWidget):
    """A small 3D sketch of the arm in a working pose (not upright), with the chosen joint highlighted and
    moving back and forth: the motion that joint should make. ◀ / ▶ hovered or held: only that way.

    Lengths are those of the Fusion model rounded (base 0.24 m, upper arm 0.60, forearm 0.54, wrist 0.12):
    enough to recognise the motion, not a measurement."""

    REST = {"joint_1": 25.0, "joint_2": 30.0, "joint_3": 75.0, "joint_4": 0.0, "joint_5": 40.0,
            "joint_6": 0.0, "gripper": 0.5}
    LINKS = (0.24, 0.60, 0.54, 0.12, 0.10)          # base→shoulder, upper arm, forearm, wrist, gripper
    AMPLITUDE = 22.0                                # degrees the animated joint swings
    PERIOD_S = 2.4

    # the real arm (arm_mesh.ArmModel, the Fusion meshes): a working pose in the joints of the URDF, degrees
    # the working pose Fotis chose (degrees from the upright zero of the URDF, 2026-11-28)
    MODEL_REST = {"joint_1": 0.0, "joint_2": 10.0, "joint_3": 154.0, "joint_4": 0.0, "joint_5": -46.0,
                  "joint_6": 0.0,                     # as Fotis set it in RViz (MotionPlanning → Joints)
                  "gripper": 25.0}                    # half open (arm_mesh: 0 = fingers touching, + = open)
    GRIPPER_RANGE = (0.0, 70.0)                       # where the animation keeps the gripper
    RING_M = 0.085                                    # radius of the ring drawn around the chosen joint's axis
    FRAMES = 30                                       # frames of one swing, drawn once and kept
    _coarse = None                                    # with fewer triangles: while it is turned by hand
    _detail = None                                    # {link: vertices} of the full meshes, for OpenGL
    _model = None                                     # loaded once, in the background, for every preview
    _loading = False
    model_loaded = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumSize(200, 230)
        self.setCursor(Qt.OpenHandCursor)
        self.setToolTip("Σύρε με το ποντίκι για να γυρίσεις τον βραχίονα· διπλό κλικ: πίσω στην πλάγια όψη")
        self.joint, self.direction, self.phase = None, 0, 0.0
        self._timer = QtCore.QTimer(self)              # runs only while on screen
        self._timer.timeout.connect(self._tick)
        self._fit = None                               # (centre, size) of the model, the same from every side
        self._drag, self._turn = None, self._home_view()
        self._frames = {}                              # (joint, direction, frame, size, theme) → QPixmap
        self.model_loaded.connect(self.update)
        self.load_model()

    def load_model(self, wait=False):
        """The meshes take a second or two: read in a thread; the sketch shows until then."""
        cls = ArmPreview                               # one model for every view, whatever its class
        if cls._model is not None or cls._loading:
            return

        def work():
            try:
                from ..arm_mesh import ArmModel

                model = ArmModel()
                cls._coarse = model.coarser(0.05, 0.016)
                cls._model = model
                if detail:                              # the full meshes, for OpenGL: seconds the first time
                    self._tell_loaded()
                    from .. import arm_detail

                    cls._detail = arm_detail.load() or None
            except Exception as exc:                   # no package / meshes: the sketch stays
                cls._model, cls.load_error = False, f"{type(exc).__name__}: {exc}"
            cls._loading = False
            self._tell_loaded()

        cls._loading = True
        # only where it can be drawn; asked here, because only the thread of the GUI may touch OpenGL
        detail = not wait and GLRenderer.get() is not None
        if wait:
            work()
        else:
            import threading

            threading.Thread(target=work, daemon=True).start()

    def _tell_loaded(self):
        try:
            self.model_loaded.emit()
        except RuntimeError:                           # the widget is gone
            pass

    def _gl_image(self, w, h, joint, phase, angles, model, t):
        """The arm in full detail, or None: no OpenGL here, or the meshes are still loading."""
        renderer, meshes = GLRenderer.get(), ArmPreview._detail
        if renderer is None or not meshes:
            return None
        middle, span = self._fit
        tint = ()
        if joint == "gripper":
            c = QtGui.QColor(t.select)
            tint = model.moved_by("gripper"), (c.redF(), c.greenF(), c.blueF()), 0.5 + 0.5 * math.sin(2 * math.pi * phase)
        try:
            renderer.upload(meshes)
            return renderer.render(w, h, self.devicePixelRatioF(), model.poses(angles), self._turn, middle,
                                   min(w, h - 24) / span, 12, QtGui.QColor(t.viewport), tint)
        except Exception as exc:                       # a driver that gives up: draw without it from now on
            GLRenderer.give_up()
            ArmPreview.load_error = f"OpenGL: {exc}"
            return None

    def showEvent(self, event):
        self._timer.start(80)                    # = PERIOD_S / FRAMES: each tick a new frame
        super().showEvent(event)

    def hideEvent(self, event):
        self._timer.stop()
        super().hideEvent(event)

    def show_joint(self, joint):
        self.joint, self.direction, self.phase = joint, 0, 0.0
        self.update()

    def show_direction(self, direction: int):
        """+1 / −1: only that way (an arrow hovered or held); 0: back and forth."""
        if direction != self.direction:
            self.direction, self.phase = direction, 0.0

    def _tick(self):
        self.phase = (self.phase + 0.08 / self.PERIOD_S) % 1.0
        self.update()

    def offset(self, direction=None, phase=None) -> float:
        """Degrees added to the chosen joint: a swing, or a ramp one way and back to the start."""
        direction = self.direction if direction is None else direction
        phase = self.phase if phase is None else phase
        if direction:
            return direction * self.AMPLITUDE * 1.4 * min(phase / 0.8, 1.0)
        return self.AMPLITUDE * math.sin(2 * math.pi * phase)

    def angles(self) -> dict:
        a = dict(self.REST)
        if self.joint in a:
            if self.joint == "gripper":
                a["gripper"] = 0.5 + 0.5 * (self.offset() / (self.AMPLITUDE * 1.4))
            else:
                a[self.joint] += self.offset()
        return a

    # ---------------------------------------------------------------- geometry
    def points(self, a: dict) -> list:
        """3D points of the chain (z up): base, shoulder, elbow, wrist, flange, tip; and the direction
        (unit, in the vertical plane of the arm) of each link, for the roll rings."""
        yaw = math.radians(a["joint_1"])
        base, upper, fore, wrist, grip = self.LINKS
        pts2 = [(0.0, 0.0), (0.0, base)]                          # (forward, up) in the arm's plane
        angle = math.radians(a["joint_2"])                         # from vertical, forward positive
        for length, extra in ((upper, None), (fore, "joint_3"), (wrist, "joint_5"), (grip, None)):
            if extra:
                angle += math.radians(a[extra])
            x, z = pts2[-1]
            pts2.append((x + length * math.sin(angle), z + length * math.cos(angle)))
        return [(f * math.cos(yaw), f * math.sin(yaw), z) for f, z in pts2]

    @staticmethod
    def project(p, w, h):
        """Oblique view from the front-left and a little above."""
        view, tilt, scale = math.radians(-35), math.radians(18), min(w, h) * 0.62
        x, y, z = p
        sx = x * math.cos(view) - y * math.sin(view)
        depth = x * math.sin(view) + y * math.cos(view)
        sy = z * math.cos(tilt) - depth * math.sin(tilt)
        return QtCore.QPointF(w * 0.36 + sx * scale, h * 0.86 - sy * scale)

    # ---------------------------------------------------------------- the real arm
    def model_angles(self, joint=None, direction=None, phase=None) -> dict:
        """Radians for arm_mesh: the working pose, the chosen joint moved (the gripper: its linkage)."""
        joint = self.joint if joint is None else joint
        a = {name: math.radians(deg) for name, deg in self.MODEL_REST.items()}
        if joint in a:
            a[joint] += math.radians(self.offset(direction, phase))
        low, high = (math.radians(v) for v in self.GRIPPER_RANGE)
        a["gripper"] = min(max(a["gripper"], low), high)
        return a

    def _paint_model(self, p, t, w, h):
        """The frame of now, if drawn (≈ 150 ms each for ~7 000 triangles: a thread draws them, once);
        until it is, the nearest one before it."""
        if ArmPreview._detail and GLRenderer.get() is not None:     # fast enough to draw every time
            self._draw_model(p, t, w, h, self.joint, self.direction, self.phase)
            return
        key = (self.joint, self.direction, w, h, t.name)
        frames = self._frames.get(key)
        if frames is None:
            if len(self._frames) > 6:                   # a few joints' worth
                self._frames.clear()
            frames = self._frames[key] = [None] * self.FRAMES
        if self._drag is None:
            self._render_in_background(key)
        frame = int(self.phase * self.FRAMES) % self.FRAMES
        image = next((frames[(frame - k) % self.FRAMES] for k in range(self.FRAMES)
                      if frames[(frame - k) % self.FRAMES] is not None), None)
        if image is not None:
            p.drawImage(0, 0, image)
        else:
            # turning, or just turned: at once and coarse, until the full frames of this view are ready
            p.save()
            self._draw_model(p, t, w, h, self.joint, self.direction, self.phase, type(self)._coarse)
            p.restore()

    def _render_in_background(self, key):
        """One thread per preview draws the missing frames of the wanted key (the newest one asked)."""
        self._wanted = key
        if not getattr(self, "_drawing", False):
            self._drawing = True
            QtCore.QTimer.singleShot(0, self._draw_next_frame)

    def _draw_next_frame(self):
        """One missing frame (≈ 45 ms), then back to the event loop: the window stays responsive, and no
        second thread paints (Qt painting from two threads crashed the tests)."""
        self._drawing = False
        if not self.isVisible() or self._drag is not None:
            return
        wanted = self._wanted
        frames = self._frames.get(wanted)
        missing = [i for i, f in enumerate(frames or []) if f is None]
        if not missing:
            return
        joint, direction, w, h, name = wanted
        t = theme.THEMES.get(name, theme.current())
        now = int(self.phase * self.FRAMES) % self.FRAMES
        i = min(missing, key=lambda k: (k - now) % self.FRAMES)        # the frame about to be shown first
        image = QtGui.QImage(w, h, QtGui.QImage.Format_ARGB32_Premultiplied)
        image.fill(QtGui.QColor(t.viewport))
        painter = QtGui.QPainter(image)
        painter.setRenderHint(QtGui.QPainter.Antialiasing)
        self._draw_model(painter, t, w, h, joint, direction, i / self.FRAMES)
        painter.end()
        frames[i] = image
        if len(missing) > 1:
            self._drawing = True
            QtCore.QTimer.singleShot(0, self._draw_next_frame)

    def render_all(self):
        """Every frame of the current joint, now (tests, screenshots)."""
        t = theme.current()
        key = (self.joint, self.direction, self.width(), self.height(), t.name)
        frames = self._frames.setdefault(key, [None] * self.FRAMES)
        for i in range(self.FRAMES):
            if frames[i] is None:
                image = QtGui.QImage(self.width(), self.height(), QtGui.QImage.Format_ARGB32_Premultiplied)
                image.fill(QtGui.QColor(t.viewport))
                painter = QtGui.QPainter(image)
                self._draw_model(painter, t, self.width(), self.height(), self.joint, self.direction,
                                 i / self.FRAMES)
                painter.end()
                frames[i] = image

    VIEW_DEG, TILT_DEG = 20.0, 30.0                   # Fotis' RViz view: gripper left, from above; drag to turn

    @classmethod
    def _home_view(cls):
        return cls._side(cls.VIEW_DEG, cls.TILT_DEG)

    @staticmethod
    def _side(view_deg, tilt_deg):
        """Rows: screen-right, screen-up and away from the viewer, in the base frame."""
        view, tilt = math.radians(view_deg), math.radians(tilt_deg)
        cv, sv, ct, st = math.cos(view), math.sin(view), math.cos(tilt), math.sin(tilt)
        return np.array([[cv, -sv, 0.0], [sv * st, cv * st, ct], [sv * ct, cv * ct, -st]])

    def _set_view(self, turn):
        self._turn, self._frames = turn, {}              # another side: the frames are drawn again
        self.update()

    def mousePressEvent(self, event):
        self._drag = event.pos()
        self.setCursor(Qt.ClosedHandCursor)

    def mouseMoveEvent(self, event):
        """Drag: the arm follows the mouse, any way round (what is in front moves with the pointer)."""
        if self._drag is None:
            return
        d = event.pos() - self._drag
        self._drag = event.pos()
        self._turn_by(d)

    def _turn_by(self, d):
        a, b = math.radians(d.x() * 0.6), math.radians(d.y() * 0.6)
        ca, sa, cb, sb = math.cos(a), math.sin(a), math.cos(b), math.sin(b)
        across = np.array([[ca, 0.0, -sa], [0.0, 1.0, 0.0], [sa, 0.0, ca]])
        along = np.array([[1.0, 0.0, 0.0], [0.0, cb, sb], [0.0, -sb, cb]])
        q, r = np.linalg.qr((along @ across @ self._turn).T)          # stays a rotation after many small steps
        self._set_view((q * np.sign(np.diag(r))).T)

    def mouseReleaseEvent(self, event):
        self._drag = None
        self.setCursor(Qt.OpenHandCursor)
        self.update()

    def mouseDoubleClickEvent(self, event):
        """Double click: back to the first view."""
        self._set_view(self._home_view())

    def _view(self, pts):
        """(screen-x, screen-up, distance from the viewer) of points (..., 3) in the base frame."""
        seen = pts @ self._turn.T
        return seen[..., 0], seen[..., 1], seen[..., 2]

    def _draw_model(self, p, t, w, h, joint, direction, phase, model=None):
        model = model or type(self)._model
        angles = self.model_angles(joint, direction, phase)
        if self._fit is None:                            # fit the working pose once: the arm stays still
            rest, _ = model.triangles({n: math.radians(d) for n, d in self.MODEL_REST.items()})
            points = rest.reshape(-1, 3)
            middle = (points.min(axis=0) + points.max(axis=0)) / 2
            # the size is the same from every side: turning must not zoom in and out
            self._fit = middle, 2.0 * np.linalg.norm(points - middle, axis=1).max() * 1.02
        middle, span = self._fit
        cx, cy, _ = self._view(middle)
        scale = min(w, h - 24) / span

        def screen(ax, ay):
            return w / 2 + (ax - cx) * scale, (h + 24) / 2 - (ay - cy) * scale

        gripper = model.moved_by("gripper") if joint == "gripper" else set()
        image = self._gl_image(w, h, joint, phase, angles, model, t)
        if image is not None:
            p.drawImage(0, 0, image)
        else:
            self._draw_triangles(p, t, model, angles, gripper, phase, screen)
        if joint in model.joints and not gripper:
            self._draw_joint_ring(p, t, model, joint, angles, direction, phase, screen)
        elif gripper:
            self._draw_gripper_label(p, t, model, angles, direction, phase, screen)

    def _draw_triangles(self, p, t, model, angles, gripper, phase, screen):
        """Without OpenGL: the simplified meshes, far triangles first."""
        tris, owners = model.triangles(angles)
        sx, sy, dz = self._view(tris)
        px, py = screen(sx, sy)
        # how much light each triangle gets (both sides: the simplified meshes are not always closed)
        n = np.cross(tris[:, 1] - tris[:, 0], tris[:, 2] - tris[:, 0])
        n /= np.linalg.norm(n, axis=1, keepdims=True) + 1e-12
        light = np.array([-0.35, -0.55, 0.75])
        shade = 0.42 + 0.58 * np.abs(n @ (light / np.linalg.norm(light)))
        area = np.abs((px[:, 1] - px[:, 0]) * (py[:, 2] - py[:, 0]) - (px[:, 2] - px[:, 0]) * (py[:, 1] - py[:, 0]))
        order = np.argsort(-dz.mean(axis=1))
        order = order[area[order] > 0.6]               # smaller than a pixel: invisible at this size
        levels = 16
        palette = {}
        p.setPen(Qt.NoPen)
        point = QtCore.QPointF
        # the gripper's moving parts (fingers and their shafts, arm_mesh) are tinted, pulsing with the
        # animation, so that it is clear which part the step is about
        pulse = 0.5 + 0.5 * math.sin(2 * math.pi * phase)
        tint = QtGui.QColor(t.select)
        tint_rgb = (tint.redF(), tint.greenF(), tint.blueF())
        colours = np.concatenate([model.colours[n] for n in model.links])        # in the order of triangles()
        for i in order.tolist():
            colour, tinted = tuple(colours[i]), owners[i] in gripper
            key = (colour, tinted, int(shade[i] * (levels - 1)))
            brush = palette.get(key)
            if brush is None:                           # the colours of Fusion (in its STL), shaded
                r, g, b = (0.10 + 0.90 * c for c in colour)      # black parts stay visible on the dark view
                if tinted:
                    mix = 0.55 + 0.35 * pulse
                    r, g, b = (r * (1 - mix) + tint_rgb[0] * mix, g * (1 - mix) + tint_rgb[1] * mix,
                               b * (1 - mix) + tint_rgb[2] * mix)
                f = key[2] / (levels - 1)
                brush = palette[key] = QtGui.QBrush(QtGui.QColor(int(255 * r * f), int(255 * g * f),
                                                                 int(255 * b * f)))
            p.setBrush(brush)
            xs, ys = px[i], py[i]
            p.drawPolygon(point(xs[0], ys[0]), point(xs[1], ys[1]), point(xs[2], ys[2]))

    def _draw_gripper_label(self, p, t, model, angles, direction, phase, screen):
        """Under the caption, clear of the arm: the way it goes now, opening ◀ ▶ or closing ▶ ◀."""
        poses = model.poses(angles)
        if "gripper_base" not in poses:
            return
        opening = direction > 0 if direction else math.cos(2 * math.pi * phase) >= 0
        p.setPen(QtGui.QColor("#FFFFFF"))
        font = p.font()
        font.setBold(True)
        p.setFont(font)
        p.drawText(QtCore.QPointF(8, 42), "◀ ▶ ανοίγει" if opening else "▶ ◀ κλείνει")

    def _draw_joint_ring(self, p, t, model, joint, angles, direction, phase, screen):
        """The chosen joint: a blue ring around its axis, with an arrow the way it turns now, and its name."""
        found = model.joint_axis(joint, angles)
        if found is None:
            return
        centre, axis = found
        u = np.cross(axis, [0.0, 0.0, 1.0] if abs(axis[2]) < 0.9 else [1.0, 0.0, 0.0])
        u /= np.linalg.norm(u)
        v = np.cross(axis, u)                           # u, v, axis: right-handed, so +θ = + rotation
        theta = np.radians(np.linspace(20, 320, 40))
        ring = centre + self.RING_M * (np.outer(np.cos(theta), u) + np.outer(np.sin(theta), v))
        rx, ry, _ = self._view(ring)
        xs, ys = screen(rx, ry)
        colour = QtGui.QColor(t.select)
        glow = QtGui.QColor(colour)
        glow.setAlpha(70)
        cx, cy = screen(*self._view(centre)[:2])
        p.setPen(Qt.NoPen)
        p.setBrush(glow)
        p.drawEllipse(QtCore.QPointF(cx, cy), 13, 13)
        p.setBrush(colour)
        p.drawEllipse(QtCore.QPointF(cx, cy), 5, 5)
        pen = QtGui.QPen(colour, 3, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
        p.setPen(pen)
        p.setBrush(Qt.NoBrush)
        p.drawPolyline(QtGui.QPolygonF([QtCore.QPointF(a, b) for a, b in zip(xs, ys)]))
        moving = direction or (1 if math.cos(2 * math.pi * phase) >= 0 else -1)
        tip, before = (-1, -4) if moving > 0 else (0, 3)  # the head at the end it turns toward
        tx, ty = xs[tip], ys[tip]
        dx, dy = tx - xs[before], ty - ys[before]
        length = math.hypot(dx, dy) or 1.0
        dx, dy = dx / length, dy / length
        for side in (1, -1):
            p.drawLine(QtCore.QPointF(tx, ty), QtCore.QPointF(tx - 9 * dx + side * 6 * dy, ty - 9 * dy - side * 6 * dx))
        p.setPen(QtGui.QColor("#FFFFFF"))
        font = p.font()
        font.setBold(True)
        p.setFont(font)
        label = display_name(joint)
        width = p.fontMetrics().horizontalAdvance(label)
        lx = cx + 16 if cx + 16 + width < p.device().width() - 6 else cx - 16 - width   # inside the frame
        p.drawText(QtCore.QPointF(lx, cy - 12), label)

    # ---------------------------------------------------------------- drawing
    def paintEvent(self, _event):
        t = theme.current()
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.Antialiasing)
        w, h = self.width(), self.height()
        p.fillRect(self.rect(), QtGui.QColor(t.viewport))
        if type(self)._model:                           # the real arm
            self._paint_model(p, t, w, h)
            p.setPen(QtGui.QColor(t.muted))
            p.drawText(QtCore.QRectF(8, 6, w - 16, 20), Qt.AlignLeft,
                       "θετική φορά ▶" if self.direction > 0 else "αρνητική φορά ◀" if self.direction < 0
                       else "η κίνηση της άρθρωσης")
            p.end()
            return
        grid = QtGui.QPen(QtGui.QColor(t.raised), 1)
        p.setPen(grid)
        for i in range(-3, 4):                                    # the floor, a little grid
            p.drawLine(self.project((i * 0.15, -0.45, 0), w, h), self.project((i * 0.15, 0.45, 0), w, h))
            p.drawLine(self.project((-0.45, i * 0.15, 0), w, h), self.project((0.45, i * 0.15, 0), w, h))

        a = self.angles()
        pts = [self.project(q, w, h) for q in self.points(a)]
        hl = QtGui.QColor(t.select)
        body, ghost = QtGui.QColor("#C3CCD7"), QtGui.QColor(t.muted)

        # the rest pose, faint, so the motion shows against it
        if self.joint and self.joint != "gripper":
            rest = [self.project(q, w, h) for q in self.points(self.REST)]
            p.setPen(QtGui.QPen(ghost, 2, Qt.DashLine))
            for i in range(1, len(rest) - 1):
                p.drawLine(rest[i], rest[i + 1])

        p.setPen(Qt.NoPen)
        p.setBrush(QtGui.QColor("#4A5563"))
        p.drawEllipse(pts[0], 26, 9)                               # base plate
        widths = (16, 12, 10, 7, 5)
        for i, width in enumerate(widths):
            if i == 4:
                break
            p.setPen(QtGui.QPen(body, width, Qt.SolidLine, Qt.RoundCap))
            p.drawLine(pts[i], pts[i + 1])
        self._gripper(p, pts[4], pts[5], a["gripper"], body)

        joint_at = {"joint_1": pts[0], "joint_2": pts[1], "joint_3": pts[2], "joint_5": pts[3],
                    "joint_4": (pts[2] + pts[3]) / 2, "joint_6": (pts[3] + pts[4]) / 2, "gripper": pts[5]}
        for name, at in joint_at.items():
            on = name == self.joint
            p.setPen(QtGui.QPen(hl if on else QtGui.QColor(t.viewport), 3 if on else 2))
            p.setBrush(QtGui.QColor(t.viewport) if name not in ("joint_4", "joint_6") else Qt.NoBrush)
            if name in ("joint_4", "joint_6"):                     # roll: a ring around the link, a mark turning
                if on:
                    p.drawEllipse(at, 9, 13)
                    turn = math.radians(a[name] * 3)
                    p.setBrush(hl)
                    p.drawEllipse(QtCore.QPointF(at.x() + 9 * math.sin(turn), at.y() - 13 * math.cos(turn)), 3, 3)
                continue
            if name == "joint_1":
                if on:
                    p.setBrush(Qt.NoBrush)
                    p.drawEllipse(at, 34, 12)
                continue
            r = 9 if on else 6
            p.drawEllipse(at, r, r)
        if self.joint in joint_at:
            self._direction_arrow(p, joint_at[self.joint], hl)
        p.setPen(QtGui.QColor(t.muted))
        p.drawText(QtCore.QRectF(8, 6, w - 16, 20), Qt.AlignLeft,
                   "θετική φορά ▶" if self.direction > 0 else "αρνητική φορά ◀" if self.direction < 0
                   else "η κίνηση της άρθρωσης")
        p.end()

    def _gripper(self, p, base, tip, opening, colour):
        d = tip - base
        length = math.hypot(d.x(), d.y()) or 1.0
        nx, ny = -d.y() / length, d.x() / length
        spread = 4 + 7 * opening
        p.setPen(QtGui.QPen(colour if self.joint != "gripper" else QtGui.QColor(theme.current().select), 3,
                            Qt.SolidLine, Qt.RoundCap))
        for s in (1, -1):
            p.drawLine(base, tip + QtCore.QPointF(nx * spread * s, ny * spread * s))

    def _direction_arrow(self, p, at, colour):
        """A curved arrow beside the joint: which way it is turning now."""
        moving = self.direction or (1 if math.cos(2 * math.pi * self.phase) >= 0 else -1)
        rect = QtCore.QRectF(at.x() - 22, at.y() - 22, 44, 44)
        p.setPen(QtGui.QPen(colour, 2.5, Qt.SolidLine, Qt.RoundCap))
        p.setBrush(Qt.NoBrush)
        start, span = 30 * 16, (120 if moving > 0 else -120) * 16
        p.drawArc(rect, start, span)
        end = math.radians((start + span) / 16)
        tip = QtCore.QPointF(at.x() + 22 * math.cos(end), at.y() - 22 * math.sin(end))
        back = end - math.copysign(0.45, moving)
        for spread in (-0.35, 0.35):
            q = QtCore.QPointF(at.x() + 15 * math.cos(back + spread), at.y() - 15 * math.sin(back + spread))
            p.drawLine(tip, q)


class DeadbandChart(QtWidgets.QWidget):
    """One bar per pulse of the sweep: how far the encoder moved. The dashed line is the 0.5° that
    counts as «moved»; the dotted one the neutral pulse in the file."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumHeight(170)
        self.samples, self.neutral = [], 1600

    def show_samples(self, samples, neutral):
        self.samples, self.neutral = list(samples), neutral or 1600
        self.update()

    def paintEvent(self, _event):
        t = theme.current()
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.Antialiasing)
        w, h = self.width(), self.height()
        left, right, top, bottom = 40, 40, 10, 26
        span = 420                                  # µs each side of the neutral pulse
        lo, hi = self.neutral - span, self.neutral + span
        top_deg = max([MOVE_LIMIT_DEG * 1.6] + [s["moved_deg"] for s in self.samples])

        def x(us):
            return left + (us - lo) / (hi - lo) * (w - left - right)

        def y(deg):
            return h - bottom - min(deg, top_deg) / top_deg * (h - top - bottom)

        muted = QtGui.QColor(t.muted)
        p.setPen(QtGui.QPen(QtGui.QColor(t.border), 1))
        p.drawLine(QtCore.QPointF(left, h - bottom), QtCore.QPointF(w - right, h - bottom))
        p.setPen(QtGui.QPen(muted, 1, Qt.DotLine))
        p.drawLine(QtCore.QPointF(x(self.neutral), top), QtCore.QPointF(x(self.neutral), h - bottom))
        p.setPen(QtGui.QPen(QtGui.QColor(t.warn), 1.5, Qt.DashLine))
        p.drawLine(QtCore.QPointF(left, y(MOVE_LIMIT_DEG)), QtCore.QPointF(w - right, y(MOVE_LIMIT_DEG)))
        p.setPen(QtGui.QColor(t.warn))
        p.drawText(QtCore.QPointF(w - right + 4, y(MOVE_LIMIT_DEG) + 4), f"{MOVE_LIMIT_DEG:g}°")

        bar = max(3.0, (w - left - right) / (2 * span / 10) * 0.7)
        p.setPen(Qt.NoPen)
        for s in self.samples:
            colour = QtGui.QColor(t.ok if s["moved_deg"] >= MOVE_LIMIT_DEG else t.select)
            p.setBrush(colour)
            top_y = y(s["moved_deg"])
            p.drawRoundedRect(QtCore.QRectF(x(s["pulse_us"]) - bar / 2, top_y - 2, bar,
                                            max(2.0, h - bottom - top_y + 2)), 2, 2)
        p.setPen(muted)
        for us in (lo, self.neutral - span // 2, self.neutral, self.neutral + span // 2, hi):
            label = f"{us} µs" if us == self.neutral else str(us)
            metrics = p.fontMetrics()
            p.drawText(QtCore.QPointF(x(us) - metrics.horizontalAdvance(label) / 2, h - 6), label)
        if not self.samples:
            p.drawText(QtCore.QRectF(0, 0, w, h - bottom), Qt.AlignCenter,
                       "Πάτα «Ξεκίνα τη μέτρηση»: κάθε βήμα του παλμού εμφανίζεται εδώ.")
        p.end()
