"""Dark and light themes for Arm Studio (Fusion style + palette + stylesheet).

The look of the 2026-11 redesign (mockup «Arm Studio — νέο UI»): graphite surfaces without borders,
large radii, one blue for everything that sends a command (active tab, «Στείλε», target), green and
amber for ok / caution, and the STOP red with a yellow ring like a real E-stop.
"""

import tempfile
from dataclasses import dataclass
from pathlib import Path

from .qt import QtCore, QtGui, QtWidgets

FONT_FAMILIES = ("Commissioner", "Inter", "Cantarell", "Ubuntu", "Noto Sans", "DejaVu Sans")


@dataclass(frozen=True)
class Theme:
    name: str
    bg: str  # window background
    surface: str  # cards
    raised: str  # buttons, inputs
    border: str  # hairlines inside cards
    fg: str
    muted: str
    accent: str  # blue: sends a command
    accent_fg: str
    select: str  # lighter blue: selection, targets on dark
    ok: str
    warn: str
    error: str
    stop: str
    stop_pressed: str
    stop_ring: str = "#F5C518"
    ok_bg: str = "#15301F"
    warn_bg: str = "#33280F"
    info_bg: str = "#1A2440"
    viewport: str = "#0D1116"


DARK = Theme(
    name="dark",
    bg="#12161C", surface="#1B2129", raised="#262D38", border="#2A323D",
    fg="#E8ECF1", muted="#9AA4B2", accent="#3D5EF5", accent_fg="#FFFFFF", select="#8FA6FF",
    ok="#2FBF71", warn="#F5A524", error="#E5372B", stop="#E5372B", stop_pressed="#B3261C",
)
LIGHT = Theme(
    name="light",
    bg="#EEF1F4", surface="#FFFFFF", raised="#E6EAF0", border="#D5DBE3",
    fg="#1A1F26", muted="#5A6472", accent="#2B59FF", accent_fg="#FFFFFF", select="#2B59FF",
    ok="#12A150", warn="#C27A00", error="#D92D20", stop="#D92D20", stop_pressed="#A51F15",
    ok_bg="#E7F6EC", warn_bg="#FFF4DB", info_bg="#E8EEFF", viewport="#1C222B",
)
THEMES = {"dark": DARK, "light": LIGHT}

_current = DARK


def current() -> Theme:
    return _current


def _palette(t: Theme) -> QtGui.QPalette:
    p = QtGui.QPalette()
    c = QtGui.QColor
    roles = {
        QtGui.QPalette.Window: t.bg,
        QtGui.QPalette.WindowText: t.fg,
        QtGui.QPalette.Base: t.raised,
        QtGui.QPalette.AlternateBase: t.surface,
        QtGui.QPalette.ToolTipBase: t.raised,
        QtGui.QPalette.ToolTipText: t.fg,
        QtGui.QPalette.Text: t.fg,
        QtGui.QPalette.Button: t.raised,
        QtGui.QPalette.ButtonText: t.fg,
        QtGui.QPalette.BrightText: t.error,
        QtGui.QPalette.Highlight: t.accent,
        QtGui.QPalette.HighlightedText: "#ffffff",
        QtGui.QPalette.Link: t.select,
        QtGui.QPalette.PlaceholderText: t.muted,
    }
    for role, colour in roles.items():
        p.setColor(role, c(colour))
    for role in (QtGui.QPalette.WindowText, QtGui.QPalette.Text, QtGui.QPalette.ButtonText):
        p.setColor(QtGui.QPalette.Disabled, role, c(t.muted))
    return p


def _arrow(colour: str, up: bool) -> str:
    """A small arrow as a file: a stylesheet can only take it as an image (and the svg plugin may be missing)."""
    path = Path(tempfile.gettempdir()) / f"arm_studio_{'up' if up else 'down'}_{colour.lstrip('#')}.png"
    if not path.is_file():
        image = QtGui.QImage(20, 12, QtGui.QImage.Format_ARGB32)
        image.fill(QtCore.Qt.transparent)
        p = QtGui.QPainter(image)
        p.setRenderHint(QtGui.QPainter.Antialiasing)
        p.setPen(QtGui.QPen(QtGui.QColor(colour), 3, QtCore.Qt.SolidLine, QtCore.Qt.RoundCap, QtCore.Qt.RoundJoin))
        top, bottom = (9, 3) if up else (3, 9)
        p.drawPolyline(QtGui.QPolygonF([QtCore.QPointF(4, top), QtCore.QPointF(10, bottom), QtCore.QPointF(16, top)]))
        p.end()
        image.save(str(path))
    return path.as_posix()


def stylesheet(t: Theme) -> str:
    up, down = _arrow(t.muted, True), _arrow(t.muted, False)
    return f"""
QMainWindow, QDialog {{ background: {t.bg}; }}
QWidget {{ font-size: 14px; }}
QToolTip {{ background: {t.raised}; color: {t.fg}; border: none; padding: 6px 8px; border-radius: 8px; }}
QMenu {{ background: {t.surface}; border: 1px solid {t.border}; padding: 6px; border-radius: 10px; }}
QMenu::item {{ padding: 6px 22px; border-radius: 6px; }}
QMenu::item:selected {{ background: {t.accent}; color: #ffffff; }}

/* ---- top bar (logo, tabs, connection, mode, start/stop, STOP) ---- */
QWidget#top_bar {{ background: {t.surface}; border-radius: 20px; }}
QLabel#app_title {{ font-size: 18px; font-weight: 700; color: {t.fg}; }}
QLabel#app_logo {{ background: {t.accent}; border-radius: 9px; }}
QWidget#nav {{ background: {t.bg}; border-radius: 14px; }}
QPushButton#nav_tab {{ background: transparent; border: none; border-radius: 10px; padding: 9px 16px;
                       color: {t.muted}; font-size: 15px; font-weight: 600; }}
QPushButton#nav_tab:hover {{ color: {t.fg}; }}
QPushButton#nav_tab:checked {{ background: {t.accent}; color: {t.accent_fg}; }}
QLabel#chain {{ border-radius: 12px; padding: 8px 12px; font-weight: 600; }}
QLabel#chain[state="ok"] {{ background: {t.ok_bg}; color: {t.ok}; }}
QLabel#chain[state="warn"] {{ background: {t.warn_bg}; color: {t.warn}; }}
QLabel#chain[state="off"] {{ background: {t.raised}; color: {t.muted}; }}

/* ---- the buttons of the 3D view ---- */
QFrame#view_tools {{ background: {t.surface}; border: 1px solid {t.border}; border-radius: 14px; }}
QFrame#view_tools QToolButton {{ background: transparent; color: {t.fg}; border: none; border-radius: 9px; padding: 6px 8px;
                                font-weight: 600; }}
QFrame#view_tools QToolButton:hover {{ background: {t.border}; }}
QFrame#view_tools QToolButton:checked {{ background: {t.accent}; color: {t.accent_fg}; }}
QFrame#view_tools QToolButton::menu-indicator {{ image: none; width: 0; }}

/* ---- cards ---- */
QFrame[card="true"] {{ background: {t.surface}; border-radius: 24px; }}
QFrame[inset="true"] {{ background: {t.raised}; border-radius: 16px; }}
QLabel[heading="1"] {{ font-size: 26px; font-weight: 700; }}
QLabel[heading="2"] {{ font-size: 18px; font-weight: 700; }}
QLabel[heading="3"] {{ font-size: 15px; font-weight: 600; }}
QLabel[readout="true"] {{ background: {t.bg}; border-radius: 12px; padding: 7px 10px; font-weight: 700; }}
QLabel[muted="true"] {{ color: {t.muted}; }}
QLabel[big="true"] {{ font-size: 24px; font-weight: 700; }}

/* ---- status: pills and the dots of the connection chain ---- */
QLabel[pill="true"] {{ border-radius: 10px; padding: 3px 10px; font-weight: 600; }}
QLabel[pill="true"][state="ok"] {{ background: {t.ok_bg}; color: {t.ok}; }}
QLabel[pill="true"][state="warn"] {{ background: {t.warn_bg}; color: {t.warn}; }}
QLabel[pill="true"][state="off"] {{ background: {t.raised}; color: {t.muted}; }}
QLabel[pill="true"][state="error"] {{ background: {t.warn_bg}; color: {t.error}; }}
QLabel[pill="true"][state="on"] {{ background: {t.warn_bg}; color: {t.warn}; }}
QLabel[dot="true"] {{ border-radius: 8px; min-width: 16px; max-width: 16px; min-height: 16px; max-height: 16px; }}
QLabel[dot="true"][state="ok"] {{ background: {t.ok}; }}
QLabel[dot="true"][state="warn"] {{ background: transparent; border: 3px solid {t.warn}; min-width: 10px; max-width: 10px;
                                    min-height: 10px; max-height: 10px; }}
QLabel[dot="true"][state="off"] {{ background: {t.raised}; }}
QFrame[rail="true"] {{ background: {t.raised}; min-width: 2px; max-width: 2px; }}
QFrame[rail="true"][state="ok"] {{ background: {t.ok}; }}

/* ---- message bar ---- */
QFrame#message_bar {{ border-radius: 14px; background: {t.surface}; }}
QFrame#message_bar[state="ok"] {{ background: {t.ok_bg}; }}
QFrame#message_bar[state="warning"] {{ background: {t.warn_bg}; }}
QFrame#message_bar[state="error"] {{ background: {t.warn_bg}; }}
QFrame#message_bar[state="info"] {{ background: {t.info_bg}; }}
QFrame#message_bar QLabel {{ color: {t.fg}; }}
QFrame#message_bar[state="warning"] QLabel, QFrame#message_bar[state="error"] QLabel {{ color: {t.warn}; }}
QFrame#message_bar[state="ok"] QLabel {{ color: {t.ok}; }}
QFrame#message_bar[state="info"] QLabel {{ color: {t.select}; }}

/* ---- older panels still in use ---- */
QPushButton#arrow {{ font-size: 20px; font-weight: 700; background: {t.raised}; border: none; border-radius: 12px; }}
QPushButton#arrow:pressed {{ background: {t.accent}; color: {t.accent_fg}; }}
QLabel#step_title {{ font-size: 18px; font-weight: 700; }}
QLabel#step_number {{ color: {t.muted}; font-weight: 600; }}
QPushButton[step="current"] {{ background: {t.accent}; color: {t.accent_fg}; font-weight: 700; }}
QPushButton[step="done"] {{ color: {t.ok}; }}
QTabWidget::pane {{ border: none; }}
QTabBar::tab {{ background: transparent; color: {t.muted}; padding: 8px 16px; border: none; border-radius: 10px;
               margin-right: 4px; }}
QTabBar::tab:selected {{ background: {t.raised}; color: {t.fg}; }}
QGroupBox {{ border: none; border-radius: 20px; margin-top: 30px; padding: 14px 14px 12px 14px; background: {t.surface}; }}
QGroupBox::title {{ subcontrol-origin: margin; left: 14px; top: 4px; padding: 0 2px; color: {t.fg};
                   font-size: 15px; font-weight: 700; }}
QGroupBox:disabled {{ color: {t.muted}; }}

/* ---- controls ---- */
QPushButton {{ background: {t.raised}; color: {t.fg}; border: none; border-radius: 12px; padding: 9px 16px;
               font-weight: 600; }}
QPushButton:hover {{ background: {t.border}; }}
QPushButton:disabled {{ color: {t.muted}; background: {t.raised}; }}
QPushButton:checked {{ background: {t.info_bg}; color: {t.select}; }}
QPushButton[primary="true"] {{ background: {t.accent}; color: {t.accent_fg}; font-weight: 700; }}
QPushButton[primary="true"]:hover {{ background: {t.select}; color: {t.bg}; }}
QPushButton[primary="true"]:disabled {{ background: {t.raised}; color: {t.muted}; }}
QPushButton#stop_button {{ background: {t.stop}; color: #ffffff; border: 3px solid {t.stop_ring}; font-weight: 700;
                           font-size: 17px; padding: 10px 26px; border-radius: 14px; }}
QPushButton#stop_button:pressed {{ background: {t.stop_pressed}; }}
QPushButton#rec_button {{ font-weight: 700; }}
QPushButton#rec_button:checked {{ background: {t.error}; color: #ffffff; }}
QPushButton[link="true"] {{ background: transparent; color: {t.select}; padding: 4px 6px; }}

QLineEdit, QSpinBox, QDoubleSpinBox, QComboBox {{ background: {t.raised}; color: {t.fg}; border: 2px solid transparent;
                                                  border-radius: 12px; padding: 7px 10px;
                                                  selection-background-color: {t.accent}; }}
QLineEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus, QComboBox:focus {{ border-color: {t.accent}; }}
QComboBox::drop-down {{ border: none; width: 24px; }}
QComboBox::down-arrow {{ image: url({down}); width: 10px; height: 6px; }}
QSpinBox, QDoubleSpinBox {{ padding-right: 22px; }}
QSpinBox::up-button, QDoubleSpinBox::up-button {{ subcontrol-origin: border; subcontrol-position: top right;
                                                width: 20px; border: none; background: transparent; margin-top: 4px; }}
QSpinBox::down-button, QDoubleSpinBox::down-button {{ subcontrol-origin: border; subcontrol-position: bottom right;
                                                width: 20px; border: none; background: transparent; margin-bottom: 4px; }}
QSpinBox::up-arrow, QDoubleSpinBox::up-arrow {{ image: url({up}); width: 10px; height: 6px; }}
QSpinBox::down-arrow, QDoubleSpinBox::down-arrow {{ image: url({down}); width: 10px; height: 6px; }}
QFrame[inset="true"] QComboBox, QFrame[inset="true"] QPushButton {{ background: {t.border}; min-width: 80px; }}
QFrame[inset="true"] QPushButton:hover {{ background: {t.accent}; color: {t.accent_fg}; }}
QComboBox QAbstractItemView {{ background: {t.surface}; border: 1px solid {t.border}; selection-background-color: {t.accent}; }}
QSpinBox[modified="true"], QDoubleSpinBox[modified="true"], QLineEdit[modified="true"] {{ border: 2px solid {t.warn}; }}
QCheckBox {{ spacing: 8px; }}

QTableWidget, QTreeWidget, QListWidget, QPlainTextEdit {{ background: {t.surface}; border: none; border-radius: 14px;
                                                         gridline-color: {t.border}; }}
QHeaderView::section {{ background: {t.surface}; color: {t.muted}; border: none; border-bottom: 1px solid {t.border};
                       padding: 6px 8px; font-weight: 600; }}
QGraphicsView {{ border: none; border-radius: 24px; background: {t.viewport}; }}

QSlider {{ background: transparent; min-height: 24px; }}
QSlider::groove:horizontal {{ height: 6px; background: {t.raised}; border: none; border-radius: 3px; }}
QSlider::add-page:horizontal {{ background: {t.raised}; border-radius: 3px; }}
QSlider::sub-page:horizontal {{ background: {t.accent}; border-radius: 3px; }}
QSlider::handle:horizontal {{ background: {t.fg}; width: 18px; height: 18px; margin: -6px 0; border-radius: 9px; }}
QSlider::handle:horizontal:hover {{ background: {t.select}; }}
QSlider::sub-page:horizontal:disabled {{ background: {t.muted}; }}

QSplitter::handle {{ background: transparent; }}
QScrollArea {{ border: none; background: transparent; }}
QScrollArea > QWidget > QWidget {{ background: transparent; }}
QStackedWidget {{ background: transparent; }}
QScrollBar:vertical {{ background: transparent; width: 10px; }}
QScrollBar::handle:vertical {{ background: {t.border}; border-radius: 5px; min-height: 24px; }}
QScrollBar:horizontal {{ background: transparent; height: 10px; }}
QScrollBar::handle:horizontal {{ background: {t.border}; border-radius: 5px; min-width: 24px; }}
QScrollBar::add-line, QScrollBar::sub-line {{ height: 0; width: 0; }}
"""


def _font() -> QtGui.QFont:
    """The first of FONT_FAMILIES that is installed (Commissioner is drawn for Greek too)."""
    available = set(QtGui.QFontDatabase().families())
    family = next((f for f in FONT_FAMILIES if f in available), None)
    font = QtGui.QFont(family) if family else QtWidgets.QApplication.font()
    font.setPointSizeF(10.5)
    return font


def apply(name: str):
    global _current
    _current = THEMES.get(name, DARK)
    app = QtWidgets.QApplication.instance()
    app.setStyle("Fusion")
    app.setFont(_font())
    app.setPalette(_palette(_current))
    app.setStyleSheet(stylesheet(_current))


def repolish(widget):
    """Re-apply the stylesheet after a dynamic property (state, modified) changed."""
    widget.style().unpolish(widget)
    widget.style().polish(widget)


def set_state(widget, state: str):
    """Set the `state` property (ok / warn / off …) that the stylesheet colours by."""
    if widget.property("state") != state:
        widget.setProperty("state", state)
        repolish(widget)
