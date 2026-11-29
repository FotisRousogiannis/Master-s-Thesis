"""Message bar at the bottom of the window: the last thing the user must notice (warning, error, result),
coloured by its level, how many devices are in warning now, and «Όλα τα μηνύματα» for the history
and the full log of every program.
"""

import time

from .. import theme
from ..qt import QtWidgets, Signal

MAX_ITEMS = 200
MARKS = {"info": "•", "warning": "⚠", "error": "✖", "ok": "✓"}


class MessagesStrip(QtWidgets.QFrame):
    warnings_changed = Signal(int)  # how many devices are in warning/error now
    show_all_requested = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("message_bar")
        layout = QtWidgets.QHBoxLayout(self)
        layout.setContentsMargins(16, 8, 10, 8)
        layout.setSpacing(10)
        self._last = QtWidgets.QLabel("Έτοιμο.")
        self.warnings_label = QtWidgets.QLabel("")
        all_ = QtWidgets.QPushButton("Όλα τα μηνύματα")
        all_.setProperty("link", True)
        all_.clicked.connect(self.show_all_requested.emit)
        layout.addWidget(self._last, 1)
        layout.addWidget(self.warnings_label)
        layout.addWidget(all_)
        self.list = QtWidgets.QListWidget()   # the history: shown in the «Όλα τα μηνύματα» dialog
        self._levels = {}  # diagnostic name -> last level (0 ok, 1 warn, 2 error, 3 stale)
        theme.set_state(self, "none")

    def add(self, level: str, text: str):
        self.list.addItem(f"{time.strftime('%H:%M:%S')}  {MARKS.get(level, '•')} {text}")
        while self.list.count() > MAX_ITEMS:
            self.list.takeItem(0)
        self.list.scrollToBottom()
        self._last.setText(f"{MARKS.get(level, '•')}  {text}")
        theme.set_state(self, level)

    def texts(self) -> list:
        return [self.list.item(i).text() for i in range(self.list.count())]

    def set_warning_count(self, count: int):
        self.warnings_label.setText(
            "" if not count else ("1 συσκευή με προειδοποίηση" if count == 1 else f"{count} συσκευές με προειδοποίηση"))

    def update_diagnostics(self, statuses):
        """A device entering or leaving warning/error becomes one message (not one per second)."""
        for s in statuses:
            name, level = s["name"], s["level"]
            before = self._levels.get(name)
            self._levels[name] = level
            if before == level or (before is None and level == 0):
                continue
            if level >= 2:
                self.add("error", f"{name}: {s['message']}")
            elif level == 1:
                self.add("warning", f"{name}: {s['message']}")
            elif before is not None:
                self.add("ok", f"{name}: εντάξει")
        count = sum(1 for level in self._levels.values() if level in (1, 2))
        self.set_warning_count(count)
        self.warnings_changed.emit(count)
