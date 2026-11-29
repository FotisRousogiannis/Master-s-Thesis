"""Calibration panel (ADR-0023): the one arm file in three pages, and the wizard on top of them.

    Servo        servos:         channel, neutral, deadband, description   + where it is used
    Αισθητήρες   encoders, force_sensors: where each is                    + live reading / status
    Αρθρώσεις    joints:         enabled, servos with sign, encoder, zero, direction, limits, deadband
                                                                           + live position / status
    Οδηγός       one joint at a time (list on the left), six steps: encoder → servo channel and sign →
                 deadband of each servo [10] (live graph) → deadband of the joint [9] → zero → limits.
                 The joint moves while ◀ / ▶ is held; the procedures run on the Pi; each step ends in
                 «Κράτα τις τιμές» (all values together to /arm_calibration, then to arm.yaml).

Values come from /arm_calibration (flat parameters of arm.yaml); «Εφαρμογή» sends the edited ones
all at once, and the node validates the whole file. «Αποθήκευση» is the Parameters panel's.
"""

import json
import time
from pathlib import Path

from arm_calibration import arm_config

from .. import theme
from ..calibration import Bench, nest
from ..qt import QtCore, QtWidgets, Signal
from .calibration_widgets import ArmPreview, DeadbandChart, JogBox, JointRow, display_name

CALIBRATION_NODE = "/arm_calibration"
KEEPALIVE_MS = 2000      # the Pi leaves identification mode after 5 s without a request
DRIVE_MS = 100           # an arrow held: a drive request this often (the Pi stops 0.3 s after the last)
RELOAD_AFTER_S = 6.0     # no values yet while /arm_calibration runs: ask again (a reply can be lost)
NONE = "—"


def _text(value) -> str:
    if value is None:
        return NONE
    if isinstance(value, bool):
        return "ναι" if value else "όχι"
    if isinstance(value, float):
        return f"{value:g}"
    return str(value)


def parse(text: str, like):
    """Cell text -> value of the same type as `like` (the value in the file); ValueError if impossible."""
    text = text.strip()
    if text in ("", NONE):
        raise ValueError("κενό")
    if isinstance(like, bool):
        if text.lower() in ("ναι", "true", "1", "yes"):
            return True
        if text.lower() in ("όχι", "οχι", "false", "0", "no"):
            return False
        raise ValueError(f"«{text}»: ναι ή όχι")
    if isinstance(like, int):
        return int(text)
    if isinstance(like, float):
        return float(text)
    if like is None:                                   # a null of the file: a number if it looks like one
        try:
            return int(text)
        except ValueError:
            return text
    return text


def signs_text(servos: dict) -> str:
    return "  ".join(f"{name}:{sign:+d}" for name, sign in servos.items())


class _Table(QtWidgets.QTableWidget):
    """Rows of one section of the file; editable cells know their parameter (name, element of a pair)."""

    def __init__(self, headers):
        super().__init__(0, len(headers))
        self.setHorizontalHeaderLabels(headers)
        self.horizontalHeader().setSectionResizeMode(QtWidgets.QHeaderView.ResizeToContents)
        self.horizontalHeader().setStretchLastSection(True)
        self.verticalHeader().setVisible(False)
        self.cells = {}                    # (row, col) -> (parameter, index or None, value in the file)
        self.live = {}                     # (row key, live column name) -> item

    def set_rows(self, rows):
        """rows: [(key, [cell])], cell = ('edit', parameter, index, value) | ('show', text)."""
        self.blockSignals(True)
        self.setRowCount(len(rows))
        self.cells, self.live = {}, {}
        for r, (key, cells) in enumerate(rows):
            for c, cell in enumerate(cells):
                if cell[0] == "edit":
                    _, name, index, value = cell
                    item = QtWidgets.QTableWidgetItem(_text(value))
                    self.cells[(r, c)] = (name, index, value)
                else:
                    item = QtWidgets.QTableWidgetItem(cell[1])
                    item.setFlags(item.flags() & ~QtCore.Qt.ItemIsEditable)
                    if cell[0] == "live":
                        self.live[(key, cell[2])] = item
                self.setItem(r, c, item)
        self.blockSignals(False)

    def set_live(self, key, column, text):
        item = self.live.get((key, column))
        if item is not None and item.text() != text:
            item.setText(text)

    def edits(self, values: dict, errors: list) -> None:
        """Cells that differ from the file -> {parameter: value}; pairs are sent whole."""
        for (r, c), (name, index, value) in self.cells.items():
            text = self.item(r, c).text()
            if text == _text(value):
                continue
            try:
                if index is None:
                    values[name] = parse(text, value)
                else:
                    pair = list(values.get(name, self._pair(r, name)))
                    pair[index] = parse(text, value)
                    values[name] = pair
            except ValueError as exc:
                errors.append(f"{name}: {exc}")

    def _pair(self, row, name):
        pair = [None, None]
        for (r, c), (n, index, value) in self.cells.items():
            if r == row and n == name:
                pair[index] = value
        return pair


class CalibrationPanel(QtWidgets.QWidget):
    load_requested = Signal(str)                  # node
    apply_requested = Signal(str, object)         # node, {parameter: value}: all at once
    identify_requested = Signal(object)           # request to the Pi (dict)
    service_requested = Signal(str)               # Trigger service (save the file)
    restart_driver_requested = Signal()           # after a channel changed: the Pi reads arm.yaml again

    def __init__(self, parent=None, confirm=None, clock=time.monotonic, progress_file=None):
        super().__init__(parent)
        self.data = None
        self.pi_seen = False                       # /arm_pi_driver is among the nodes
        self._clock = clock
        self._asked = None                         # when values were last requested
        self.bench = Bench()
        self._groups, self._saving = [], False
        self._saving_step = None                   # (joint, step) whose values are being saved
        self.joint_rows = {}
        # which steps are done, per joint: kept on disk (the calibration of the arm takes days)
        self._progress_file = Path(progress_file) if progress_file else None
        self.progress = self._load_progress()
        self._confirm = confirm or self._ask
        layout = QtWidgets.QVBoxLayout(self)
        self.tabs = QtWidgets.QTabWidget()
        layout.addWidget(self.tabs, 1)

        self.servos = _Table(["Servo", "Κανάλι PCA", "Νεκρό σημείο [µs]", "Ζώνη κάτω [µs]", "Ζώνη πάνω [µs]",
                              "Περιγραφή", "Αρθρώσεις"])
        self.encoders = _Table(["Encoder", "Κανάλι TCA", "Άρθρωση", "Ένδειξη [°]", "Μαγνήτης"])
        self.forces = _Table(["Αισθητήρας", "Κανάλι ADS1115", "Είσοδος", "Μέγ. πίεση [V]", "Τάση [V]",
                              "Κατάσταση"])
        self.joints = _Table(["Άρθρωση", "Ενεργή", "Περιγραφή", "Servo (πρόσημο)", "Encoder", "Μηδέν [°]",
                              "Αντίθετη φορά", "Όριο κάτω [°]", "Όριο πάνω [°]", "Ζώνη +", "Ζώνη −",
                              "Θέση [°]", "Κατάσταση", "Κίνηση"])
        sensors = QtWidgets.QWidget()
        sl = QtWidgets.QVBoxLayout(sensors)
        sl.addWidget(QtWidgets.QLabel("Encoders (AS5600)"))
        sl.addWidget(self.encoders)
        sl.addWidget(QtWidgets.QLabel("Αισθητήρες πίεσης (ZD10 μέσω ADS1115)"))
        sl.addWidget(self.forces)
        joints = QtWidgets.QWidget()
        jl = QtWidgets.QVBoxLayout(joints)
        jl.setContentsMargins(0, 0, 0, 0)
        self.details = QtWidgets.QCheckBox("Λεπτομέρειες (μηδέν, φορά, όρια, νεκρή ζώνη)")
        self.details.toggled.connect(self._show_details)
        jl.addWidget(self.details)
        jl.addWidget(self.joints)
        self.tabs.addTab(self._build_wizard(), "Οδηγός")
        self.tabs.addTab(self.servos, "Servo")
        self.tabs.addTab(sensors, "Αισθητήρες")
        self.tabs.addTab(joints, "Αρθρώσεις")
        self._show_details(False)

        self.page_buttons = QtWidgets.QWidget()          # for the three pages, not the wizard
        buttons = QtWidgets.QHBoxLayout(self.page_buttons)
        buttons.setContentsMargins(0, 0, 0, 0)
        self.apply_button = QtWidgets.QPushButton("Εφαρμογή αλλαγών")
        self.apply_button.setToolTip("Στέλνει όσα κελιά άλλαξες στο /arm_calibration (όλα μαζί)· "
                                     "«Αποθήκευση στο αρχείο» από το πάνελ «Παράμετροι»")
        self.apply_button.clicked.connect(self.apply_edits)
        reload_button = QtWidgets.QPushButton("Ανανέωση")
        reload_button.clicked.connect(lambda: self.load_requested.emit(CALIBRATION_NODE))
        save_button = QtWidgets.QPushButton("Αποθήκευση στο αρχείο")
        save_button.setToolTip("Γράφει τις τιμές που ισχύουν στο arm.yaml")
        save_button.clicked.connect(self.save_file)
        buttons.addWidget(self.apply_button)
        buttons.addWidget(save_button)
        buttons.addWidget(reload_button)
        buttons.addStretch(1)
        layout.addWidget(self.page_buttons)
        self.tabs.currentChanged.connect(lambda i: self.page_buttons.setVisible(i in (1, 2, 3)))
        self.page_buttons.setVisible(False)
        self.status = QtWidgets.QLabel("Περιμένω το /arm_calibration…")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)

        self._keepalive = QtCore.QTimer(self)
        self._keepalive.timeout.connect(self._send_keepalive)
        self._keepalive.start(KEEPALIVE_MS)

    # ---------------------------------------------------------------- wizard (redesign 2026-11)
    # One joint at a time, chosen on the left; six steps for it (the order Fotis works on the bench):
    # (short name, title, what to do, servo power on)
    STEPS = (
        ("Encoder", "Ποιος encoder είναι της άρθρωσης",
         "«Αναζήτηση encoders» βρίσκει όσους απαντούν στο mux και δείχνει ποιοι είναι διαθέσιμοι και ποιοι "
         "ανήκουν ήδη σε άλλη άρθρωση. Διάλεξε έναν διαθέσιμο για αυτή την άρθρωση.", False),
        ("Servo: κανάλι και φορά", "Σε ποιο κανάλι είναι κάθε servo, και προς τα πού γυρίζει",
         "Οι τιμές του arm.yaml είναι ήδη συμπληρωμένες. Στα διαφορικά και στα κατοπτρικά το πρόσημο κάθε "
         "servo κρίνει την κίνηση: «Έλεγχος με κίνηση» δείχνει αν η άρθρωση πήγε προς τα θετικά. "
         "Αλλαγή καναλιού ισχύει μετά από επανεκκίνηση του driver.", True),
        ("Νεκρή ζώνη ανά servo", "Νεκρή ζώνη κάθε servo (teleop [10])",
         "Κάθε servo παίρνει παλμούς ανά 10 µs, πρώτα πάνω και μετά κάτω από το νεκρό του σημείο, μέχρι ο "
         "encoder να κινηθεί πάνω από 0.5°. Τα άλλα servo φρενάρουν. Κράτα το E-stop κοντά σου.", True),
        ("Νεκρή ζώνη άρθρωσης", "Η μικρότερη εντολή που κινεί την άρθρωση (teleop [9])",
         "Η εντολή μεγαλώνει ανά 0.02 μέχρι η άρθρωση να κινηθεί 0.5°, προς τα + και προς τα −. "
         "Ο PID τη χρησιμοποιεί ως ελάχιστη εντολή. Κάνε πρώτα τη νεκρή ζώνη ανά servo.", True),
        ("Μηδέν", "Το μηδέν της άρθρωσης",
         "Φέρε την άρθρωση σε θέση που ξέρεις τη γωνία της (π.χ. κάθετα με αλφάδι), γράψε τη γωνία και "
         "πάτα «Μηδέν εδώ». Στην αρπάγη: κλείσ' την τελείως, «Κλειστή εδώ», μετά άνοιξέ την, «Ανοιχτή εδώ».",
         True),
        ("Όρια", "Πόσο μπορεί να κινηθεί",
         "Φέρε την άρθρωση ως εκεί που επιτρέπεται να φτάνει προς κάθε μεριά και πάτα «Κάτω όριο εδώ» / "
         "«Πάνω όριο εδώ», ή γράψε τις γωνίες. Στην αρπάγη: «Πίεση» για τη μέγιστη πίεση.", True),
    )
    STEP_ENCODER, STEP_SERVOS, STEP_SERVO_BAND, STEP_JOINT_BAND, STEP_ZERO, STEP_LIMITS = range(6)
    JOG_KEYS = {QtCore.Qt.Key_Right: 1, QtCore.Qt.Key_D: 1, QtCore.Qt.Key_Left: -1, QtCore.Qt.Key_A: -1}

    def _button(self, text, slot, primary=False):
        button = QtWidgets.QPushButton(text)
        button.clicked.connect(slot)
        if primary:
            button.setProperty("primary", True)
        return button

    def _jog(self, text=None):
        box = JogBox(text) if text else JogBox()
        box.held.connect(self.hold_joint)
        box.released.connect(self.release)
        box.hovered.connect(lambda d: self.arm_preview.show_direction(d if not self._held else self._held[1]))
        box.held.connect(self.arm_preview.show_direction)
        box.released.connect(lambda: self.arm_preview.show_direction(0))
        self._jogs.append(box)
        return box

    def _card(self, layout_cls=QtWidgets.QVBoxLayout, margins=(20, 18, 20, 18)):
        frame = QtWidgets.QFrame()
        frame.setProperty("card", True)
        layout = layout_cls(frame)
        layout.setContentsMargins(*margins)
        layout.setSpacing(12)
        return frame, layout

    def _build_wizard(self):
        self._jogs = []
        self._held = None
        self.arm_preview = ArmPreview()                 # right: the motion of the chosen joint, animated
        page = QtWidgets.QWidget()
        page.setFocusPolicy(QtCore.Qt.StrongFocus)
        row = QtWidgets.QHBoxLayout(page)
        row.setContentsMargins(0, 8, 0, 0)
        row.setSpacing(16)

        # left: the joints
        left, ll = self._card(margins=(12, 16, 12, 12))
        title = QtWidgets.QLabel("Αρθρώσεις")
        title.setProperty("heading", "2")
        ll.addWidget(title)
        self.joint_list = QtWidgets.QListWidget()
        self.joint_list.setSpacing(2)
        self.joint_list.currentRowChanged.connect(lambda _r: self._joint_changed())
        ll.addWidget(self.joint_list, 1)
        left.setFixedWidth(250)
        row.addWidget(left)

        # centre: the steps of the chosen joint
        centre, cl = self._card(margins=(24, 20, 24, 18))
        head = QtWidgets.QHBoxLayout()
        words = QtWidgets.QVBoxLayout()
        self.joint_title = QtWidgets.QLabel("Διάλεξε άρθρωση")
        self.joint_title.setProperty("heading", "1")
        self.joint_sub = QtWidgets.QLabel("")
        self.joint_sub.setProperty("muted", True)
        words.addWidget(self.joint_title)
        words.addWidget(self.joint_sub)
        head.addLayout(words, 1)
        self.mode = QtWidgets.QLabel("Pi: δεν είναι συνδεδεμένο")
        self.mode.setProperty("pill", True)
        self.power = QtWidgets.QLabel()
        self.power.setProperty("pill", True)
        head.addWidget(self.power, 0, QtCore.Qt.AlignTop)
        head.addWidget(self.mode, 0, QtCore.Qt.AlignTop)
        cl.addLayout(head)

        steps = QtWidgets.QHBoxLayout()
        steps.setSpacing(6)
        self.step_buttons = []
        for i, step in enumerate(self.STEPS):
            button = self._button(f"{i + 1}  {step[0]}", lambda _=False, n=i: self.go_step(n))
            self.step_buttons.append(button)
            steps.addWidget(button)
        cl.addLayout(steps)
        self.step_title = QtWidgets.QLabel()
        self.step_title.setObjectName("step_title")
        self.step_hint = QtWidgets.QLabel()
        self.step_hint.setWordWrap(True)
        self.step_hint.setProperty("muted", True)
        cl.addWidget(self.step_title)
        cl.addWidget(self.step_hint)

        self.step_pages = QtWidgets.QStackedWidget()
        for build in (self._page_encoder, self._page_servos, self._page_servo_band, self._page_joint_band,
                      self._page_zero, self._page_limits):
            self.step_pages.addWidget(build())
        scroll = QtWidgets.QScrollArea()                 # a small screen scrolls, nothing is squeezed
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QtWidgets.QFrame.NoFrame)
        scroll.setWidget(self.step_pages)
        scroll.viewport().setAutoFillBackground(False)
        self.step_pages.setAutoFillBackground(False)
        cl.addWidget(scroll, 1)

        self.findings = QtWidgets.QListWidget()
        self.findings.setMaximumHeight(84)
        cl.addWidget(self.findings)
        foot = QtWidgets.QHBoxLayout()
        foot.addWidget(self._button("◀  Προηγούμενο", lambda: self.go_step(self.step - 1)))
        stop = self._button("■  Διακοπή", self.do_stop)
        stop.setObjectName("stop_button")
        foot.addWidget(stop)
        foot.addWidget(self._button("Έξοδος από βαθμονόμηση", self.do_exit))
        foot.addStretch(1)
        self.save_button = self._button("Κράτα τις τιμές", self.save_changes, primary=True)
        self.save_button.setEnabled(False)
        foot.addWidget(self.save_button)
        foot.addWidget(self._button("Επόμενο  ▶", self.next_step))
        cl.addLayout(foot)
        row.addWidget(centre, 1)

        # right: what the file says about the joint now
        right, rl = self._card(margins=(18, 16, 18, 16))
        rl.addWidget(self.arm_preview)
        title = QtWidgets.QLabel("Στο arm.yaml τώρα")
        title.setProperty("heading", "3")
        rl.addWidget(title)
        self.file_view = QtWidgets.QLabel("—")
        self.file_view.setWordWrap(True)
        self.file_view.setTextFormat(QtCore.Qt.RichText)
        self.file_view.setAlignment(QtCore.Qt.AlignTop)
        rl.addWidget(self.file_view, 1)
        right.setFixedWidth(260)
        row.addWidget(right)

        self._held = None                               # (joint, +1 / −1) while a button is held
        self._drive_timer = QtCore.QTimer(self)
        self._drive_timer.timeout.connect(self._send_drive)
        self._gripper_raw = {}
        self.step = 0
        self.go_step(0)
        return page

    # ---------------------------------------------------------------- the six pages
    def _page_encoder(self):
        w = QtWidgets.QWidget()
        v = QtWidgets.QVBoxLayout(w)
        v.setContentsMargins(0, 0, 0, 0)
        top = QtWidgets.QHBoxLayout()
        top.addWidget(self._button("Αναζήτηση encoders", self.do_scan, primary=True))
        self.found_note = QtWidgets.QLabel("Ψάχνει σε κάθε κανάλι του mux ποιοι encoders απαντούν, και δείχνει "
                                           "ποιοι είναι ελεύθεροι και ποιοι ανήκουν ήδη σε άρθρωση.")
        self.found_note.setProperty("muted", True)
        self.found_note.setWordWrap(True)
        top.addWidget(self.found_note, 1)
        v.addLayout(top)
        self.live_table = QtWidgets.QTableWidget(0, 4)
        self.live_table.setHorizontalHeaderLabels(["Κανάλι mux", "Ένδειξη [°]", "Μαγνήτης", "Ανήκει σε"])
        self.live_table.horizontalHeader().setSectionResizeMode(QtWidgets.QHeaderView.Stretch)
        self.live_table.verticalHeader().setVisible(False)
        self.live_table.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
        self.live_table.setMaximumHeight(140)            # room for the gripper's pressure sensors below
        v.addWidget(self.live_table, 1)
        row = QtWidgets.QHBoxLayout()
        row.addWidget(QtWidgets.QLabel("Encoder της άρθρωσης:"))
        self.encoder_choice = QtWidgets.QComboBox()
        self.encoder_choice.setMinimumWidth(280)
        self.encoder_choice.activated.connect(lambda _i: self._encoder_chosen())
        row.addWidget(self.encoder_choice)
        row.addStretch(1)
        v.addLayout(row)
        v.addWidget(self._force_box())
        v.addStretch(1)
        return w

    def _force_box(self):
        """Gripper only: the ZD10 of the fingers through the ADS1115: which mux channel, which input A0–A3."""
        box = QtWidgets.QFrame()
        box.setProperty("inset", True)
        v = QtWidgets.QVBoxLayout(box)
        v.setContentsMargins(16, 12, 16, 12)
        title = QtWidgets.QLabel("Αισθητήρες πίεσης (ZD10 μέσω ADS1115)")
        title.setProperty("heading", "3")
        hint = QtWidgets.QLabel("Η «Αναζήτηση encoders» βρίσκει και τον ADS1115. «Διάβασε τάσεις» δείχνει τις 4 "
                                "εισόδους: πίεσε ένα δάχτυλο και δες ποια ανεβαίνει.")
        hint.setProperty("muted", True)
        hint.setWordWrap(True)
        v.addWidget(title)
        v.addWidget(hint)
        row = QtWidgets.QHBoxLayout()
        row.addWidget(QtWidgets.QLabel("ADS1115 στο κανάλι:"))
        self.adc_choice = QtWidgets.QComboBox()
        self.adc_choice.activated.connect(lambda _i: self._force_edited())
        row.addWidget(self.adc_choice)
        row.addWidget(self._button("Διάβασε τάσεις", self.do_read_adc))
        self.adc_values = {}
        for i in range(4):
            label = QtWidgets.QLabel(f"A{i}: —")
            label.setMinimumWidth(90)
            row.addWidget(label)
            self.adc_values[i] = label
        row.addStretch(1)
        v.addLayout(row)
        fingers = QtWidgets.QHBoxLayout()
        self.finger_inputs = {}
        for name in ("finger_1", "finger_2"):
            fingers.addWidget(QtWidgets.QLabel(f"{'Δάχτυλο 1' if name.endswith('1') else 'Δάχτυλο 2'}:"))
            combo = QtWidgets.QComboBox()
            for i in range(4):
                combo.addItem(f"A{i}", i)
            combo.activated.connect(lambda _i: self._force_edited())
            fingers.addWidget(combo)
            fingers.addSpacing(18)
            self.finger_inputs[name] = combo
        fingers.addStretch(1)
        v.addLayout(fingers)
        self.force_box = box
        return box

    def _fill_force_box(self):
        if self.data is None:
            return
        sensors = self.data.get("force_sensors", {})
        channels = sorted(set(self.bench.ads_found) | {s.get("adc_channel") for s in sensors.values()
                                                         if s.get("adc_channel") is not None})
        self.adc_choice.blockSignals(True)
        self.adc_choice.clear()
        for ch in channels:
            self.adc_choice.addItem(f"κανάλι {ch}", ch)
        current = next((s.get("adc_channel") for s in sensors.values() if s.get("adc_channel") is not None), None)
        self.adc_choice.setCurrentIndex(max(self.adc_choice.findData(current), 0) if channels else -1)
        self.adc_choice.blockSignals(False)
        for name, combo in self.finger_inputs.items():
            combo.setCurrentIndex(max(combo.findData(sensors.get(name, {}).get("input")), 0))

    def _force_edited(self):
        """ADS1115 channel and input of each finger: waiting for «Κράτα τις τιμές», like everything else."""
        channel = self.adc_choice.currentData()
        if channel is None:
            return
        for name, combo in self.finger_inputs.items():
            if name in self.data.get("force_sensors", {}):
                self.bench.changes[f"force_sensors.{name}.adc_channel"] = channel
                self.bench.changes[f"force_sensors.{name}.input"] = combo.currentData()
        self.bench.changes = {k: v for k, v in self.bench.changes.items() if self._differs(k, v)}
        self._refresh()

    def do_read_adc(self):
        channel = self.adc_choice.currentData()
        if channel is None:
            self.note("error", "Κανένας ADS1115 ακόμα: πάτα «Αναζήτηση encoders».")
            return
        if self._ready():
            self._send(self.bench.read_adc(channel))

    def _show_adc(self):
        values = self.bench.adc.get(self.adc_choice.currentData(), {})
        for i, label in self.adc_values.items():
            v = values.get(i, {})
            label.setText(f"A{i}: {v['volts']:.2f} V" if v.get("volts") is not None else f"A{i}: —")

    def _owner_text(self, owner) -> str:
        if owner is None:
            return "διαθέσιμος"
        return "αυτή η άρθρωση" if owner == self.joint else f"κατειλημμένος: {display_name(owner)}"

    def _fill_encoder_choice(self):
        """After «Αναζήτηση encoders»: the channels found (free ones can be chosen, taken ones show by whom);
        before it: the encoders of the file."""
        joint = self.joint
        if joint is None or self.data is None:
            return
        combo = self.encoder_choice
        combo.blockSignals(True)
        combo.clear()
        found = self.bench.encoders_found()
        if found is None:
            for name, e in self.data["encoders"].items():
                channel = e.get("channel")
                combo.addItem(f"{name} (κανάλι {'—' if channel is None else channel})", f"encoder:{name}")
            index = combo.findData(f"encoder:{self.data['joints'][joint].get('encoder')}")
        else:
            for channel, reading, owner in found:
                combo.addItem(f"κανάλι {channel}: {self._owner_text(owner)} ({reading.get('status', NONE)})",
                              f"channel:{channel}")
                if owner not in (None, joint):
                    combo.model().item(combo.count() - 1).setEnabled(False)
            index = combo.findData(f"channel:{self.bench.channel_of(joint)}")
        combo.setCurrentIndex(max(index, 0) if combo.count() else -1)
        combo.blockSignals(False)

    def _page_servos(self):
        w = QtWidgets.QWidget()
        v = QtWidgets.QVBoxLayout(w)
        v.setContentsMargins(0, 0, 0, 0)
        self.servo_grid = QtWidgets.QGridLayout()
        self.servo_grid.setHorizontalSpacing(14)
        v.addLayout(self.servo_grid)
        self._servo_edits = {}
        row = QtWidgets.QHBoxLayout()
        self.check_button = self._button("Έλεγχος με κίνηση", self.do_identify, primary=True)
        self.check_button.setToolTip("Κινεί λίγο κάθε άρθρωση της ομάδας με «θετική» εντολή και δείχνει ποιος "
                                     "encoder κινήθηκε και προς τα πού (teleop [6])")
        row.addWidget(self.check_button)
        row.addWidget(self._button("Ανάποδα ονόματα (διαφορικό)", lambda: self._act(self.bench.swap_names)))
        row.addWidget(self._button("Αντίθετη φορά", lambda: self._act(lambda: self.bench.flip(self.joint))))
        row.addStretch(1)
        restart = self._button("Επανεκκίνηση driver", self.restart_driver_requested.emit)
        restart.setToolTip("Μετά από αλλαγή καναλιού: ο driver του Pi διαβάζει ξανά το arm.yaml")
        row.addWidget(restart)
        v.addLayout(row)
        v.addWidget(self._jog("Δες την κίνηση με τα κουμπιά"))
        v.addStretch(1)
        return w

    def _page_servo_band(self):
        w = QtWidgets.QWidget()
        v = QtWidgets.QVBoxLayout(w)
        v.setContentsMargins(0, 0, 0, 0)
        v.addWidget(self._jog())
        numbers = QtWidgets.QHBoxLayout()
        self.band_now = {}
        for key, label in (("servo", "Servo"), ("pulse", "Παλμός τώρα"), ("moved", "Ο encoder κινήθηκε"),
                           ("phase", "Φάση")):
            box = QtWidgets.QFrame()
            box.setProperty("inset", True)
            bl = QtWidgets.QHBoxLayout(box)
            bl.setContentsMargins(14, 8, 14, 8)
            caption = QtWidgets.QLabel(label)
            caption.setProperty("muted", True)
            value = QtWidgets.QLabel("—")
            value.setProperty("heading", "2")
            bl.addWidget(caption)
            bl.addStretch(1)
            bl.addWidget(value)
            numbers.addWidget(box)
            self.band_now[key] = value
        v.addLayout(numbers)
        graph = QtWidgets.QHBoxLayout()
        self.band_chart = DeadbandChart()
        graph.addWidget(self.band_chart, 3)
        self.band_table = QtWidgets.QTableWidget(0, 5)
        self.band_table.setHorizontalHeaderLabels(["Servo", "Κάτω από", "Πάνω από", "Νεκρό", "arm.yaml"])
        self.band_table.horizontalHeader().setSectionResizeMode(QtWidgets.QHeaderView.Stretch)
        self.band_table.verticalHeader().setVisible(False)
        self.band_table.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
        right = QtWidgets.QVBoxLayout()
        start = self._button("Ξεκίνα τη μέτρηση", lambda: self._routine(self.bench.servo_deadbands), primary=True)
        right.addWidget(start)
        self.band_note = QtWidgets.QLabel("")
        self.band_note.setProperty("muted", True)
        self.band_note.setWordWrap(True)
        right.addWidget(self.band_note)
        right.addWidget(self.band_table)
        right.addStretch(1)
        graph.addLayout(right, 2)
        v.addLayout(graph, 1)
        return w

    def _page_joint_band(self):
        w = QtWidgets.QWidget()
        v = QtWidgets.QVBoxLayout(w)
        v.setContentsMargins(0, 0, 0, 0)
        self.joint_band_table = QtWidgets.QTableWidget(0, 4)
        self.joint_band_table.setHorizontalHeaderLabels(["Άρθρωση", "Προς τα +", "Προς τα −", "Τώρα στο arm.yaml"])
        self.joint_band_table.horizontalHeader().setSectionResizeMode(QtWidgets.QHeaderView.Stretch)
        self.joint_band_table.verticalHeader().setVisible(False)
        self.joint_band_table.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
        v.addWidget(self.joint_band_table)
        row = QtWidgets.QHBoxLayout()
        row.addWidget(self._button("Ξεκίνα τη μέτρηση",
                                   lambda: self._routine(self.bench.joint_deadbands), primary=True))
        row.addStretch(1)
        v.addLayout(row)
        v.addWidget(self._jog())
        v.addStretch(1)
        return w

    def _page_zero(self):
        w = QtWidgets.QWidget()
        v = QtWidgets.QVBoxLayout(w)
        v.setContentsMargins(0, 0, 0, 0)
        v.addWidget(self._jog("Φέρε την άρθρωση στη θέση αναφοράς"))
        self.zero_row = QtWidgets.QWidget()
        row = QtWidgets.QHBoxLayout(self.zero_row)
        row.setContentsMargins(0, 0, 0, 0)
        row.addWidget(QtWidgets.QLabel("Η γωνία αυτής της θέσης:"))
        self.zero_angle = QtWidgets.QDoubleSpinBox()
        self.zero_angle.setRange(-360.0, 360.0)
        self.zero_angle.setSuffix("°")
        row.addWidget(self.zero_angle)
        row.addWidget(self._button("Μηδέν εδώ", self.do_zero, primary=True))
        row.addStretch(1)
        v.addWidget(self.zero_row)
        self.gripper_row = QtWidgets.QWidget()
        row = QtWidgets.QHBoxLayout(self.gripper_row)
        row.setContentsMargins(0, 0, 0, 0)
        row.addWidget(self._button("Κλειστή εδώ", lambda: self._gripper(True)))
        row.addWidget(self._button("Ανοιχτή εδώ", lambda: self._gripper(False)))
        row.addStretch(1)
        v.addWidget(self.gripper_row)
        v.addStretch(1)
        return w

    def _page_limits(self):
        w = QtWidgets.QWidget()
        v = QtWidgets.QVBoxLayout(w)
        v.setContentsMargins(0, 0, 0, 0)
        v.addWidget(self._jog("Φέρε την άρθρωση ως το όριο της"))
        self.limits_row = QtWidgets.QWidget()
        row = QtWidgets.QHBoxLayout(self.limits_row)
        row.setContentsMargins(0, 0, 0, 0)
        self.lower, self.upper = QtWidgets.QDoubleSpinBox(), QtWidgets.QDoubleSpinBox()
        for box in (self.lower, self.upper):
            box.setRange(-360.0, 360.0)
            box.setSuffix("°")
        row.addWidget(QtWidgets.QLabel("Κάτω:"))
        row.addWidget(self.lower)
        row.addWidget(self._button("Κάτω όριο εδώ", lambda: self._limit_here(self.lower)))
        row.addSpacing(18)
        row.addWidget(QtWidgets.QLabel("Πάνω:"))
        row.addWidget(self.upper)
        row.addWidget(self._button("Πάνω όριο εδώ", lambda: self._limit_here(self.upper)))
        row.addStretch(1)
        row.addWidget(self._button("Κράτα τα όρια", self.do_limits, primary=True))
        v.addWidget(self.limits_row)
        self.pressure_row = QtWidgets.QWidget()
        row = QtWidgets.QHBoxLayout(self.pressure_row)
        row.setContentsMargins(0, 0, 0, 0)
        row.addWidget(self._button("Πίεση (βάλε αντικείμενο στην αρπάγη)", self.do_pressure, primary=True))
        self.pressure_now = {}
        for key, label in (("position", "Άνοιγμα"), ("finger_1", "Δάχτυλο 1"), ("finger_2", "Δάχτυλο 2")):
            box = QtWidgets.QFrame()
            box.setProperty("inset", True)
            bl = QtWidgets.QVBoxLayout(box)
            bl.setContentsMargins(14, 8, 14, 8)
            caption = QtWidgets.QLabel(label)
            caption.setProperty("muted", True)
            value = QtWidgets.QLabel("—")
            value.setProperty("big", True)
            bl.addWidget(caption)
            bl.addWidget(value)
            row.addWidget(box)
            self.pressure_now[key] = value
        row.addStretch(1)
        v.addWidget(self.pressure_row)
        v.addStretch(1)
        return w

    # ---------------------------------------------------------------- steps and joints
    # the gripper is a joint, but its last two steps are those of ADR-0023 8α / 8β
    GRIPPER_STEPS = {
        0: ("Encoder", "Ο encoder και οι αισθητήρες πίεσης της αρπάγης",
            "«Αναζήτηση encoders» βρίσκει τους encoders και τον ADS1115. Διάλεξε τον encoder της αρπάγης, και "
            "από κάτω σε ποια είσοδο (A0–A3) είναι κάθε δάχτυλο: πίεσε ένα και δες ποια τάση ανεβαίνει.", False),
        4: ("Άνοιγμα", "Κλειστή και ανοιχτή: πόσο ανοίγει η αρπάγη (8α)",
            "Κλείσε την αρπάγη τελείως με ◀ και πάτα «Κλειστή εδώ». Άνοιξέ την με ▶ ως 70° (όχι τέρμα) και πάτα «Ανοιχτή "
            "εδώ». Κλειστή = 0°· ο driver δεν την κινεί ποτέ έξω από αυτά. Κάθε πάτημα κινεί ως 90°: αν "
            "σταματήσει πριν το τέλος, άφησε το κουμπί και ξαναπάτα.", True),
        5: ("Πίεση", "Μέγιστη πίεση: πόσο σφίγγει η αρπάγη (8β)",
            "Βάλε ένα αντικείμενο ανάμεσα στα δάχτυλα και πάτα «Πίεση»: κλείνει αργά και δείχνει την τάση κάθε "
            "δαχτύλου. «Διακοπή» (ή Space) μόλις σφίξει αρκετά: εκείνη η πίεση γίνεται η μέγιστη. Σταματά και "
            "μόνη της στο όριο ασφαλείας του αισθητήρα (2.4 V).", True),
    }

    def step_info(self, n: int):
        return self.GRIPPER_STEPS.get(n, self.STEPS[n]) if self.joint == "gripper" else self.STEPS[n]

    def go_step(self, n: int):
        self.step = max(0, min(len(self.STEPS) - 1, n))
        short, title, hint, power = self.step_info(self.step)
        for i, button in enumerate(self.step_buttons):
            button.setText(f"{i + 1}  {self.step_info(i)[0]}")
        self.step_pages.setCurrentIndex(self.step)
        self.step_title.setText(f"Βήμα {self.step + 1} από {len(self.STEPS)}: {title}")
        self.step_hint.setText(hint)
        # what the step needs: whether the servos really have power, nothing measures
        self.power.setText("Το βήμα θέλει ρεύμα servo ΑΝΑΜΜΕΝΟ, διακόπτης στο χέρι" if power
                           else "Το βήμα θέλει ρεύμα servo σβηστό")
        theme.set_state(self.power, "on" if power else "off")
        for i, button in enumerate(self.step_buttons):
            button.setProperty("step", "current" if i == self.step else ("done" if i < self.step else ""))
            theme.repolish(button)
        self._refresh()

    def next_step(self):
        """«Επόμενο»: with nothing waiting to be kept, the values of the file are accepted: the step is done."""
        if self.joint and not self.bench.changes and not self.bench.running:
            self.mark_done(self.joint, self.step)
        self.go_step(self.step + 1)

    def mark_done(self, joint: str, step: int):
        done = set(self.progress.get(joint, ())) | {step}
        self.progress[joint] = sorted(done)
        if joint in self.joint_rows:
            self.joint_rows[joint].set_done(done)
        self._save_progress()

    def _load_progress(self) -> dict:
        try:
            data = json.loads(self._progress_file.read_text()) if self._progress_file else {}
            return {j: [int(s) for s in steps] for j, steps in data.items()}
        except (OSError, ValueError, AttributeError, TypeError):
            return {}

    def _save_progress(self):
        if self._progress_file is None:
            return
        try:
            self._progress_file.parent.mkdir(parents=True, exist_ok=True)
            self._progress_file.write_text(json.dumps(self.progress, indent=1))
        except OSError as exc:
            self.bench.log.append(("warning", f"Η πρόοδος δεν αποθηκεύτηκε: {exc}"))

    @property
    def joint(self):
        item = self.joint_list.currentItem()
        return item.data(QtCore.Qt.UserRole) if item else None

    @property
    def group(self):
        """The group of the chosen joint (a differential's two joints share their servos)."""
        return next((g for g in self._groups if self.joint in g.joints), None)

    def select_joint(self, joint: str):
        for i in range(self.joint_list.count()):
            if self.joint_list.item(i).data(QtCore.Qt.UserRole) == joint:
                self.joint_list.setCurrentRow(i)
                return

    def _fill_joint_list(self):
        current = self.joint
        self._groups = self.bench.groups()
        self.joint_list.blockSignals(True)
        self.joint_list.clear()
        self.joint_rows = {}
        for name in self.data["joints"]:
            item = QtWidgets.QListWidgetItem()
            item.setData(QtCore.Qt.UserRole, name)
            item.setSizeHint(QtCore.QSize(200, 58))
            self.joint_list.addItem(item)
            row = JointRow(name, len(self.STEPS))
            row.set_done(self.progress.get(name, ()))
            self.joint_list.setItemWidget(item, row)
            self.joint_rows[name] = row
        self.joint_list.blockSignals(False)
        if current:
            self.select_joint(current)
        if self.joint_list.currentRow() < 0 and self.joint_list.count():
            self.joint_list.setCurrentRow(0)
        self._joint_changed()

    def _joint_changed(self):
        joint = self.joint
        if self.data is None or joint is None:
            return
        j = self.data["joints"][joint]
        self.joint_title.setText(display_name(joint))
        self.arm_preview.show_joint(joint)
        servos = ", ".join(j.get("servos", {})) or "χωρίς servo"
        self.joint_sub.setText(f"{j.get('description', '')}. Servo: {servos}. Encoder: {j.get('encoder') or '—'}.")
        gripper = joint == "gripper"
        self.zero_row.setVisible(not gripper)
        self.gripper_row.setVisible(gripper)
        self.limits_row.setVisible(not gripper)
        self.pressure_row.setVisible(gripper)
        self.force_box.setVisible(gripper)
        self._fill_force_box()
        limits = j.get("limits_deg") or [0.0, 0.0]
        self.lower.setValue(limits[0])
        self.upper.setValue(limits[1])
        self._fill_encoder_choice()
        self._build_servo_rows(joint)
        self._show_file(joint)
        self._show_live()
        self.go_step(self.step)                          # the gripper names steps 1, 5, 6 its own way

    def _build_servo_rows(self, joint):
        grid = self.servo_grid
        while grid.count():
            item = grid.takeAt(0)
            if item.widget():
                item.widget().hide()                 # gone now, not at the next event loop
                item.widget().deleteLater()
        self._servo_edits = {}
        for c, text in enumerate(("Servo", "Κανάλι PCA9685", "Πρόσημο", "Περιγραφή")):
            label = QtWidgets.QLabel(text)
            label.setProperty("muted", True)
            grid.addWidget(label, 0, c)
        for r, (servo, sign) in enumerate(self.data["joints"][joint].get("servos", {}).items(), start=1):
            s = self.data["servos"].get(servo, {})
            channel = QtWidgets.QSpinBox()
            channel.setRange(-1, 15)
            channel.setSpecialValueText("—")
            channel.setValue(-1 if s.get("channel") is None else s["channel"])
            direction = QtWidgets.QComboBox()
            direction.addItem("+1 (ίδια φορά)", 1)
            direction.addItem("−1 (αντίθετη)", -1)
            direction.setCurrentIndex(0 if sign > 0 else 1)
            name = QtWidgets.QLabel(servo)
            name.setProperty("heading", "3")
            grid.addWidget(name, r, 0)
            grid.addWidget(channel, r, 1)
            grid.addWidget(direction, r, 2)
            grid.addWidget(QtWidgets.QLabel(s.get("description", "")), r, 3)
            channel.valueChanged.connect(lambda _v, sv=servo: self._servo_edited(sv))
            direction.currentIndexChanged.connect(lambda _i, sv=servo: self._servo_edited(sv))
            self._servo_edits[servo] = (channel, direction)
        grid.setColumnStretch(3, 1)

    def _servo_edited(self, servo):
        """Channel and sign of a servo: waiting for «Κράτα τις τιμές», like the results of a procedure."""
        channel, direction = self._servo_edits[servo]
        value = channel.value()
        self.bench.changes[f"servos.{servo}.channel"] = -1 if value < 0 else value
        self.bench.changes[f"joints.{self.joint}.servos.{servo}"] = direction.currentData()
        self.bench.changes = {k: v for k, v in self.bench.changes.items() if self._differs(k, v)}
        self._refresh()

    def _encoder_chosen(self):
        """An encoder of the file, or a channel the search found: the joint's encoder becomes that one."""
        data, joint = self.encoder_choice.currentData(), self.joint
        if not data or not joint:
            return
        kind, _, value = data.partition(":")
        value = int(value) if kind == "channel" else value
        changes = {}
        if kind == "encoder":
            changes[f"joints.{joint}.encoder"] = value
        else:
            named = next((n for n, e in self.data["encoders"].items() if e.get("channel") == value), None)
            if named is not None:                       # the file already names an encoder on this channel
                changes[f"joints.{joint}.encoder"] = named
            else:                                       # the joint's encoder (or a free one) moves to it
                own = self.data["joints"][joint].get("encoder")
                taken = {j.get("encoder") for n, j in self.data["joints"].items() if n != joint}
                name = own or next((n for n in self.data["encoders"] if n not in taken), None)
                if name is None:
                    self.note("error", "Κανένας ελεύθερος encoder στο arm.yaml για αυτό το κανάλι.")
                    return
                changes[f"encoders.{name}.channel"] = value
                changes[f"joints.{joint}.encoder"] = name
        self.bench.changes.update(changes)
        self.bench.changes = {k: v for k, v in self.bench.changes.items() if self._differs(k, v)}
        self._refresh()

    def _differs(self, name, value):
        try:
            current = arm_config.get_value(self.data, name)
        except KeyError:
            return True
        return (-1 if current is None else current) != value if name.endswith(".channel") else current != value

    def _show_file(self, joint):
        j = self.data["joints"][joint]
        servos = "<br>".join(f"{s}: κανάλι {_text(self.data['servos'].get(s, {}).get('channel'))}, πρόσημο {sign:+d}"
                             for s, sign in j.get("servos", {}).items()) or "—"
        limits = j.get("limits_deg") or [None, None]
        band = j.get("deadband") or [None, None]
        self.file_view.setText(
            f"<b>Encoder</b><br>{j.get('encoder') or '—'} (κανάλι {_text(self.bench.channel_of(joint)) if j.get('encoder') else '—'})"
            f"<br><br><b>Servo</b><br>{servos}"
            f"<br><br><b>Μηδέν</b><br>{_text(j.get('zero_deg'))}°, αντίθετη φορά: {_text(j.get('invert'))}"
            f"<br><br><b>Όρια</b><br>{_text(limits[0])}° ως {_text(limits[1])}°"
            f"<br><br><b>Νεκρή ζώνη</b><br>+{_text(band[0])} / −{_text(band[1])}")

    # ---------------------------------------------------------------- moving the joint
    def _ask(self, text) -> bool:
        answer = QtWidgets.QMessageBox.question(self, "Κίνηση", text)
        return answer == QtWidgets.QMessageBox.Yes

    def keyPressEvent(self, event):
        direction = self.JOG_KEYS.get(event.key())
        if direction and self.tabs.currentIndex() == 0 and not event.isAutoRepeat():
            self.hold_joint(direction)
            return
        if event.key() == QtCore.Qt.Key_Space:
            self.do_stop()
            return
        super().keyPressEvent(event)

    def keyReleaseEvent(self, event):
        if self.JOG_KEYS.get(event.key()) and not event.isAutoRepeat():
            self.release()
            return
        super().keyReleaseEvent(event)

    def hold_joint(self, direction: int):
        """The chosen joint moves (+1 / −1) while held (servos and signs of the file)."""
        joint = self.joint
        if self.data is None or joint is None or self.bench.running or self.group is None:
            return
        self._held = (joint, direction)
        self._send_drive()
        self._drive_timer.start(DRIVE_MS)

    def release(self):
        self._held = None
        self._drive_timer.stop()              # the Pi stops by itself 0.3 s after the last drive

    def _send_drive(self):
        if self._held:
            joint, direction = self._held
            speed = self._jogs[0].speed.currentData() if self._jogs else 0.3
            page_jog = next((j for j in self._jogs if j.isVisible()), None)
            if page_jog is not None:
                speed = page_jog.speed.currentData()
            self.identify_requested.emit(self.bench.drive({joint: direction * speed}))

    # ---------------------------------------------------------------- actions
    def _ready(self) -> bool:
        if self.data is None:
            self.status.setText("Δεν έχουν φορτωθεί τιμές από το /arm_calibration.")
        elif self.bench.running:
            self.status.setText("Τρέχει διαδικασία· περίμενε ή «Διακοπή».")
        else:
            return True
        return False

    def _send(self, request) -> None:
        if request is not None:
            self.identify_requested.emit(request)
        self._refresh()

    def do_scan(self):
        if self._ready():
            self._send(self.bench.scan())

    def do_exit(self):
        self.release()
        self._send(self.bench.exit())

    def do_stop(self):
        self.release()
        self._send(self.bench.stop())

    def do_identify(self):
        self._routine(self.bench.identify)

    def _routine(self, start):
        if not self._ready():
            return
        if self.group is None:
            self.note("error", f"{self.joint}: κάθε servo της θέλει κανάλι (βήμα 2, «Κράτα τις τιμές», "
                               "επανεκκίνηση driver).")
            return
        if not self._confirm(f"Θα κινηθεί η ομάδα {' + '.join(self.group.joints)}. Διακόπτης ρεύματος των servo "
                             "στο χέρι, ελεύθερη διαδρομή;"):
            return
        self._send(start(self.group))

    def do_pressure(self):
        if not self._ready():
            return
        if not self._confirm("Η αρπάγη θα κλείνει αργά πάνω στο αντικείμενο μέχρι «Διακοπή». Διακόπτης "
                             "ρεύματος των servo στο χέρι;"):
            return
        self._send(self.bench.gripper_pressure())

    def _act(self, action):
        action()
        self._refresh()

    def do_zero(self):
        joint = self.joint
        if joint and self.data is not None:
            limits = self.data["joints"][joint].get("limits_deg") or [self.lower.value(), self.upper.value()]
            self.bench.zero(joint, self.zero_angle.value(), limits[0], limits[1])
            self._refresh()

    def _limit_here(self, box):
        position = self.bench.position(self.joint) if self.joint else None
        if position is None:
            self.note("error", "Ο encoder δεν μετρά τώρα: η θέση δεν είναι γνωστή.")
            return
        box.setValue(position)

    def do_limits(self):
        joint = self.joint
        if not joint:
            return
        lower, upper = sorted((self.lower.value(), self.upper.value()))
        self.bench.changes = {f"joints.{joint}.limits_deg": [float(lower), float(upper)]}
        self.bench.changes = {k: v for k, v in self.bench.changes.items() if self._differs(k, v)}
        self.bench.log.append(("info", f"{joint}: όρια {lower:g}° ως {upper:g}°"))
        self._refresh()

    def _gripper(self, closed: bool):
        reading = self.bench.live.get(self.bench.channel_of("gripper")) if self.data else None
        if not reading or reading.get("raw_deg") is None:
            self.bench.log.append(("error", "αρπάγη: ο encoder δεν μετρά τώρα"))
        else:
            self._gripper_raw[closed] = reading["raw_deg"]
            self.bench.log.append(("info", f"αρπάγη {'κλειστή' if closed else 'ανοιχτή'}: {reading['raw_deg']}°"))
            if len(self._gripper_raw) == 2:
                self.bench.gripper(self._gripper_raw[True], self._gripper_raw[False])
                self._gripper_raw = {}
        self._refresh()

    def save_changes(self):
        """«Κράτα τις τιμές»: the values go to /arm_calibration together, then to arm.yaml."""
        if self.bench.changes:
            self._saving = True
            self._saving_step = (self.joint, self.step) if self.joint else None
            self.apply_requested.emit(CALIBRATION_NODE, dict(self.bench.changes))
            self.note("info", f"Στάλθηκαν {len(self.bench.changes)} τιμές…")

    def save_file(self):
        self.service_requested.emit(f"{CALIBRATION_NODE}/save")

    def show_service_result(self, service, ok, message):
        if service.startswith(CALIBRATION_NODE):
            self.note("info" if ok else "error", ("✓ " if ok else "") + message)

    def note(self, level: str, text: str):
        self.bench.log.append((level, text))
        self.status.setText(text)
        self._refresh()

    def _send_keepalive(self):
        request = self.bench.ping()
        if request is not None:
            self.identify_requested.emit(request)
        if self.bench.waiting_since is not None:
            self._refresh()                              # shows «δεν απαντά» if it stays silent

    def on_identify_reply(self, reply: dict):
        for request in self.bench.handle(reply):
            self.identify_requested.emit(request)
        if reply.get("op") == "live":
            self._show_live()
            return
        if reply.get("op") == "sample":
            self._show_band()
            return
        if reply.get("op") == "scan" and reply.get("ok"):
            found = self.bench.encoders_found() or []
            free = sum(1 for _c, _r, owner in found if owner is None)
            taken = sum(1 for _c, _r, owner in found if owner not in (None, self.joint))
            self.found_note.setText(f"Βρέθηκαν {len(found)} encoders: {free} διαθέσιμοι, {taken} κατειλημμένοι "
                                    "από άλλες αρθρώσεις. Διάλεξε από κάτω.")
            self._fill_encoder_choice()
            self._fill_force_box()
            self._show_live()
        if reply.get("op") == "adc" and reply.get("ok"):
            self._show_adc()
        self._refresh()

    # ---------------------------------------------------------------- live values
    def _show_live(self):
        if self.data is None:
            return
        found = self.bench.encoders_found()             # after «Αναζήτηση encoders»: those, free ones first
        channels = ([ch for ch, _r, _o in found] if found is not None else
                    [ch for ch, r in sorted(self.bench.live.items()) if r and r.get("status") != "NO_RESPONSE"])
        rows = []
        for channel in channels:
            reading = self.bench.live.get(channel) or (self.bench.found or {}).get(channel) or {}
            raw = reading.get("raw_deg") if reading.get("status") != "NO_MAGNET" else None   # χωρίς μαγνήτη: θόρυβος
            rows.append((f"κανάλι {channel}", NONE if raw is None else f"{raw:.1f}",
                         reading.get("status", NONE), self._owner_text(self.bench.owner_of(channel))))
        self.live_table.setRowCount(len(rows))
        for r, row in enumerate(rows):
            for c, text in enumerate(row):
                item = self.live_table.item(r, c)
                if item is None:
                    self.live_table.setItem(r, c, QtWidgets.QTableWidgetItem(text))
                elif item.text() != text:
                    item.setText(text)
        position = self.bench.position(self.joint) if self.joint else None
        for jog in self._jogs:
            jog.set_angle(position)
        for name, e in self.data["encoders"].items():
            reading = self.bench.live.get(e.get("channel"))
            if reading:
                raw = reading.get("raw_deg") if reading.get("status") != "NO_MAGNET" else None
                self.encoders.set_live(name, "raw", NONE if raw is None else f"{raw:.2f}")
                self.encoders.set_live(name, "status", reading.get("status", NONE))

    def _show_pressure(self):
        """8β: the gripper's opening and the voltage of each finger, as the Pi sends them while closing."""
        last = (self.bench.samples.get("gripper") or [None])[-1]
        if not last or "volts" not in last:
            return
        self.pressure_now["position"].setText(f"{last['position_deg']:+.1f}°")
        for name in ("finger_1", "finger_2"):
            volts = last["volts"].get(name)
            self.pressure_now[name].setText("—" if volts is None else f"{volts:.2f} V")

    def _show_band(self):
        """The servo being measured: the last step, the graph so far, and the results."""
        self._show_pressure()
        servo = self.bench._current if self.bench.running == "Νεκρή ζώνη servo" else None
        shown = servo or next((k for k in self.bench.samples if k != "gripper"), None)
        samples = self.bench.samples.get(shown, []) if shown else []
        neutral = self.data["servos"].get(shown, {}).get("neutral_us", 1600) if shown and self.data else 1600
        self.band_chart.show_samples(samples, neutral)
        last = samples[-1] if samples else None
        self.band_now["servo"].setText(shown or "—")
        self.band_now["pulse"].setText(f"{last['pulse_us']} µs" if last else "—")
        self.band_now["moved"].setText(f"{last['moved_deg']:+.2f}°" if last else "—")
        self.band_now["phase"].setText(("πάνω" if last["direction"] > 0 else "κάτω") + " από το νεκρό"
                                       if last else "—")

    def _show_results(self):
        group = self.group
        servos = list(group.servos) if group else []
        self.band_table.setRowCount(len(servos))
        for table, rows in ((self.band_table, len(servos)), (self.joint_band_table, len(group.joints) if group else 0)):
            table.setFixedHeight(table.horizontalHeader().sizeHint().height() + 34 * max(rows, 1) + 4)
            table.verticalHeader().setDefaultSectionSize(34)
        for r, servo in enumerate(servos):
            result = self.bench.results.get(servo) if self.bench.results else None
            down = result.get("down_us") if isinstance(result, dict) and "down_us" in result else None
            up = result.get("up_us") if isinstance(result, dict) and "up_us" in result else None
            neutral = round((down + up) / 2) if down and up else None
            cells = (servo, _text(down), _text(up), _text(neutral),
                     _text(self.data["servos"].get(servo, {}).get("neutral_us")))
            for c, text in enumerate(cells):
                self.band_table.setItem(r, c, QtWidgets.QTableWidgetItem(text if text == servo or text == NONE
                                                                        else f"{text} µs"))
        joints = list(group.joints) if group else []
        self.joint_band_table.setRowCount(len(joints))
        for r, joint in enumerate(joints):
            result = self.bench.results.get(joint) if self.bench.results else None
            pos = result.get("pos") if isinstance(result, dict) and "pos" in result else None
            neg = result.get("neg") if isinstance(result, dict) and "neg" in result else None
            band = self.data["joints"][joint].get("deadband") or [None, None]
            for c, text in enumerate((joint, _text(pos), _text(neg), f"{_text(band[0])} / {_text(band[1])}")):
                self.joint_band_table.setItem(r, c, QtWidgets.QTableWidgetItem(text))
        self.band_note.setText(f"Μετράει μαζί όλα τα servo της ομάδας {' + '.join(group.joints)}."
                               if group and len(group.joints) > 1 else "")

    def _refresh(self):
        if not hasattr(self, "save_button"):
            return
        running = self.bench.running
        silent = self.bench.silent
        self.mode.setText("Pi: δεν απαντά" if silent else
                          ("Pi: βαθμονόμηση" + (f", {running}…" if running else "")) if self.bench.active
                          else "Pi: κανονικός έλεγχος" if self.pi_seen else "Pi: δεν είναι συνδεδεμένο")
        theme.set_state(self.mode, "error" if silent else "warn" if self.bench.active or not self.pi_seen else "off")
        self.save_button.setEnabled(bool(self.bench.changes) and not running)
        self.save_button.setText(f"Κράτα τις τιμές ({len(self.bench.changes)})" if self.bench.changes
                                 else "Κράτα τις τιμές")
        can_move = self.group is not None if self.data is not None else False
        for jog in self._jogs:
            jog.set_enabled(can_move and not running, "Κάθε servo της άρθρωσης θέλει κανάλι (βήμα 2)")
        marks = {"info": "•", "warning": "⚠", "error": "✖"}
        if self.findings.count() > len(self.bench.log):
            self.findings.clear()
        for level, text in self.bench.log[self.findings.count():]:
            self.findings.addItem(f"{marks.get(level, '•')} {text}")
        self.findings.scrollToBottom()
        if self.data is not None:
            self._show_results()
            self._show_band()

    def _show_details(self, shown: bool):
        for column in self.DETAIL_COLUMNS:
            self.joints.setColumnHidden(column, not shown)

    DETAIL_COLUMNS = range(5, 11)          # zero, direction, limits, deadband of the joints page

    # ---------------------------------------------------------------- pages
    def set_nodes(self, nodes):
        """While /arm_calibration runs and no values came (e.g. a lost reply), ask again."""
        seen = "/arm_pi_driver" in nodes
        if seen != self.pi_seen:
            self.pi_seen = seen
            self._refresh()
        if CALIBRATION_NODE not in nodes or self.data is not None:
            return
        now = self._clock()
        if self._asked is None:
            self._asked = now          # the Parameters panel asks as soon as the node appears
        elif now - self._asked > RELOAD_AFTER_S:
            self._asked = now
            self.load_requested.emit(CALIBRATION_NODE)

    def show_parameters(self, node, params):
        if node != CALIBRATION_NODE:
            return
        if isinstance(params, str):
            self.status.setText(params)
            return
        values = {p["name"]: p["value"] for p in params if p["name"] != "file"}
        if not any(name.startswith("joints.") for name in values):
            return
        self.data = nest(values)
        self.bench.data = self.data
        self._fill()
        self.status.setText(f"{len(values)} τιμές από το {CALIBRATION_NODE}")

    def _fill(self):
        d = self.data
        users = {}
        for joint, j in d["joints"].items():
            for servo in j.get("servos", {}):
                users.setdefault(servo, []).append(joint)
        rows = []
        for name, s in d["servos"].items():
            band = s.get("deadband_us") or [None, None]
            key = f"servos.{name}"
            rows.append((name, [("show", name), ("edit", f"{key}.channel", None, s.get("channel")),
                                ("edit", f"{key}.neutral_us", None, s.get("neutral_us")),
                                ("edit", f"{key}.deadband_us", 0, band[0]), ("edit", f"{key}.deadband_us", 1, band[1]),
                                ("edit", f"{key}.description", None, s.get("description", "")),
                                ("show", ", ".join(users.get(name, [])) or NONE)]))
        self.servos.set_rows(rows)

        owner = {j.get("encoder"): joint for joint, j in d["joints"].items() if j.get("encoder")}
        self.encoders.set_rows([(name, [("show", name), ("edit", f"encoders.{name}.channel", None, e.get("channel")),
                                        ("show", owner.get(name, NONE)), ("live", NONE, "raw"),
                                        ("live", NONE, "status")]) for name, e in d["encoders"].items()])
        self.forces.set_rows([(name, [("show", name),
                                      ("edit", f"force_sensors.{name}.adc_channel", None, f.get("adc_channel")),
                                      ("edit", f"force_sensors.{name}.input", None, f.get("input")),
                                      ("edit", f"force_sensors.{name}.max_v", None, f.get("max_v")),
                                      ("live", NONE, "value"), ("live", NONE, "status")])
                              for name, f in d["force_sensors"].items()])
        rows = []
        for name, j in d["joints"].items():
            key = f"joints.{name}"
            limits = j.get("limits_deg") or [None, None]
            band = j.get("deadband") or [None, None]
            rows.append((name, [("show", name), ("edit", f"{key}.enabled", None, j.get("enabled")),
                                ("edit", f"{key}.description", None, j.get("description", "")),
                                ("show", signs_text(j.get("servos", {}))),
                                ("edit", f"{key}.encoder", None, j.get("encoder")),
                                ("edit", f"{key}.zero_deg", None, j.get("zero_deg")),
                                ("edit", f"{key}.invert", None, j.get("invert")),
                                ("edit", f"{key}.limits_deg", 0, limits[0]),
                                ("edit", f"{key}.limits_deg", 1, limits[1]),
                                ("edit", f"{key}.deadband", 0, band[0]), ("edit", f"{key}.deadband", 1, band[1]),
                                ("live", NONE, "position"), ("live", NONE, "status"),
                                ("edit", f"{key}.motion", None, j.get("motion"))]))
        self.joints.set_rows(rows)
        self._fill_joint_list()

    def apply_edits(self):
        values, errors = {}, []
        for table in (self.servos, self.encoders, self.forces, self.joints):
            table.edits(values, errors)
        if errors:
            self.status.setText("Δεν στάλθηκαν:\n" + "\n".join(errors))
            return
        if not values:
            self.status.setText("Καμία αλλαγή.")
            return
        self.apply_requested.emit(CALIBRATION_NODE, values)
        self.status.setText(f"Στάλθηκαν {len(values)} αλλαγές…")

    def show_set_results(self, node, results):
        if node != CALIBRATION_NODE:
            return
        rejected = sorted({reason for _, ok, reason in results if not ok})
        saving, self._saving = self._saving, False
        if rejected:
            self.note("error", "Απορρίφθηκαν (καμία δεν εφαρμόστηκε): " + "; ".join(rejected))
            return
        if saving:                                    # «Κράτα τις τιμές»: and to the file
            self.bench.saved()
            if self._saving_step:
                self.mark_done(*self._saving_step)
                self._saving_step = None
            self.note("info", f"✓ Ισχύουν {len(results)} τιμές· αποθήκευση στο arm.yaml…")
            self.save_file()
        else:
            self.note("info", f"✓ Εφαρμόστηκαν {len(results)} αλλαγές (ισχύουν τώρα). Για να μείνουν: "
                              "«Αποθήκευση στο αρχείο».")
        self.load_requested.emit(CALIBRATION_NODE)

    # ---------------------------------------------------------------- live values
    def update_diagnostics(self, statuses):
        if self.data is None:
            return
        encoder_of = {joint: j.get("encoder") for joint, j in self.data["joints"].items()}
        for s in statuses:
            kind, _, name = s["name"].partition("/")
            values = s["values"]
            if kind == "encoder" and name in encoder_of:
                self.joints.set_live(name, "position", values.get("position_deg", NONE))
                self.joints.set_live(name, "status", s["message"])
                if encoder_of[name]:
                    self.encoders.set_live(encoder_of[name], "raw", values.get("raw_deg", NONE))
                    self.encoders.set_live(encoder_of[name], "status", s["message"])
            elif kind == "force":
                self.forces.set_live(name, "value", values.get("value", NONE))
                self.forces.set_live(name, "status", s["message"])
