"""Map of the ROS 2 nodes (a cleaner rqt_graph): one box per program, one arrow per topic between two of
them, the computer and the Pi in their own areas.

Known nodes have a place of their own (the flow of a motion goes left to right: Arm Studio → MoveIt →
ros2_control → Pi); any other node goes in a row underneath. MoveIt's helper nodes and the
command-line tools are left out, and so are the topics every node has (/rosout, /parameter_events).
`build_map` has no Qt (unit-tested); NodeMapView draws what it returns.
"""

from dataclasses import dataclass, field

from .. import theme
from ..qt import QtCore, QtGui, QtWidgets, Qt, Signal

BOX_W, BOX_H = 240, 76
PI_X = 1300                      # the Pi area starts here
OTHER_Y, OTHER_STEP = 600, 280   # unknown nodes: a row underneath
HIDDEN_NODE_PARTS = ("/moveit_", "_private_", "transform_listener_impl", "/_ros2cli", "/launch_ros",
                     "/rqt", "/ros2cli", "/topic_based_ros2_control")
HIDDEN_TOPICS = {"/rosout", "/parameter_events", "/robot_description", "/tf_static"}
PARALLEL_GAP = 9                 # two arrows between the same boxes, one each way: drawn side by side
ACTION_PART = "/_action/"

KNOWN = {  # full name: (x, y, what it does)
    "/arm_gui": (40, 200, "Arm Studio: κουμπιά και ενδείξεις"),
    "/move_group": (360, 200, "MoveIt: από σημείο σε τροχιά"),
    "/arm_controller": (700, 90, "εκτελεί την τροχιά"),
    "/controller_manager": (700, 200, "ros2_control, 100 φορές/s"),
    "/joint_state_broadcaster": (700, 310, "δημοσιεύει τις γωνίες"),
    "/arm_system": (1000, 90, "το plugin υλικού"),
    "/robot_state_publisher": (1000, 310, "γωνίες και μοντέλο σε θέσεις"),
    "/rviz2": (1000, 430, "εικόνα 3D"),
    "/rviz": (1000, 430, "εικόνα 3D"),
    "/arm_calibration": (40, 430, "κρατά το arm.yaml"),
    "/arm_logbook": (360, 430, "ημερολόγιο σε SQLite"),
    "/arm_pi_driver": (PI_X, 200, "encoders, PID, servo"),
}
PI_NODES = {"/arm_pi_driver"}


@dataclass
class Box:
    name: str
    x: float
    y: float
    note: str = ""
    on_pi: bool = False

    @property
    def center(self):
        return self.x + BOX_W / 2, self.y + BOX_H / 2


@dataclass
class Edge:
    src: str
    dst: str
    labels: list = field(default_factory=list)
    action: bool = False


def visible(node: str) -> bool:
    return not any(part in node for part in HIDDEN_NODE_PARTS)


def build_map(nodes, node_info) -> tuple[list, list]:
    """nodes: full names; node_info(name) -> {"Δημοσιεύει": [(topic, types)], "Συνδρομές": [...]}.
    Returns (boxes, edges). An action shows as one arrow from the client to the server."""
    shown = sorted(n for n in nodes if visible(n))
    boxes, other = {}, 0
    for name in shown:
        if name in KNOWN and not any(b.x == KNOWN[name][0] and b.y == KNOWN[name][1] for b in boxes.values()):
            x, y, note = KNOWN[name]
        else:
            x, y, note = 40 + OTHER_STEP * other, OTHER_Y, ""
            other += 1
        boxes[name] = Box(name, x, y, note, name in PI_NODES)

    publishers, subscribers = {}, {}
    for name in shown:
        info = node_info(name) or {}
        for topic, _types in info.get("Δημοσιεύει", []):
            publishers.setdefault(topic, set()).add(name)
        for topic, _types in info.get("Συνδρομές", []):
            subscribers.setdefault(topic, set()).add(name)

    edges = {}
    for topic, pubs in publishers.items():
        if topic in HIDDEN_TOPICS:
            continue
        action = ACTION_PART in topic
        label = topic.split(ACTION_PART)[0].rsplit("/", 1)[-1] + " (action)" if action else topic
        for pub in pubs:
            for sub in subscribers.get(topic, ()):
                if pub == sub:
                    continue
                src, dst = (sub, pub) if action else (pub, sub)    # action: client → server
                edge = edges.setdefault((src, dst, action), Edge(src, dst, action=action))
                if label not in edge.labels:
                    edge.labels.append(label)
    for edge in edges.values():
        edge.labels.sort()
    return list(boxes.values()), list(edges.values())


def _border_point(box: Box, toward):
    """Where the line from the box's centre toward `toward` leaves the box."""
    cx, cy = box.center
    dx, dy = toward[0] - cx, toward[1] - cy
    if dx == 0 and dy == 0:
        return cx, cy
    sx = (BOX_W / 2) / abs(dx) if dx else float("inf")
    sy = (BOX_H / 2) / abs(dy) if dy else float("inf")
    s = min(sx, sy)
    return cx + dx * s, cy + dy * s


class NodeMapView(QtWidgets.QGraphicsView):
    refresh_requested = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setScene(QtWidgets.QGraphicsScene(self))
        self.setRenderHints(QtGui.QPainter.Antialiasing | QtGui.QPainter.TextAntialiasing)
        self.setDragMode(QtWidgets.QGraphicsView.ScrollHandDrag)
        self.setMinimumHeight(420)
        self.boxes, self.edges = [], []
        self._signature = None

    def show_map(self, boxes, edges):
        signature = (tuple((b.name, b.x, b.y) for b in boxes),
                     tuple((e.src, e.dst, tuple(e.labels)) for e in edges))
        if signature == self._signature:
            return
        self._signature = signature
        self.boxes, self.edges = boxes, edges
        self._draw()

    def _draw(self):
        t = theme.current()
        scene = self.scene()
        scene.clear()
        scene.setBackgroundBrush(QtGui.QColor(t.viewport))
        if not self.boxes:
            text = scene.addText("Κανένα node ακόμα: ξεκίνα το σύστημα (πάνω δεξιά «Εκκίνηση»).")
            text.setDefaultTextColor(QtGui.QColor(t.muted))
            return
        bottom = max(b.y for b in self.boxes) + BOX_H + 40
        right = max([b.x for b in self.boxes if not b.on_pi] + [0]) + BOX_W + 30
        self._area(10, 40, right - 10, bottom - 40, "Υπολογιστής", t.surface, t.muted)
        if any(b.on_pi for b in self.boxes):
            self._area(PI_X - 30, 40, BOX_W + 60, bottom - 40, "Raspberry Pi", t.ok_bg, t.ok)

        by_name = {b.name: b for b in self.boxes}
        pairs = {(e.src, e.dst) for e in self.edges}
        labelled = set()   # the same topic into the same node from several: its name once
        for edge in self.edges:
            both_ways = (edge.dst, edge.src) in pairs
            key = (edge.dst, tuple(edge.labels))
            self._arrow(by_name[edge.src], by_name[edge.dst], edge, t, PARALLEL_GAP if both_ways else 0,
                        key not in labelled)
            labelled.add(key)
        for box in self.boxes:
            self._box(box, t)
        scene.setSceneRect(scene.itemsBoundingRect().adjusted(-20, -20, 20, 20))
        self.fitInView(scene.sceneRect(), Qt.KeepAspectRatio)

    def _area(self, x, y, w, h, title, fill, colour):
        rect = self.scene().addPath(_rounded(x, y, w, h, 18), QtGui.QPen(Qt.NoPen), QtGui.QBrush(QtGui.QColor(fill)))
        rect.setZValue(-2)
        label = self.scene().addText(title, _font(11, True))
        label.setDefaultTextColor(QtGui.QColor(colour))
        label.setPos(x + 12, y + 6)

    def _box(self, box: Box, t):
        fill = t.accent if box.name == "/arm_gui" else t.raised
        pen = QtGui.QPen(QtGui.QColor(t.select if box.on_pi else t.raised), 2)
        item = self.scene().addPath(_rounded(box.x, box.y, BOX_W, BOX_H, 14), pen, QtGui.QBrush(QtGui.QColor(fill)))
        item.setToolTip(box.name)
        item.setZValue(3)
        name = self.scene().addText(box.name.lstrip("/"), _font(11, True))
        name.setDefaultTextColor(QtGui.QColor("#FFFFFF" if box.name == "/arm_gui" else t.fg))
        name.setPos(box.x + 12, box.y + 10)
        name.setZValue(4)
        if box.note:
            note = self.scene().addText(box.note, _font(9))
            note.setDefaultTextColor(QtGui.QColor("#DCE3FF" if box.name == "/arm_gui" else t.muted))
            note.setPos(box.x + 12, box.y + 38)
            note.setZValue(4)

    def _arrow(self, a: Box, b: Box, edge: Edge, t, gap=0, with_label=True):
        start = _border_point(a, b.center)
        end = _border_point(b, a.center)
        colour = QtGui.QColor(t.select if (a.on_pi or b.on_pi) else t.muted)
        pen = QtGui.QPen(colour, 2)
        if edge.action:
            pen.setStyle(Qt.DashLine)
        line = QtCore.QLineF(QtCore.QPointF(*start), QtCore.QPointF(*end))
        if gap:   # shift to the right of its direction: the arrow back runs on the other side
            normal = line.normalVector().unitVector()
            shift = QtCore.QPointF(normal.dx() * gap, normal.dy() * gap)
            line.translate(-shift)
        self.scene().addLine(line, pen).setZValue(-1)
        head = QtGui.QPolygonF()
        angle = line.angle()
        tip = line.p2()
        for delta in (150, -150):
            back = QtCore.QLineF.fromPolar(12, angle + delta)
            head.append(tip + back.p2())
        head.insert(1, tip)
        self.scene().addPolygon(head, QtGui.QPen(colour, 1), QtGui.QBrush(colour)).setZValue(-1)
        if not with_label:
            return
        text = QtWidgets.QGraphicsSimpleTextItem("\n".join(edge.labels))
        text.setFont(_font(9))
        text.setBrush(colour)
        rect = text.boundingRect()
        # on the line, a little toward the arrow's head (the one back has its label toward its own head)
        at = line.pointAt(0.6 if gap else 0.5)
        x, y = at.x() - rect.width() / 2, at.y() - rect.height() / 2
        if gap:
            normal = line.normalVector().unitVector()
            x -= normal.dx() * (rect.height() / 2 + 6)
            y -= normal.dy() * (rect.height() / 2 + 6)
        back = self.scene().addPath(_rounded(x - 6, y - 2, rect.width() + 12, rect.height() + 4, 6),
                                    QtGui.QPen(Qt.NoPen), QtGui.QBrush(QtGui.QColor(t.viewport)))
        back.setZValue(1)
        text.setPos(x, y)
        text.setZValue(2)
        self.scene().addItem(text)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self.scene().items():
            self.fitInView(self.scene().sceneRect(), Qt.KeepAspectRatio)


def _rounded(x, y, w, h, r) -> QtGui.QPainterPath:
    path = QtGui.QPainterPath()
    path.addRoundedRect(QtCore.QRectF(x, y, w, h), r, r)
    return path


def _font(points, bold=False) -> QtGui.QFont:
    font = QtWidgets.QApplication.font()
    font.setPointSizeF(points)
    font.setBold(bold)
    return font
