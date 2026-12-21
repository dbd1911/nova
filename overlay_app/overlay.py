"""The always-on-top overlay window and the settings dialog."""
from __future__ import annotations

import math
import time

from PySide6.QtCore import QEvent, QPoint, QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QGuiApplication, QPainter, QPen, QRadialGradient
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDoubleSpinBox, QDialog, QDialogButtonBox, QFormLayout, QFrame, QHBoxLayout, QLabel, QLineEdit,
    QMenu, QPlainTextEdit, QPushButton, QSpinBox, QVBoxLayout, QWidget,
)

from . import winutil
from .config import LOG_DIR
from .usage import UsageMeter, fmt_cost
from .voice import NATURAL_VOICES

STATE_COLORS = {
    "idle": "#6b7280", "listening": "#22c55e", "hearing": "#ef4444", "transcribing": "#f59e0b", "thinking": "#8b5cf6",
    "acting": "#3b82f6", "speaking": "#10b981", "error": "#dc2626",
}

STYLE = """
#panel { background: rgba(20, 22, 28, 235); border: 1px solid rgba(255,255,255,30); border-radius: 14px; }
QLabel { color: #e5e7eb; font-family: 'Segoe UI'; font-size: 10pt; }
#status { color: #d1d5db; }
#heard { color: #f9fafb; font-weight: 600; }
QPlainTextEdit { background: transparent; color: #cbd5e1; border: none; font-family: 'Cascadia Mono','Consolas';
                 font-size: 8.5pt; }
QLineEdit { background: rgba(255,255,255,18); color: #f3f4f6; border: 1px solid rgba(255,255,255,35);
            border-radius: 8px; padding: 5px 8px; font-family: 'Segoe UI'; font-size: 10pt; }
QPushButton { background: rgba(255,255,255,20); color: #f3f4f6; border: none; border-radius: 8px;
              padding: 4px 9px; font-family: 'Segoe UI Symbol','Segoe UI'; font-size: 10pt; }
QPushButton:hover { background: rgba(255,255,255,45); }
#mic[active="true"] { background: #ef4444; }
#stop { background: rgba(239,68,68,60); }
"""


def pretty_hotkey(h: str) -> str:
    return "+".join(p.strip("<>").capitalize() for p in h.split("+"))


class Dot(QWidget):
    def __init__(self):
        super().__init__()
        self.setFixedSize(14, 14)
        self.color = QColor(STATE_COLORS["idle"])
        self.level = 0.0

    def set_state(self, state: str):
        self.color = QColor(STATE_COLORS.get(state, "#6b7280"))
        self.update()

    def set_level(self, level: float):
        self.level = level
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        if self.level > 0.02:
            halo = QColor(self.color)
            halo.setAlpha(90)
            p.setBrush(halo)
            r = 4 + 3 * self.level
            p.drawEllipse(self.rect().center(), r + 3, r + 3)
        p.setBrush(self.color)
        p.drawEllipse(self.rect().center(), 5, 5)


class Overlay(QWidget):
    submitted = Signal(str)
    talk_clicked = Signal()
    stop_clicked = Signal()
    new_chat_clicked = Signal()
    settings_clicked = Signal()
    quit_clicked = Signal()
    moved = Signal(int, int)
    capture_checked = Signal(bool)

    def __init__(self, cfg: dict):
        super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool)
        self.cfg = cfg
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setWindowTitle("Nova")
        self.setStyleSheet(STYLE)
        self.setWindowOpacity(float(cfg["overlay"].get("opacity", 0.94)))
        self._drag: QPoint | None = None
        self._prev_fg = 0
        self._typing = False
        self.capture_excluded = False
        self.user_hidden = False
        self._agent_hidden = False
        self._capture_reported = False

        panel = QFrame(self)
        panel.setObjectName("panel")
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(panel)

        lay = QVBoxLayout(panel)
        lay.setContentsMargins(12, 10, 12, 10)
        lay.setSpacing(6)

        top = QHBoxLayout()
        self.dot = Dot()
        self.status = QLabel("Ready")
        self.status.setObjectName("status")
        self.mic = QPushButton("🎤")
        self.mic.setObjectName("mic")
        self.mic.setToolTip(f"Start/stop listening ({pretty_hotkey(cfg['hotkeys']['talk'])})")
        self.stop_btn = QPushButton("■")
        self.stop_btn.setObjectName("stop")
        self.stop_btn.setToolTip(f"Stop the current task and clear the queue ({pretty_hotkey(cfg['hotkeys']['stop'])})")
        self.new_btn = QPushButton("↺")
        self.new_btn.setToolTip("New conversation")
        self.set_btn = QPushButton("⚙")
        self.set_btn.setToolTip("Settings")
        self.min_btn = QPushButton("–")
        self.min_btn.setToolTip(f"Hide this panel ({pretty_hotkey(cfg['hotkeys']['toggle_overlay'])})")
        self.quit_btn = QPushButton("✕")
        self.quit_btn.setToolTip("Quit")
        top.addWidget(self.dot)
        top.addWidget(self.status, 1)
        for b in (self.mic, self.stop_btn, self.new_btn, self.set_btn, self.min_btn, self.quit_btn):
            b.setCursor(Qt.PointingHandCursor)
            top.addWidget(b)
        lay.addLayout(top)

        self.heard = QLabel("")
        self.heard.setObjectName("heard")
        self.heard.setWordWrap(True)
        self.heard.hide()
        lay.addWidget(self.heard)

        self.log_view = QPlainTextEdit()
        self.log_view.setReadOnly(True)
        self.log_view.setMaximumBlockCount(300)
        self.log_view.setFixedHeight(120)
        self.log_view.setFocusPolicy(Qt.NoFocus)
        lay.addWidget(self.log_view)

        self.input = QLineEdit()
        self.input.setPlaceholderText(
            f"Type a request, or press {pretty_hotkey(cfg['hotkeys']['talk'])} to start listening")
        self.input.installEventFilter(self)
        lay.addWidget(self.input)

        self.setFixedWidth(460)
        self.mic.clicked.connect(self.talk_clicked)
        self.stop_btn.clicked.connect(self.stop_clicked)
        self.new_btn.clicked.connect(self.new_chat_clicked)
        self.set_btn.clicked.connect(self.settings_clicked)
        self.quit_btn.clicked.connect(self.quit_clicked)
        self.min_btn.clicked.connect(self.toggle_visible)
        self.input.returnPressed.connect(self._submit)

    # ---- window plumbing
    @property
    def hwnd(self) -> int:
        # Cached on the UI thread at show time so worker threads never touch Qt.
        if not getattr(self, "_hwnd", 0):
            self._hwnd = int(self.winId())
        return self._hwnd

    def place(self):
        o = self.cfg["overlay"]
        self.adjustSize()
        if o.get("x") is not None and o.get("y") is not None:
            self.move(int(o["x"]), int(o["y"]))
            return
        geo = QGuiApplication.primaryScreen().availableGeometry()
        pos = o.get("position", "bottom-right")
        x = {"left": geo.left() + 16, "center": geo.center().x() - self.width() // 2}.get(
            pos.split("-")[-1], geo.right() - self.width() - 16)
        y = geo.top() + 16 if pos.startswith("top") else geo.bottom() - self.height() - 16
        self.move(x, y)

    def showEvent(self, e):
        super().showEvent(e)
        QTimer.singleShot(0, self._apply_win_styles)

    def _apply_win_styles(self):
        winutil.set_no_activate(self.hwnd, True)
        if self.cfg["overlay"].get("exclude_from_capture", True):
            self.capture_excluded = winutil.exclude_from_capture(self.hwnd)
        if not self._capture_reported:
            self._capture_reported = True
            self.capture_checked.emit(self.capture_excluded)

    # The agent asks for these (through the UI thread) when it must click under the panel.
    def hide_for_agent(self):
        if self.isVisible() and not self.user_hidden:
            self._agent_hidden = True
            self.hide()

    def show_after_agent(self):
        if self._agent_hidden:
            self._agent_hidden = False
            if not self.user_hidden:
                self.show()

    def physical_rect(self):
        return None if self.user_hidden else winutil.window_rect(self.hwnd)

    def _toggle_log(self):
        self.log_view.setVisible(not self.log_view.isVisible())
        self.adjustSize()

    # ---- typing without stealing focus from the app being controlled
    def eventFilter(self, obj, ev):
        if obj is self.input and ev.type() == QEvent.MouseButtonPress and not self._typing:
            self._begin_typing()
        if obj is self.input and ev.type() == QEvent.KeyPress and ev.key() == Qt.Key_Escape:
            self.input.clear()
            self._end_typing()
            return True
        return super().eventFilter(obj, ev)

    def _begin_typing(self):
        self._typing = True
        self._prev_fg = winutil.get_foreground()
        winutil.set_no_activate(self.hwnd, False)
        self.activateWindow()
        self.raise_()
        self.input.setFocus()

    def _end_typing(self):
        self._typing = False
        self.input.clearFocus()
        winutil.set_no_activate(self.hwnd, True)
        if self._prev_fg and self._prev_fg != self.hwnd:
            winutil.set_foreground(self._prev_fg)

    def _submit(self):
        text = self.input.text().strip()
        self.input.clear()
        self._end_typing()
        if text:
            self.submitted.emit(text)

    # ---- dragging
    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton:
            self._drag = e.globalPosition().toPoint() - self.frameGeometry().topLeft()

    def mouseMoveEvent(self, e):
        if self._drag is not None and e.buttons() & Qt.LeftButton:
            self.move(e.globalPosition().toPoint() - self._drag)

    def mouseReleaseEvent(self, e):
        if self._drag is not None:
            self._drag = None
            self.moved.emit(self.x(), self.y())

    # ---- slots driven by the controller
    def set_status(self, state: str, text: str):
        self.dot.set_state(state)
        self.status.setText(text)

    def set_listening(self, on: bool):
        self.mic.setProperty("active", "true" if on else "false")
        self.mic.style().unpolish(self.mic)
        self.mic.style().polish(self.mic)
        if not on:
            self.dot.set_level(0)

    def set_level(self, level: float):
        self.dot.set_level(level)

    def set_heard(self, text: str):
        self.heard.setText(f"“{text}”")
        self.heard.setVisible(bool(text))
        self.adjustSize()

    def add_log(self, kind: str, text: str):
        prefix = {"action": "▸ ", "model": "· ", "reply": "◆ ", "error": "! ", "info": "  ", "user": "» ",
                  "timing": "    ⏱ ", "queued": "+ ", "usage": "    $ "}.get(kind, "  ")
        self.log_view.appendPlainText(prefix + text)
        sb = self.log_view.verticalScrollBar()
        sb.setValue(sb.maximum())

    def update_hotkey_labels(self, cfg: dict):
        hk = cfg["hotkeys"]
        self.mic.setToolTip(f"Microphone on/off ({pretty_hotkey(hk['talk'])})")
        self.stop_btn.setToolTip(f"Stop the current task and clear the queue ({pretty_hotkey(hk['stop'])})")
        self.min_btn.setToolTip(f"Hide this panel ({pretty_hotkey(hk['toggle_overlay'])})")
        self.input.setPlaceholderText(f"Type a request, or press {pretty_hotkey(hk['talk'])} to turn the mic on")

    def toggle_visible(self):
        self._agent_hidden = False
        self.user_hidden = not self.user_hidden
        self.setVisible(not self.user_hidden)



ORB_COLORS = {"off": "#6b7280", "listening": "#22c55e", "working": "#3b82f6"}
ORB_LABELS = {"off": "Off", "listening": "Listening", "working": "Working"}
WORKING_STATES = {"transcribing", "thinking", "acting", "speaking"}


class Orb(QWidget):
    """A small pill at the top of the screen: a glowing dot plus "Listening", "Working" or "Off"."""
    clicked = Signal()
    menu_requested = Signal(QPoint)
    moved = Signal(int, int)

    W, H = 124, 30
    SIZE = 30  # kept for callers that size things off the orb

    def __init__(self, cfg: dict):
        super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool)
        self.cfg = cfg
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setFixedSize(self.W, self.H)
        self.setWindowTitle("Nova")
        self.setCursor(Qt.PointingHandCursor)
        self.mode = "off"            # what's shown
        self._want = "off"           # what the latest status asks for
        self.label = ORB_LABELS["off"]
        self.error = False
        self.listening = False
        self.level = 0.0
        self._smooth = 0.0
        self._glow = 0.0             # eased glow strength, so changes fade instead of flash
        self._t0 = time.time()
        self._press: QPoint | None = None
        self._dragging = False
        self._hwnd = 0
        self._agent_hidden = False
        self.user_hidden = False
        self.capture_excluded = False
        # Going back to "Listening" waits a moment, so brief gaps between steps don't flicker.
        self._settle = QTimer(self)
        self._settle.setSingleShot(True)
        self._settle.timeout.connect(self._apply_want)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.update)
        self.timer.start(50)

    @property
    def hwnd(self) -> int:
        if not self._hwnd:
            self._hwnd = int(self.winId())
        return self._hwnd

    def place(self):
        o = self.cfg["overlay"]
        geo = QGuiApplication.primaryScreen().availableGeometry()
        if o.get("orb_x") is not None and o.get("orb_y") is not None:
            x, y = int(o["orb_x"]), int(o["orb_y"])
            # keep it on screen if the saved spot came from the older, smaller orb or another monitor
            x = max(geo.left(), min(x, geo.right() - self.width()))
            y = max(geo.top(), min(y, geo.bottom() - self.height()))
            self.move(x, y)
            return
        self.move(geo.center().x() - self.width() // 2, geo.top() + 4)

    def showEvent(self, e):
        super().showEvent(e)
        QTimer.singleShot(0, self._apply_win_styles)

    def _apply_win_styles(self):
        winutil.set_no_activate(self.hwnd, True)
        if self.cfg["overlay"].get("exclude_from_capture", True):
            self.capture_excluded = winutil.exclude_from_capture(self.hwnd)

    def physical_rect(self):
        return None if (self.user_hidden or not self.isVisible()) else winutil.window_rect(self.hwnd)

    def hide_for_agent(self):
        if self.isVisible():
            self._agent_hidden = True
            self.hide()

    def show_after_agent(self):
        if self._agent_hidden:
            self._agent_hidden = False
            if not self.user_hidden:
                self.show()

    # ---- state from the controller
    @staticmethod
    def mode_for(state: str, listening: bool) -> str:
        if state in WORKING_STATES:
            return "working"
        if state in ("listening", "hearing"):
            return "listening"
        return "listening" if listening else "off"

    def set_status(self, state: str, text: str):
        self.setToolTip(text)
        if state == "error":
            self.error = True
            self.label = "Error"
            return
        self.error = False
        self._want = self.mode_for(state, self.listening)
        if self._want == "working":
            self._settle.stop()
            self._apply_want()
        elif self.mode == "working":
            if not self._settle.isActive():
                self._settle.start(900)
        else:
            self._apply_want()

    def _apply_want(self):
        self.mode = self._want
        if not self.error:
            self.label = ORB_LABELS[self.mode]

    def set_listening(self, on: bool):
        self.listening = on
        if not on:
            self.level = 0.0
        if self.mode != "working":
            self._want = "listening" if on else "off"
            self._apply_want()

    def set_level(self, level: float):
        self.level = level

    # ---- drawing
    def _target_glow(self) -> float:
        if self.mode == "off":
            return 0.0
        if self.mode == "listening":
            return 0.45 + 0.4 * min(1.0, self._smooth * 1.5)   # brightens gently while you talk
        t = time.time() - self._t0
        return 0.5 + 0.25 * math.sin(t * 2 * math.pi / 2.4)    # slow breathe while working

    def paintEvent(self, _):
        self._smooth = 0.85 * self._smooth + 0.15 * self.level
        self._glow += (self._target_glow() - self._glow) * 0.2
        color = QColor(ORB_COLORS[self.mode])
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        # pill
        p.setPen(QPen(QColor(255, 255, 255, 45), 1))
        p.setBrush(QColor(18, 20, 26, 225))
        p.drawRoundedRect(0.5, 0.5, self.W - 1, self.H - 1, self.H / 2, self.H / 2)
        # dot with a soft halo
        c = QPointF(self.H / 2, self.H / 2)
        if self._glow > 0.02:
            g = QRadialGradient(c, 13)
            for stop, k in ((0.0, 0.9), (0.45, 0.45), (1.0, 0.0)):
                q = QColor(color)
                q.setAlphaF(max(0.0, min(1.0, k * self._glow)))
                g.setColorAt(stop, q)
            p.setPen(Qt.NoPen)
            p.setBrush(g)
            p.drawEllipse(c, 13, 13)
        core = QColor(color)
        if self.mode == "off":
            core.setAlpha(170)
        p.setPen(Qt.NoPen)
        p.setBrush(core)
        p.drawEllipse(c, 5.5, 5.5)
        # label
        p.setPen(QColor("#fca5a5") if self.error else QColor(235, 238, 245, 235 if self.mode != "off" else 170))
        f = p.font()
        f.setFamily("Segoe UI")
        f.setPointSizeF(9.5)
        f.setWeight(QFont.DemiBold)
        p.setFont(f)
        p.drawText(QRectF(self.H - 2, 0, self.W - self.H - 6, self.H), Qt.AlignVCenter | Qt.AlignLeft, self.label)

    # ---- mouse: click opens the panel, right-click shows a menu, drag moves it
    def mousePressEvent(self, e):
        if e.button() == Qt.RightButton:
            self.menu_requested.emit(e.globalPosition().toPoint())
            return
        if e.button() == Qt.LeftButton:
            self._press = e.globalPosition().toPoint()
            self._origin = self.pos()
            self._dragging = False

    def mouseMoveEvent(self, e):
        if self._press is not None and e.buttons() & Qt.LeftButton:
            d = e.globalPosition().toPoint() - self._press
            if self._dragging or d.manhattanLength() > 4:
                self._dragging = True
                self.move(self._origin + d)

    def mouseReleaseEvent(self, e):
        if e.button() != Qt.LeftButton or self._press is None:
            return
        self._press = None
        if self._dragging:
            self._dragging = False
            self.moved.emit(self.x(), self.y())
        else:
            self.clicked.emit()


def orb_menu(parent_cb: dict, listening: bool, pos: QPoint, hotkeys: dict):
    """Right-click menu for the orb. parent_cb maps action names to callables."""
    m = QMenu()
    m.setStyleSheet("QMenu { font-family: 'Segoe UI'; font-size: 10pt; }")
    m.addAction("Show panel", parent_cb["panel"])
    m.addAction(("Turn mic off" if listening else "Turn mic on") + f"\t{pretty_hotkey(hotkeys['talk'])}",
                parent_cb["listen"])
    m.addAction(f"Stop task\t{pretty_hotkey(hotkeys['stop'])}", parent_cb["stop"])
    m.addAction("New conversation", parent_cb["new"])
    m.addSeparator()
    m.addAction("Settings…", parent_cb["settings"])
    m.addAction("Quit", parent_cb["quit"])
    m.exec(pos)


class SettingsDialog(QDialog):
    def __init__(self, cfg: dict, parent=None, welcome: bool = False):
        super().__init__(parent, Qt.WindowStaysOnTopHint | Qt.Dialog)
        from . import __version__
        self.setWindowTitle("Welcome to Nova" if welcome else f"Nova {__version__} settings")
        self.cfg = cfg
        outer = QVBoxLayout(self)
        f = QFormLayout()
        if welcome:
            hi = QLabel(
                "<b>Welcome to Nova.</b> One step before you start: paste your Anthropic API key below "
                "(get one at <a href='https://console.anthropic.com/'>console.anthropic.com</a>) and click Save."
                "<br><br>Prefer to run fully offline? Set <b>Backend</b> to <i>ollama</i> instead."
                f"<br><br>After that, press <b>{pretty_hotkey(cfg['hotkeys']['talk'])}</b> to turn the mic on and just talk. The pill at the top of your screen "
                "shows when Nova is listening or working. Right-click it any time for this window.")
            hi.setWordWrap(True)
            hi.setOpenExternalLinks(True)
            hi.setFixedWidth(500)
            hi.setStyleSheet("background: #eef6ff; border: 1px solid #bcd8ff; border-radius: 6px; padding: 10px;")
            outer.addWidget(hi)
        outer.addLayout(f)

        self.backend = QComboBox()
        self.backend.addItems(["claude", "ollama"])
        self.backend.setCurrentText(cfg["backend"])
        f.addRow("Backend", self.backend)

        self.routing = QComboBox()
        self.routing.addItem("Automatic: Haiku first, main model when needed (cheapest)", "step_up")
        self.routing.addItem("Always use the main model", "fixed")
        self.routing.setCurrentIndex(0 if cfg["claude"].get("routing", "step_up") == "step_up" else 1)
        self.routing.setToolTip("Automatic tries each request on Claude Haiku (about 20x cheaper) and hands it to "
                                "the main model if Haiku gets stuck. Say \"use Sonnet\" or \"use Haiku\" "
                                "in a request to choose for that request.")
        f.addRow("Model choice", self.routing)

        self.claude_model = QComboBox()
        self.claude_model.setEditable(True)
        self.claude_model.addItems(["claude-sonnet-5-5", "claude-opus-5-5", "claude-haiku-5-5"])
        self.claude_model.setCurrentText(cfg["claude"]["model"])
        f.addRow("Main Claude model", self.claude_model)

        self.speed = QComboBox()
        self.speed.addItems(["fast", "balanced", "thorough"])
        self.speed.setCurrentText(cfg["claude"].get("speed", "balanced"))
        self.speed.setToolTip("fast = lowest effort (quickest, may slip on harder tasks); "
                              "thorough = the model's full default thinking (slowest)")
        f.addRow("Claude speed", self.speed)

        self.api_key = QLineEdit(cfg["claude"].get("api_key", ""))
        self.api_key.setEchoMode(QLineEdit.Password)
        self.api_key.setPlaceholderText("Empty = use ANTHROPIC_API_KEY environment variable")
        f.addRow("Anthropic API key", self.api_key)

        today, month = UsageMeter(LOG_DIR / "usage.json").totals()
        spend = QLabel(f"Today {fmt_cost(today)} · this month {fmt_cost(month)} (estimate; "
                       "<a href='https://console.anthropic.com/'>Console</a> has the real bill)")
        spend.setOpenExternalLinks(True)
        f.addRow("Claude API spend", spend)

        self.ollama_host = QLineEdit(cfg["ollama"]["host"])
        f.addRow("Ollama host", self.ollama_host)
        self.ollama_model = QComboBox()
        self.ollama_model.setEditable(True)
        self.ollama_model.addItems(["qwen2.5vl:7b", "qwen2.5vl:32b", "llama3.2-vision"])
        self.ollama_model.setCurrentText(cfg["ollama"]["model"])
        f.addRow("Ollama vision model", self.ollama_model)
        self.grid = QCheckBox("Draw coordinate grid on screenshots (helps local models aim)")
        self.grid.setChecked(bool(cfg["ollama"].get("draw_grid", True)))
        f.addRow("", self.grid)

        self.whisper = QComboBox()
        self.whisper.setEditable(True)
        self.whisper.addItems(["base.en", "small.en", "distil-small.en", "tiny.en", "medium.en", "large-v3"])
        self.whisper.setCurrentText(cfg["voice"]["whisper_model"])
        f.addRow("Whisper model", self.whisper)
        self.device = QComboBox()
        self.device.addItems(["cpu", "cuda"])
        self.device.setCurrentText(cfg["voice"]["device"])
        f.addRow("Whisper device", self.device)

        self.listen_start = QCheckBox("Start listening when the app opens")
        self.listen_start.setChecked(bool(cfg["voice"].get("listen_on_start", False)))
        f.addRow("", self.listen_start)
        self.barge = QCheckBox("Let me talk over Nova to interrupt it (use headphones)")
        self.barge.setToolTip("Off: the mic pauses while Nova speaks, so it never hears itself. "
                              "On: the mic stays live, which only works well with headphones.")
        self.barge.setChecked(bool(cfg["voice"].get("barge_in", False)))
        f.addRow("", self.barge)
        self.wake = QLineEdit(cfg["voice"].get("wake_word", ""))
        self.wake.setPlaceholderText("Empty = everything you say is a request")
        f.addRow("Wake word (optional)", self.wake)
        self.silence = QDoubleSpinBox()
        self.silence.setRange(0.4, 3.0)
        self.silence.setSingleStep(0.1)
        self.silence.setValue(float(cfg["voice"].get("silence_seconds", 0.8)))
        self.silence.setSuffix(" s")
        f.addRow("Pause that ends a request", self.silence)

        self.tts = QCheckBox("Speak replies aloud")
        self.tts.setChecked(bool(cfg["voice"]["tts_enabled"]))
        f.addRow("", self.tts)
        self.engine = QComboBox()
        self.engine.addItems(["natural", "windows"])
        self.engine.setCurrentText(cfg["voice"].get("tts_engine", "natural"))
        self.engine.setToolTip("natural = Microsoft neural voices (needs internet); windows = built-in offline voices")
        f.addRow("Voice engine", self.engine)
        self.natural_voice = QComboBox()
        self.natural_voice.setEditable(True)
        self.natural_voice.addItems(NATURAL_VOICES)
        self.natural_voice.setCurrentText(cfg["voice"].get("natural_voice", NATURAL_VOICES[0]))
        f.addRow("Natural voice", self.natural_voice)

        self.rate = QSpinBox()
        self.rate.setRange(-10, 10)
        self.rate.setValue(int(cfg["voice"]["tts_rate"]))
        f.addRow("Speech rate", self.rate)
        self.voice_hint = QLineEdit(cfg["voice"].get("tts_voice", ""))
        self.voice_hint.setPlaceholderText("e.g. Zira, David, Aria (empty = default)")
        f.addRow("Windows voice", self.voice_hint)

        self.steps = QSpinBox()
        self.steps.setRange(5, 300)
        self.steps.setValue(int(cfg["agent"]["max_steps"]))
        f.addRow("Max steps per request", self.steps)

        note = QLabel("Hotkeys and other options live in config.json. Changes apply immediately.")
        note.setStyleSheet("color: gray;")
        f.addRow(note)
        if welcome:
            self.api_key.setPlaceholderText("Paste your API key here (it starts with sk-ant-)")
            self.api_key.setFocus()
        btns = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        btns.accepted.connect(self.accept)
        btns.rejected.connect(self.reject)
        f.addRow(btns)

    def apply(self) -> dict:
        c = self.cfg
        c["backend"] = self.backend.currentText()
        c["claude"]["model"] = self.claude_model.currentText().strip()
        c["claude"]["routing"] = self.routing.currentData()
        c["claude"]["api_key"] = self.api_key.text().strip()
        c["claude"]["speed"] = self.speed.currentText()
        c["ollama"]["host"] = self.ollama_host.text().strip()
        c["ollama"]["model"] = self.ollama_model.currentText().strip()
        c["ollama"]["draw_grid"] = self.grid.isChecked()
        c["voice"]["whisper_model"] = self.whisper.currentText().strip()
        c["voice"]["device"] = self.device.currentText()
        c["voice"]["compute_type"] = "float16" if c["voice"]["device"] == "cuda" else "int8"
        c["voice"]["listen_on_start"] = self.listen_start.isChecked()
        c["voice"]["wake_word"] = self.wake.text().strip()
        c["voice"]["barge_in"] = self.barge.isChecked()
        c["voice"]["silence_seconds"] = round(self.silence.value(), 2)
        c["voice"]["tts_enabled"] = self.tts.isChecked()
        c["voice"]["tts_rate"] = self.rate.value()
        c["voice"]["tts_engine"] = self.engine.currentText()
        c["voice"]["natural_voice"] = self.natural_voice.currentText().strip()
        c["voice"]["tts_voice"] = self.voice_hint.text().strip()
        c["agent"]["max_steps"] = self.steps.value()
        return c
