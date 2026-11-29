"""Μετρήσεις: start a recording with a note of what is being tested, and see the ones already made
(ADR-0020: rosbag in <ARM_DATA_DIR>/recordings/<date_time>/)."""

from pathlib import Path

from ..qt import QtCore, QtWidgets


class RecordingsPage(QtWidgets.QWidget):
    def __init__(self, rec_button: QtWidgets.QPushButton, folder: Path, parent=None):
        super().__init__(parent)
        self._folder = Path(folder)
        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(16)

        bar = QtWidgets.QFrame()
        bar.setProperty("card", True)
        row = QtWidgets.QHBoxLayout(bar)
        row.setContentsMargins(20, 18, 20, 18)
        row.setSpacing(14)
        box = QtWidgets.QVBoxLayout()
        caption = QtWidgets.QLabel("Τι δοκιμάζεις")
        caption.setProperty("heading", "3")
        self.note = QtWidgets.QLineEdit()
        self.note.setPlaceholderText("π.χ. joint_3, βήμα 20°, kp 0.02")
        box.addWidget(caption)
        box.addWidget(self.note)
        row.addLayout(box, 1)
        self.rec_button = rec_button
        row.addWidget(rec_button, 0, QtCore.Qt.AlignBottom)
        layout.addWidget(bar)

        card = QtWidgets.QFrame()
        card.setProperty("card", True)
        inner = QtWidgets.QVBoxLayout(card)
        inner.setContentsMargins(20, 18, 20, 18)
        head = QtWidgets.QHBoxLayout()
        title = QtWidgets.QLabel("Καταγραφές")
        title.setProperty("heading", "2")
        where = QtWidgets.QLabel(str(self._folder))
        where.setProperty("muted", True)
        where.setTextInteractionFlags(QtCore.Qt.TextSelectableByMouse)
        head.addWidget(title)
        head.addStretch(1)
        head.addWidget(where)
        inner.addLayout(head)
        self.list = QtWidgets.QListWidget()
        inner.addWidget(self.list, 1)
        self.empty = QtWidgets.QLabel("Καμία καταγραφή ακόμα. Ξεκίνα το σύστημα και πάτα «Ξεκίνα καταγραφή».")
        self.empty.setProperty("muted", True)
        inner.addWidget(self.empty)
        inner.addStretch(0)
        layout.addWidget(card, 1)
        self._inner = inner
        self.refresh()

    def note_text(self) -> str:
        return self.note.text().strip()

    def refresh(self):
        names = sorted((p.name for p in self._folder.iterdir() if p.is_dir()), reverse=True) \
            if self._folder.is_dir() else []
        self.list.clear()
        self.list.addItems(names)
        self.list.setVisible(bool(names))
        self.empty.setVisible(not names)
        if hasattr(self, "_inner"):    # empty: the message right under the heading, the rest blank
            self._inner.setStretch(self._inner.count() - 1, 0 if names else 1)

    def showEvent(self, event):
        self.refresh()
        super().showEvent(event)
