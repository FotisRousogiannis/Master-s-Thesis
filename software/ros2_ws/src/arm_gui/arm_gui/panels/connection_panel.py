"""Connection to the arm (ADR-0021), as a chain: each link needs the one before it, so the first one that
is not green is the one to fix.

    Καλώδιο Ethernet → Raspberry Pi → σύνδεση UDP (arm_link ping) → SSH → driver του βραχίονα (ROS 2)

The last link has «Ξεκίνα τον driver»: the container on the Pi stays stopped after `docker compose stop`
(for teleop.py), even after a reboot (`restart: unless-stopped`), and nothing else starts it.
Network settings of the computer and the Pi are changed once, outside the app.
"""

import threading
from pathlib import Path

from .. import link, theme
from ..qt import QtCore, QtWidgets, Signal
from ..tools import PiTarget

PI_NODE = "/arm_pi_driver"  # ADR-0021
QUICK_PINGS = 10      # with «Βρες και έλεγξε»
FULL_PINGS = 100      # with «Μέτρηση σύνδεσης»
PING_TIMEOUT_S = 0.3  # per ping: well above the 0.4 ms measured on the cable, room for WiFi
SLOW_MS = 10.0        # max RTT above this (a 100 Hz control cycle is 10 ms) -> «ασταθής»
ROWS = [
    ("cable", "Καλώδιο Ethernet"),
    ("pi", "Το Pi απαντά"),
    ("udp", "Ποιότητα σύνδεσης"),
    ("ssh", "SSH"),
    ("ros", "Driver του βραχίονα"),
]
SETUP_HELP = (
    "Μία φορά (οδηγός: docs/setup/raspberry_pi.md). Στον υπολογιστή: "
    "<code>software/launcher/pi_link.sh setup-direct</code>. Στο Pi: "
    "<code>bash software/arm_link/systemd/install.sh</code>"
)


class ConnectionPanel(QtWidgets.QWidget):
    pi_changed = Signal(object)  # PiTarget
    driver_start_requested = Signal()
    driver_stop_requested = Signal()
    _done = Signal(object, object)  # callback, result: back to the GUI thread

    def __init__(self, ssh_dir: Path, parent=None):
        super().__init__(parent)
        self._ssh_dir = Path(ssh_dir)
        self._pi = PiTarget()
        self._run_async = True  # tests run the checks inline
        self._done.connect(lambda callback, result: callback(result))

        card = QtWidgets.QFrame()
        card.setProperty("card", True)
        outer = QtWidgets.QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(card)
        layout = QtWidgets.QVBoxLayout(card)
        layout.setContentsMargins(24, 22, 24, 22)
        layout.setSpacing(14)

        title = QtWidgets.QLabel("Σύνδεση με τον βραχίονα")
        title.setProperty("heading", "1")
        sub = QtWidgets.QLabel("Κάθε κρίκος χρειάζεται τον προηγούμενο. Ο πρώτος που δεν είναι πράσινος "
                               "είναι αυτός που φταίει.")
        sub.setProperty("muted", True)
        sub.setWordWrap(True)
        layout.addWidget(title)
        layout.addWidget(sub)

        chain = QtWidgets.QGridLayout()
        chain.setHorizontalSpacing(14)
        chain.setVerticalSpacing(0)
        self._dots, self._rails, self._pills, self._texts = {}, {}, {}, {}
        for i, (key, label) in enumerate(ROWS):
            row = 2 * i
            dot = QtWidgets.QLabel()
            dot.setProperty("dot", True)
            name = QtWidgets.QLabel(label)
            name.setProperty("heading", "3")
            text = QtWidgets.QLabel()
            text.setWordWrap(True)
            text.setProperty("muted", True)
            text.setTextInteractionFlags(QtCore.Qt.TextSelectableByMouse)
            pill = QtWidgets.QLabel()
            pill.setProperty("pill", True)
            words = QtWidgets.QVBoxLayout()
            words.setSpacing(2)
            words.setContentsMargins(0, 10, 0, 10)
            words.addWidget(name)
            words.addWidget(text)
            chain.addWidget(dot, row, 0, QtCore.Qt.AlignHCenter | QtCore.Qt.AlignVCenter)
            chain.addLayout(words, row, 1)
            chain.addWidget(pill, row, 2, QtCore.Qt.AlignVCenter)
            if i < len(ROWS) - 1:
                rail = QtWidgets.QFrame()
                rail.setProperty("rail", True)
                rail.setFixedHeight(10)
                chain.addWidget(rail, row + 1, 0, QtCore.Qt.AlignHCenter)
                self._rails[key] = rail
            self._dots[key], self._pills[key], self._texts[key] = dot, pill, text
        chain.setColumnStretch(1, 1)
        chain.setColumnMinimumWidth(0, 22)
        self._driver_start = QtWidgets.QPushButton("Ξεκίνα τον driver")
        self._driver_start.setProperty("primary", True)
        self._driver_start.setToolTip("docker compose start στο Pi, μέσω SSH")
        self._driver_start.clicked.connect(self.driver_start_requested.emit)
        chain.addWidget(self._driver_start, 2 * (len(ROWS) - 1), 3, QtCore.Qt.AlignVCenter)
        layout.addLayout(chain)

        line = QtWidgets.QFrame()
        line.setFixedHeight(1)
        line.setStyleSheet(f"background: {theme.current().border};")
        layout.addWidget(line)

        form = QtWidgets.QHBoxLayout()
        form.setSpacing(10)
        self._host = QtWidgets.QLineEdit(self._pi.host)
        self._host.setPlaceholderText("κενό: το βρίσκει η «Βρες το Pi»")
        self._user = QtWidgets.QLineEdit()
        self._user.setPlaceholderText("χρήστης στο Pi")
        self._repo = QtWidgets.QLineEdit(self._pi.repo)
        self._repo.setToolTip("Φάκελος του repo στο Pi (σχετικά με το home ή απόλυτος)")
        for label, widget, stretch in (("Διεύθυνση", self._host, 3), ("Χρήστης", self._user, 2),
                                       ("Repo", self._repo, 3)):
            box = QtWidgets.QVBoxLayout()
            box.setSpacing(6)
            caption = QtWidgets.QLabel(label)
            caption.setProperty("muted", True)
            box.addWidget(caption)
            box.addWidget(widget)
            form.addLayout(box, stretch)
            widget.editingFinished.connect(self._on_edited)
        layout.addLayout(form)

        buttons = QtWidgets.QHBoxLayout()
        self._find = QtWidgets.QPushButton("Βρες το Pi και έλεγξε")
        self._find.setProperty("primary", True)
        self._find.clicked.connect(self.check_all)
        self._measure = QtWidgets.QPushButton("Μέτρηση σύνδεσης")
        self._measure.setToolTip(f"{FULL_PINGS} ping UDP προς το Pi: απώλειες, χρόνος πήγαινε-έλα, jitter")
        self._measure.clicked.connect(self.measure)
        self._key = QtWidgets.QPushButton("Κλειδί SSH…")
        self._key.setToolTip("Μία φορά: ζητά τον κωδικό του χρήστη στο Pi και μετά δεν τον ξαναζητά")
        self._key.clicked.connect(self.setup_key)
        self._driver_stop = QtWidgets.QPushButton("Σταμάτα τον driver για το teleop")
        self._driver_stop.setToolTip("docker compose stop στο Pi: ελευθερώνει το I²C για τα εργαλεία του πάγκου")
        self._driver_stop.clicked.connect(self.driver_stop_requested.emit)
        for b in (self._find, self._measure, self._key, self._driver_stop):
            buttons.addWidget(b)
        buttons.addStretch(1)
        layout.addLayout(buttons)

        help_ = QtWidgets.QLabel(SETUP_HELP)
        help_.setWordWrap(True)
        help_.setTextInteractionFlags(QtCore.Qt.TextSelectableByMouse)
        help_.setProperty("muted", True)
        layout.addWidget(help_)
        layout.addStretch(1)

        for key, _ in ROWS:
            self._set(key, "off", "—", "δεν ελέγχθηκε")
        self.set_nodes([])

    # ------------------------------------------------------------------ inputs
    def set_pi(self, pi: PiTarget):
        self._pi = pi
        self._host.setText(pi.host)
        self._user.setText(pi.user)
        self._repo.setText(pi.repo)

    @property
    def pi(self) -> PiTarget:
        return self._pi

    def set_nodes(self, nodes):
        if PI_NODE in nodes:
            self._set("ros", "ok", "τρέχει", f"{PI_NODE}: το PC και το Pi βλέπουν το ένα το άλλο")
        else:
            self._set("ros", "warn", "σβηστός",
                      "Δεν φαίνεται το node του Pi. Μάλλον σταμάτησε για το teleop: «Ξεκίνα τον driver».")
        self._driver_start.setVisible(PI_NODE not in nodes)

    def driver_note(self, text: str):
        """Result of «Ξεκίνα / Σταμάτα τον driver» (the node itself shows up within a few seconds)."""
        self._texts["ros"].setText(text)

    # ------------------------------------------------------------------ actions
    def check_all(self):
        self._find.setEnabled(False)
        self._set("pi", "off", "…", "αναζήτηση")
        host, user = self._pi.host, self._pi.user

        def work():
            cable = link.has_local_address(link.PC_DIRECT)
            reachable = link.port_open(host) if host else False
            found, how = (host, "όπως ορίστηκε") if reachable else link.find_pi()
            quality = link.measure_link(found, QUICK_PINGS, PING_TIMEOUT_S) if found else (None, "")
            ssh = link.check_ssh(found, user, self._ssh_dir) if found and user else None
            return cable, host, found, how, quality, ssh

        self._run(work, self._show_checks)

    def measure(self):
        host = self._pi.host
        if not host:
            self._set("udp", "warn", "λείπει", "Πάτα πρώτα «Βρες το Pi και έλεγξε» ή γράψε τη διεύθυνση.")
            return
        self._measure.setEnabled(False)
        self._set("udp", "off", "…", f"{FULL_PINGS} ping προς {host}")
        self._run(lambda: link.measure_link(host, FULL_PINGS, PING_TIMEOUT_S), self._show_measure)

    def setup_key(self):
        if not (self._pi.host and self._pi.user):
            self._set("ssh", "warn", "λείπει", "Συμπλήρωσε διεύθυνση και χρήστη.")
            return
        password = self.ask_password()
        if password is None:
            return
        self._key.setEnabled(False)
        self._set("ssh", "off", "…", "αντιγραφή κλειδιού στο Pi")
        host, user = self._pi.host, self._pi.user
        self._run(lambda: link.install_key(host, user, password, self._ssh_dir), self._show_key)

    def ask_password(self):
        text, ok = QtWidgets.QInputDialog.getText(
            self, "Κλειδί SSH", f"Κωδικός του {self._pi.user}@{self._pi.host} (μία φορά, δεν αποθηκεύεται):",
            QtWidgets.QLineEdit.Password)
        return text if ok else None

    # ------------------------------------------------------------------ internals
    def _run(self, work, callback):
        if not self._run_async:
            callback(work())
            return
        threading.Thread(target=lambda: self._done.emit(callback, work()), daemon=True).start()

    def _show_checks(self, result):
        cable, tried, found, how, quality, ssh = result
        self._find.setEnabled(True)
        if cable:
            self._set("cable", "ok", "ενεργό", f"Αυτός ο υπολογιστής είναι {link.PC_DIRECT} στο καλώδιο.")
        else:
            self._set("cable", "off", "όχι", "Καλώδιο αποσυνδεδεμένο, ή δεν έγινε το pi_link.sh setup-direct.")
        if not found:
            where = f"{tried}, " if tried else ""
            detail = f" ({how})" if how else ""
            self._set("pi", "warn", "δεν βρέθηκε",
                      f"Δοκιμάστηκαν: {where}εύρεση UDP σε όλα τα δίκτυα, {link.PI_DIRECT}, "
                      f"{link.PI_NAME}.local{detail}")
            self._set("udp", "off", "—", "χωρίς Pi")
            self._set("ssh", "off", "—", "χωρίς Pi")
            return
        self._set("pi", "ok", found, how)
        self._show_quality(quality)
        if found != self._pi.host:
            self._host.setText(found)
            self._on_edited()
        if ssh is None:
            self._set("ssh", "warn", "λείπει", "Συμπλήρωσε τον χρήστη του Pi.")
        else:
            ok, message = ssh
            self._set("ssh", "ok" if ok else "warn", "εντάξει" if ok else "όχι", message)

    def _show_measure(self, result):
        self._measure.setEnabled(True)
        self._show_quality(result)

    def _show_quality(self, result):
        stats, why = result
        if stats is None:
            self._set("udp", "warn", "όχι", why)
            return
        received = len(stats.rtts_ns)
        if received == 0:
            self._set("udp", "warn", "δεν απαντά",
                      f"0/{stats.sent_count} απαντήσεις: τρέχει η υπηρεσία arm-link-echo στο Pi;")
            return
        text = (f"{stats.loss_percent:.0f} % απώλειες ({received}/{stats.sent_count}), "
                f"RTT {stats.avg_ms:.2f} ms (max {stats.max_ms:.2f}), jitter {stats.jitter_ms:.2f} ms")
        good = stats.loss_percent == 0 and stats.max_ms < SLOW_MS
        self._set("udp", "ok" if good else "warn", "καλή" if good else "ασταθής", text)

    def _show_key(self, result):
        ok, message = result
        self._key.setEnabled(True)
        self._set("ssh", "ok" if ok else "warn", "εντάξει" if ok else "όχι", message)

    def _on_edited(self):
        self._pi = PiTarget(self._host.text().strip(), self._user.text().strip(), self._repo.text().strip())
        self.pi_changed.emit(self._pi)

    def _set(self, key, state, pill_text, text):
        pill = self._pills[key]
        pill.setText(pill_text)
        theme.set_state(pill, state)
        theme.set_state(self._dots[key], state if state in ("ok", "warn") else "off")
        if key in self._rails:
            theme.set_state(self._rails[key], "ok" if state == "ok" else "off")
        self._texts[key].setText(text)
