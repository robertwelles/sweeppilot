"""SweepPilot main window."""
from __future__ import annotations

import csv
import json
import logging
import os
import shutil
import sys
import time
from dataclasses import asdict
from pathlib import Path

import pyqtgraph as pg
from PySide6.QtCore import QEvent, QObject, Qt, QThread, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices, QFont, QGuiApplication, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView, QAbstractSpinBox, QApplication, QCheckBox, QComboBox,
    QDialog, QDialogButtonBox, QDoubleSpinBox, QFileDialog, QFormLayout, QFrame,
    QGroupBox, QHBoxLayout, QHeaderView, QLabel, QLineEdit,
    QMainWindow, QMessageBox, QPlainTextEdit, QProgressBar, QPushButton,
    QSpinBox, QSplitter, QTableWidget, QTableWidgetItem, QTabWidget, QTextEdit,
    QVBoxLayout, QWidget,
)

from . import __version__
from .calibrate import STANDARDS, GuidedCal
from .engine import Engine, SweepResult, db, rms_diff_db, same_raw, save_touchstone, unique_backup
from .measure import Readings, check_limit, parse_limits, readings, verdict
from .plan import Plan, Step, numbered_plan, parse_plan, speakable
from .report import LOG_FILE, REPORT_FILE, SESSION_FILE, write_report
from .speech import Speaker
from .voice import VoiceListener, ensure_model, model_dir

logger = logging.getLogger(__name__)

HOME = Path.home()
DEFAULTS = {
    "start_ghz": 0.05,
    "stop_ghz": 0.9,
    "points": 201,
    "segments": 1,
    "averages": 1,
    "discard": 0,
    "offset_delay_ps": 0.0,
    "cal_file": "",
    "out_dir": str(HOME / "Documents" / "SweepPilot"),
    "format": "s2p",
    "settle_s": 1.5,
    "quick_prefix": "sweep",
    "voice": True,
    "speak": True,
    "speak_rate": 1,
    "voice_conf": 0.7,
    "auto_connect": True,
    "last_port": "",
    "show_images": True,
}
LOG_COLUMNS = ["time", "step", "file", "what_to_do", "group", "redo", "start_hz", "stop_hz",
               "points", "segments", "averages", "discard", "calibration", "device", "sweep_s",
               "change_vs_prev_db", "replaced_copy", "limits", "verdict", "readings"]

APP_ROOT = Path(__file__).resolve().parent.parent
IMAGE_EXTS = (".png", ".jpg", ".jpeg")


def image_dirs(out_dir: Path) -> list[Path]:
    """Where bench pictures are looked for: <SweepPilot>/bench_images and <data folder>/bench_images."""
    return [APP_ROOT / "bench_images", out_dir / "bench_images"]


def find_step_image(name: str, dirs: list[Path]) -> Path | None:
    """Picture named after the step's file (e.g. dut1s45.png), searched in every sub-folder."""
    want = {name.lower() + e for e in IMAGE_EXTS}
    hits = []
    for d in dirs:
        if not d.is_dir():
            continue
        for root, _dirs, files in os.walk(d):
            for f in files:
                if f.lower() in want:
                    p = Path(root) / f
                    hits.append((p.stat().st_mtime, p))
    return max(hits)[1] if hits else None  # newest wins if two runs share a name


class BenchImagePanel(QWidget):
    """Bench picture for the current step, shown inside the main window above the plots."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 4, 0, 0)
        self.title = QLabel("")
        self.title.setStyleSheet("font-size:13px; color:#9ca3af")
        self.pic = QLabel("")
        self.pic.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.pic.setMinimumSize(200, 120)
        self.pic.setStyleSheet("background:white")
        v.addWidget(self.title)
        v.addWidget(self.pic, 1)
        self._pix: QPixmap | None = None
        self.path: Path | None = None

    def show_image(self, name: str, path: Path | None) -> None:
        self.path = path
        if path is None:
            self._pix = None
            self.title.setText(f"{name}: no bench picture")
            self.pic.setPixmap(QPixmap())
            self.pic.setText("No picture for this step")
            return
        self._pix = QPixmap(str(path))
        self.title.setText(f"{name}   ({path.parent.name}/{path.name})")
        self.pic.setText("")
        self._rescale()

    def _rescale(self) -> None:
        if self._pix and not self._pix.isNull():
            self.pic.setPixmap(self._pix.scaled(self.pic.size(), Qt.AspectRatioMode.KeepAspectRatio,
                                                Qt.TransformationMode.SmoothTransformation))

    def resizeEvent(self, ev) -> None:  # noqa: N802
        super().resizeEvent(ev)
        self._rescale()


VERDICT_TEXT = {"pass": "PASS", "fail": "FAIL", "unchecked": "NOT CHECKED"}
STATUS_COLORS = {"done": "#1f9d55", "skipped": "#b7791f", "failed": "#c53030",
                 "pending": "#4a5568"}


def config_dir() -> Path:
    """%APPDATA%\\SweepPilot on Windows, ~/.local/share/SweepPilot elsewhere."""
    if sys.platform == "win32" and os.environ.get("APPDATA"):
        p = Path(os.environ["APPDATA"]) / "SweepPilot"
    else:
        p = Path(os.environ.get("XDG_DATA_HOME") or (Path.home() / ".local" / "share")) / "SweepPilot"
    p.mkdir(parents=True, exist_ok=True)
    return p


def load_settings() -> dict:
    s = dict(DEFAULTS)
    f = config_dir() / "settings.json"
    if f.exists():
        try:
            s.update(json.loads(f.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            pass
    return s


def save_settings(s: dict) -> None:
    try:
        (config_dir() / "settings.json").write_text(json.dumps(s, indent=2), encoding="utf-8")
    except OSError:
        logger.exception("settings")


def is_text_input(w) -> bool:
    # spin boxes are numeric, so Space / R / S / B still work while one has focus
    if isinstance(w, QAbstractSpinBox):
        return False
    return isinstance(w, (QLineEdit, QPlainTextEdit, QTextEdit)) or (
        isinstance(w, QComboBox) and w.isEditable())


# ------------------------------------------------------------------ dialogs
class PlanDialog(QDialog):
    """Paste a procedure (or make a numbered series) and preview the sweeps."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Load test plan")
        self.resize(980, 680)
        self.plan: Plan | None = None
        lay = QVBoxLayout(self)
        self.tabs = QTabWidget()
        lay.addWidget(self.tabs)

        # paste tab
        w = QWidget()
        v = QVBoxLayout(w)
        v.addWidget(QLabel(
            "Paste the test procedure (any markdown procedure is fine: every table with a "
            "File / Save as column becomes sweeps). Or one file name per line, optionally "
            "followed by what to do."))
        self.text = QPlainTextEdit()
        self.text.setPlaceholderText(
            "| # | What to do | Turntable | Save as |\n|---|---|---|---|\n"
            "| 1 | Pocket empty | 0° | calempty |\n| 2 | Seat CAL-0 | 0° | cal0s0 |")
        self.text.setFont(QFont("Consolas", 10))
        v.addWidget(self.text, 3)
        hb = QHBoxLayout()
        b_paste = QPushButton("Paste from clipboard")
        b_paste.clicked.connect(lambda: (self.text.setPlainText(QGuiApplication.clipboard().text()),
                                         self.reparse()))
        b_file = QPushButton("Open .md / .txt file…")
        b_file.clicked.connect(self.open_file)
        hb.addWidget(b_paste)
        hb.addWidget(b_file)
        hb.addStretch()
        v.addLayout(hb)
        self.text.textChanged.connect(self.reparse)
        self.tabs.addTab(w, "Paste procedure")

        # numbered tab
        w2 = QWidget()
        f = QFormLayout(w2)
        self.n_prefix = QLineEdit("test")
        self.n_count = QSpinBox()
        self.n_count.setRange(1, 10000)
        self.n_count.setValue(100)
        self.n_start = QSpinBox()
        self.n_start.setRange(0, 100000)
        self.n_start.setValue(1)
        self.n_pad = QSpinBox()
        self.n_pad.setRange(1, 6)
        self.n_pad.setValue(3)
        self.n_desc = QLineEdit("")
        for wd in (self.n_prefix, self.n_count, self.n_start, self.n_pad, self.n_desc):
            (wd.textChanged if isinstance(wd, QLineEdit) else wd.valueChanged).connect(self.reparse)
        f.addRow("Name prefix", self.n_prefix)
        f.addRow("Number of sweeps", self.n_count)
        f.addRow("First number", self.n_start)
        f.addRow("Digits", self.n_pad)
        f.addRow("What to do (spoken each step)", self.n_desc)
        self.tabs.addTab(w2, "Numbered series")
        self.tabs.currentChanged.connect(self.reparse)

        self.preview = QTableWidget(0, 4)
        self.preview.setHorizontalHeaderLabels(["#", "File", "What to do", "Group"])
        self.preview.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self.preview.verticalHeader().hide()
        self.preview.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        lay.addWidget(self.preview, 3)
        self.info = QLabel("")
        self.info.setWordWrap(True)
        lay.addWidget(self.info)
        self.add_mentioned = QCheckBox("")
        self.add_mentioned.hide()
        self.add_mentioned.toggled.connect(self.reparse)
        lay.addWidget(self.add_mentioned)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        bb.button(QDialogButtonBox.StandardButton.Ok).setText("Use this plan")
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)
        self._mentioned: list[str] = []

    def open_file(self) -> None:
        fn, _ = QFileDialog.getOpenFileName(self, "Open procedure", "", "Text (*.md *.txt);;All files (*)")
        if fn:
            self.text.setPlainText(Path(fn).read_text(encoding="utf-8", errors="replace"))

    def reparse(self) -> None:
        if self.tabs.currentIndex() == 0:
            p = parse_plan(self.text.toPlainText())
            self._mentioned = p.mentioned
            if p.mentioned:
                self.add_mentioned.setText(
                    "Also add these names mentioned outside the tables, at the end: "
                    + ", ".join(p.mentioned))
                self.add_mentioned.show()
                if self.add_mentioned.isChecked():
                    p.steps += [Step(name=n, description="(mentioned in the text; check the procedure)",
                                     group="Mentioned outside tables") for n in p.mentioned]
            else:
                self.add_mentioned.hide()
        else:
            p = numbered_plan(self.n_prefix.text().strip() or "sweep", self.n_count.value(),
                              self.n_start.value(), self.n_pad.value(), self.n_desc.text())
            self.add_mentioned.hide()
        self.plan = p
        self.preview.setRowCount(len(p.steps))
        for r, st in enumerate(p.steps):
            for c, val in enumerate((str(r + 1), st.name, st.description, st.group)):
                self.preview.setItem(r, c, QTableWidgetItem(val))
        msg = f"{len(p.steps)} sweeps."
        if p.warnings:
            msg += "  ⚠ " + "  ⚠ ".join(p.warnings)
        self.info.setText(msg)


# ------------------------------------------------------------- main window
class ModelLoader(QThread):
    progress = Signal(float)
    done = Signal(str, str)  # path, error

    def __init__(self, base: Path) -> None:
        super().__init__()
        self.base = base

    def run(self) -> None:
        try:
            p = ensure_model(self.base, self.progress.emit)
            self.done.emit(str(p), "")
        except Exception as exc:  # noqa: BLE001
            self.done.emit("", str(exc))


class MainWindow(QMainWindow):
    def __init__(self, demo: bool = False) -> None:
        super().__init__()
        self.demo = demo
        self.setWindowTitle(f"SweepPilot {__version__}  —  "
                            + ("DEMO, simulated VNA" if demo else "NanoVNA-Saver engine"))
        self.resize(1500, 950)
        self.s = load_settings()
        if demo:  # own folder, and nothing is written back to the real settings
            self.s.update(out_dir=str(HOME / "Documents" / "SweepPilot demo"), cal_file="",
                          start_ghz=0.05, stop_ghz=0.9)
        self.engine = Engine()
        self.speaker = Speaker()
        self.speaker.enabled = bool(self.s["speak"])
        self.speaker.rate = int(self.s["speak_rate"])
        self.voice: VoiceListener | None = None
        self.model_loader: ModelLoader | None = None

        self.steps: list[Step] = []
        self.cur = 0
        self.last_done: int | None = None
        self.prev_res: SweepResult | None = None  # last saved sweep
        self.last_raw: SweepResult | None = None  # last sweep of any kind, for the stale check
        self.last_readings: Readings | None = None
        self.last_limits: list = []
        self.cal: GuidedCal | None = None
        self.target: tuple[str, int | None, bool] | None = None  # (name, idx, redo)
        self.retry = 0
        self._countdown = QTimer(self)
        self._countdown.setSingleShot(True)
        self._countdown.timeout.connect(self._start_engine)
        self._refreshing_table = False

        self._build_ui()
        self.engine.progress.connect(lambda p: self.progress.setValue(int(p)))
        self.engine.sweep_done.connect(self.on_sweep_done)
        self.engine.sweep_failed.connect(self.on_sweep_failed)
        self.engine.connected.connect(self.on_connected)
        self.engine.disconnected.connect(self.on_disconnected)
        QApplication.instance().installEventFilter(self)
        QTimer.singleShot(200, self.startup)

    # ------------------------------------------------------------------ UI
    def _build_ui(self) -> None:
        root = QWidget()
        root.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self.setCentralWidget(root)
        outer = QVBoxLayout(root)

        # top bar: device
        top = QHBoxLayout()
        self.port = QComboBox()
        self.port.setEditable(True)
        self.port.setMinimumWidth(260)
        self.port.setToolTip("Detected VNAs. You can also type a port, e.g. COM8.")
        b_scan = QPushButton("Rescan")
        b_scan.clicked.connect(self.scan_ports)
        self.b_connect = QPushButton("Connect")
        self.b_connect.clicked.connect(self.toggle_connect)
        self.dev_label = QLabel("Not connected")
        self.dev_label.setStyleSheet("color:#c53030; font-weight:bold")
        top.addWidget(QLabel("VNA:"))
        top.addWidget(self.port)
        top.addWidget(b_scan)
        top.addWidget(self.b_connect)
        top.addWidget(self.dev_label, 1)
        self.b_voice = QPushButton("🎤 Voice: off")
        self.b_voice.setCheckable(True)
        self.b_voice.clicked.connect(self.toggle_voice)
        self.mic = QProgressBar()
        self.mic.setRange(0, 100)
        self.mic.setFixedWidth(80)
        self.mic.setTextVisible(False)
        self.cb_speak = QCheckBox("Spoken prompts")
        self.cb_speak.setChecked(bool(self.s["speak"]))
        self.cb_speak.toggled.connect(self._speak_toggled)
        top.addWidget(self.b_voice)
        top.addWidget(self.mic)
        top.addWidget(self.cb_speak)
        outer.addLayout(top)

        split = QSplitter(Qt.Orientation.Horizontal)
        outer.addWidget(split, 1)

        # left: settings
        left = QWidget()
        lv = QVBoxLayout(left)
        g = QGroupBox("Sweep (same as NanoVNA-Saver)")
        f = QFormLayout(g)
        self.start = QDoubleSpinBox()
        self.stop = QDoubleSpinBox()
        for sp in (self.start, self.stop):
            sp.setDecimals(6)
            sp.setRange(0.00005, 6.3)
            sp.setSuffix(" GHz")
            sp.setSingleStep(0.1)
        self.start.setValue(self.s["start_ghz"])
        self.stop.setValue(self.s["stop_ghz"])
        self.points = QComboBox()
        self._fill_points(self.engine.valid_points(), self.s["points"])
        self.segments = QSpinBox()
        self.segments.setRange(1, 100)
        self.segments.setValue(self.s["segments"])
        self.averages = QSpinBox()
        self.averages.setRange(1, 100)
        self.averages.setValue(self.s["averages"])
        self.discard = QSpinBox()
        self.discard.setRange(0, 99)
        self.discard.setValue(self.s["discard"])
        self.offset = QDoubleSpinBox()
        self.offset.setRange(-100000, 100000)
        self.offset.setSuffix(" ps")
        self.offset.setValue(self.s["offset_delay_ps"])
        self.step_label = QLabel("")
        f.addRow("Start", self.start)
        f.addRow("Stop", self.stop)
        f.addRow("Points / segment", self.points)
        f.addRow("Segments", self.segments)
        f.addRow("Averages", self.averages)
        f.addRow("Discard outliers", self.discard)
        f.addRow("Offset delay", self.offset)
        f.addRow("", self.step_label)
        for w in (self.start, self.stop, self.segments, self.averages, self.discard, self.offset):
            w.valueChanged.connect(self._settings_changed)
        self.points.currentIndexChanged.connect(self._settings_changed)
        lv.addWidget(g)

        g2 = QGroupBox("Calibration")
        v2 = QVBoxLayout(g2)
        self.cal_label = QLabel("No calibration (raw data)")
        self.cal_label.setWordWrap(True)
        hb = QHBoxLayout()
        b_cal = QPushButton("Load .cal…")
        b_cal.clicked.connect(self.pick_cal)
        self.b_guided = QPushButton("Calibrate…")
        self.b_guided.setToolTip("Measure short, open, load (and through) step by step with the "
                                 "current sweep settings")
        self.b_guided.clicked.connect(self.start_calibration)
        b_nocal = QPushButton("Clear")
        b_nocal.clicked.connect(self.clear_cal)
        hb.addWidget(self.b_guided)
        hb.addWidget(b_cal)
        hb.addWidget(b_nocal)
        v2.addWidget(self.cal_label)
        v2.addLayout(hb)
        self.cal_warn = QLabel("")
        self.cal_warn.setWordWrap(True)
        self.cal_warn.setStyleSheet("color:#c53030; font-weight:bold")
        v2.addWidget(self.cal_warn)
        lv.addWidget(g2)

        g3 = QGroupBox("Saving")
        f3 = QFormLayout(g3)
        self.out_dir = QLineEdit(self.s["out_dir"])
        self.out_dir.editingFinished.connect(self._settings_changed)
        b_out = QPushButton("…")
        b_out.setFixedWidth(30)
        b_out.clicked.connect(self.pick_out)
        h3 = QHBoxLayout()
        h3.addWidget(self.out_dir)
        h3.addWidget(b_out)
        b_open = QPushButton("Open folder")
        b_open.clicked.connect(lambda: self._open_path(self.out_path()))
        self.fmt = QComboBox()
        self.fmt.addItems(["s2p", "s1p"])
        self.fmt.setCurrentText(self.s["format"])
        self.fmt.currentIndexChanged.connect(self._settings_changed)
        self.settle = QDoubleSpinBox()
        self.settle.setRange(0, 30)
        self.settle.setSingleStep(0.5)
        self.settle.setSuffix(" s")
        self.settle.setValue(self.s["settle_s"])
        self.settle.setToolTip("Wait this long after the command before sweeping, so you can step back.")
        self.settle.valueChanged.connect(self._settings_changed)
        self.quick = QLineEdit(self.s["quick_prefix"])
        self.quick.setToolTip("With no plan loaded, sweeps save as <prefix>001, <prefix>002, …")
        self.quick.editingFinished.connect(self._settings_changed)
        f3.addRow("Folder", h3)
        f3.addRow("", b_open)
        f3.addRow("Format", self.fmt)
        f3.addRow("Step-back delay", self.settle)
        f3.addRow("No-plan prefix", self.quick)
        lv.addWidget(g3)

        g4 = QGroupBox("Voice commands")
        v4 = QVBoxLayout(g4)
        cmds = QLabel(
            "<b>“sweep”</b> / “run sweep” — sweep &amp; save this step<br>"
            "<b>“redo”</b> — sweep the last step again<br>"
            "<b>“skip”</b> · <b>“go back”</b> · <b>“repeat”</b> · <b>“status”</b><br>"
            "<b>“result”</b> — read out the last sweep<br>"
            "<b>“calibrate”</b> — guided calibration<br>"
            "<b>“stop”</b> — cancel a sweep<br>"
            "<b>“pause listening”</b> / “resume listening”<br>"
            "Keys: <b>Space</b> sweep · <b>R</b> redo · <b>S</b> skip · <b>B</b> back · <b>Esc</b> stop")
        cmds.setWordWrap(True)
        v4.addWidget(cmds)
        hconf = QHBoxLayout()
        hconf.addWidget(QLabel("Confidence needed"))
        self.conf = QDoubleSpinBox()
        self.conf.setRange(0.3, 1.0)
        self.conf.setSingleStep(0.05)
        self.conf.setValue(self.s["voice_conf"])
        self.conf.valueChanged.connect(self._settings_changed)
        hconf.addWidget(self.conf)
        v4.addLayout(hconf)
        self.heard = QLabel("")
        self.heard.setWordWrap(True)
        self.heard.setStyleSheet("color:#718096")
        v4.addWidget(self.heard)
        lv.addWidget(g4)
        lv.addStretch()
        split.addWidget(left)

        # centre: step card + plots
        centre = QWidget()
        cv = QVBoxLayout(centre)
        card = QFrame()
        card.setFocusPolicy(Qt.FocusPolicy.ClickFocus)  # click the card -> keys go to SweepPilot
        card.setFrameShape(QFrame.Shape.StyledPanel)
        card.setStyleSheet("QFrame{background:#111827;border-radius:10px} QLabel{color:#e5e7eb}")
        cg = QVBoxLayout(card)
        self.l_group = QLabel("")
        self.l_group.setStyleSheet("color:#9ca3af; font-size:13px")
        self.l_count = QLabel("No plan loaded")
        self.l_count.setStyleSheet("color:#9ca3af; font-size:15px; font-weight:bold")
        self.l_name = QLabel("—")
        self.l_name.setStyleSheet("color:#fbbf24; font-size:44px; font-weight:bold; font-family:Consolas")
        self.l_desc = QLabel("Load a plan, or just press SWEEP to save auto-numbered files.")
        self.l_desc.setWordWrap(True)
        self.l_desc.setStyleSheet("font-size:19px")
        self.l_note = QLabel("")
        self.l_note.setWordWrap(True)
        self.l_note.setStyleSheet("color:#9ca3af; font-size:13px")
        self.l_next = QLabel("")
        self.l_next.setWordWrap(True)
        self.l_next.setStyleSheet("color:#6b7280; font-size:14px")
        for w in (self.l_group, self.l_count, self.l_name, self.l_desc, self.l_note, self.l_next):
            cg.addWidget(w)
        cv.addWidget(card)

        self.b_sweep = QPushButton("SWEEP && SAVE   (Space / “sweep”)")
        self.b_sweep.setMinimumHeight(52)
        self.b_sweep.setStyleSheet(
            "QPushButton{background:#2563eb;color:white;font-size:24px;font-weight:bold;border-radius:10px}"
            "QPushButton:disabled{background:#94a3b8}")
        self.b_sweep.clicked.connect(lambda: self.command("sweep"))
        cv.addWidget(self.b_sweep)
        row = QHBoxLayout()
        for label, cmd in (("↻ Redo last (R)", "redo"), ("Skip (S)", "skip"),
                           ("◀ Back (B)", "back"), ("■ Stop (Esc)", "stop"),
                           ("🔊 Repeat", "repeat")):
            b = QPushButton(label)
            b.setMinimumHeight(36)
            b.clicked.connect(lambda _=False, c=cmd: self.command(c))
            row.addWidget(b)
        self.cb_images = QCheckBox("Show bench pictures")
        self.cb_images.setToolTip("Shows bench_images/<file name>.png for each step above the plots")
        self.cb_images.setChecked(bool(self.s.get("show_images", True)))
        self.cb_images.toggled.connect(self._images_toggled)
        row.addWidget(self.cb_images)
        cv.addLayout(row)
        self._bench_key = None
        for b in centre.findChildren(QPushButton):
            b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        cv.addWidget(self.progress)
        self.l_status = QLabel("")
        self.l_status.setWordWrap(True)
        self.l_status.setStyleSheet("font-size:15px")
        cv.addWidget(self.l_status)

        pg.setConfigOptions(antialias=True)
        plots = QHBoxLayout()
        self.p21 = pg.PlotWidget(title="|S21| (dB)")
        self.p11 = pg.PlotWidget(title="|S11| (dB)")
        for p in (self.p21, self.p11):
            p.showGrid(x=True, y=True, alpha=0.3)
            p.setLabel("bottom", "GHz")
            p.getAxis("bottom").enableAutoSIPrefix(False)  # no "GHz (x0.001)"
            p.addLegend(offset=(5, 5))
            plots.addWidget(p)
        self.c21_prev = self.p21.plot(pen=pg.mkPen("#6b7280", width=1), name="previous")
        self.c21 = self.p21.plot(pen=pg.mkPen("#f59e0b", width=2), name="this sweep")
        self.c11_prev = self.p11.plot(pen=pg.mkPen("#6b7280", width=1), name="previous")
        self.c11 = self.p11.plot(pen=pg.mkPen("#38bdf8", width=2), name="this sweep")
        self._limit_items: list = []
        plots_w = QWidget()
        plots_w.setLayout(plots)
        self.bench_win = BenchImagePanel()
        self.bench_win.hide()
        vsplit = self.vsplit = QSplitter(Qt.Orientation.Vertical)
        vsplit.addWidget(self.bench_win)
        vsplit.addWidget(plots_w)
        vsplit.setStretchFactor(0, 3)
        vsplit.setStretchFactor(1, 1)
        vsplit.setChildrenCollapsible(False)
        cv.addWidget(vsplit, 1)
        split.addWidget(centre)

        # right: plan
        right = QWidget()
        rv = QVBoxLayout(right)
        hb = QHBoxLayout()
        b_plan = QPushButton("📋 Load plan…")
        b_plan.setStyleSheet("font-weight:bold")
        b_plan.clicked.connect(self.load_plan_dialog)
        b_quick = QPushButton("Paste plan now")
        b_quick.setToolTip("Parse the clipboard straight into a plan")
        b_quick.clicked.connect(self.paste_plan_now)
        b_clear = QPushButton("Clear")
        b_clear.clicked.connect(self.clear_plan)
        hb.addWidget(b_plan)
        hb.addWidget(b_quick)
        hb.addWidget(b_clear)
        rv.addLayout(hb)
        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["#", "File", "What to do", "Status"])
        self.table.verticalHeader().hide()
        hh = self.table.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        hh.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.DoubleClicked)
        self.table.cellClicked.connect(self._row_clicked)
        self.table.itemChanged.connect(self._item_edited)
        rv.addWidget(self.table, 1)
        hb2 = QHBoxLayout()
        for label, fn in (("+ Insert", self.insert_step), ("Delete", self.delete_step),
                          ("▲", lambda: self.move_step(-1)), ("▼", lambda: self.move_step(1)),
                          ("Mark pending", self.mark_pending)):
            b = QPushButton(label)
            b.clicked.connect(fn)
            hb2.addWidget(b)
        rv.addLayout(hb2)
        b_report = QPushButton("Run report")
        b_report.setToolTip(f"Write {REPORT_FILE} (all steps, limits and plots) and open it")
        b_report.clicked.connect(self.open_report)
        rv.addWidget(b_report)
        self.l_summary = QLabel("")
        self.l_summary.setWordWrap(True)
        rv.addWidget(self.l_summary)
        split.addWidget(right)
        split.setSizes([250, 1150, 380])
        self.statusBar().showMessage("Ready")
        self._update_step_label()

    # --------------------------------------------------------------- start
    def startup(self) -> None:
        self.scan_ports()
        cal = self.s.get("cal_file")
        if cal and Path(cal).exists():
            self.load_cal(cal, quiet=True)
        if self.demo:
            self.engine.connect_demo()
        elif self.s["auto_connect"] and not self.engine.is_connected():
            found = [self.port.itemData(i) for i in range(self.port.count()) if self.port.itemData(i)]
            if len(found) == 1:
                self.connect_port()
        self._resume_session_prompt()
        self.refresh()
        self.table.setFocus()
        if self.s["voice"]:
            self.start_voice()

    def _resume_session_prompt(self) -> None:
        f = self.out_path() / SESSION_FILE
        if not f.exists():
            return
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
            steps = [Step(**st) for st in data["steps"]]
        except (OSError, ValueError, KeyError, TypeError):
            return
        pending = sum(st.status == "pending" for st in steps)
        if not steps or not pending:
            return
        r = QMessageBox.question(
            self, "Resume?",
            f"The folder has an unfinished plan: {len(steps) - pending} of {len(steps)} sweeps done, "
            f"next is '{steps[int(data.get('cur', 0)) if int(data.get('cur', 0)) < len(steps) else 0].name}'.\n\n"
            "Resume it?")
        if r == QMessageBox.StandardButton.Yes:
            self.steps = steps
            self.cur = min(int(data.get("cur", 0)), len(steps))
            self.last_done = data.get("last_done")
            self.refresh()

    # ------------------------------------------------------------ settings
    def _persist(self) -> None:
        if not self.demo:
            save_settings(self.s)

    def _speak_toggled(self, on: bool) -> None:
        self.speaker.enabled = on
        self._settings_changed()

    def _fill_points(self, pts, want) -> None:
        self.points.blockSignals(True)
        self.points.clear()
        for p in pts:
            self.points.addItem(str(p), p)
        idx = self.points.findData(int(want))
        self.points.setCurrentIndex(idx if idx >= 0 else 0)
        self.points.blockSignals(False)

    def _settings_changed(self, *_) -> None:
        s = self.s
        s["start_ghz"] = self.start.value()
        s["stop_ghz"] = self.stop.value()
        s["points"] = int(self.points.currentData() or 201)
        s["segments"] = self.segments.value()
        s["averages"] = self.averages.value()
        s["discard"] = min(self.discard.value(), max(0, self.averages.value() - 1))
        s["offset_delay_ps"] = self.offset.value()
        s["out_dir"] = self.out_dir.text().strip()
        s["format"] = self.fmt.currentText()
        s["settle_s"] = self.settle.value()
        s["quick_prefix"] = self.quick.text().strip() or "sweep"
        s["speak"] = self.cb_speak.isChecked()
        s["voice_conf"] = self.conf.value()
        if self.voice:
            self.voice.min_conf = s["voice_conf"]
        self._persist()
        self._update_step_label()
        self._check_cal_range()

    def _update_step_label(self) -> None:
        n = int(self.points.currentData() or 201) * self.segments.value()
        span = (self.stop.value() - self.start.value()) * 1e3
        step = span / max(1, n - 1)
        self.step_label.setText(f"{n} points, {step:.2f} MHz/step")

    def apply_settings(self) -> None:
        self._settings_changed()
        s = self.s
        start = round(s["start_ghz"] * 1e9)
        stop = round(s["stop_ghz"] * 1e9)
        if stop <= start:
            raise ValueError("Stop frequency must be above start")
        if self.engine.vna and stop > self.engine.max_freq():
            raise ValueError(f"{self.engine.vna.name} stops at {self.engine.max_freq() / 1e9:.2f} GHz")
        self.engine.configure(start, stop, s["points"], s["segments"], s["averages"],
                              s["discard"], s["offset_delay_ps"])

    def _check_cal_range(self) -> None:
        rng = self.engine.calibration_range()
        if not rng:
            self.cal_warn.setText("")
            return
        lo, hi = rng
        start, stop = self.start.value() * 1e9, self.stop.value() * 1e9
        if start < lo - 1 or stop > hi + 1:
            self.cal_warn.setText(
                f"⚠ Sweep {start / 1e9:.3f}–{stop / 1e9:.3f} GHz is outside the calibration "
                f"({lo / 1e9:.3f}–{hi / 1e9:.3f} GHz); edge values will be extrapolated.")
        else:
            self.cal_warn.setText("")

    def out_path(self) -> Path:
        return Path(self.s["out_dir"] or ".").expanduser()

    def pick_out(self) -> None:
        d = QFileDialog.getExistingDirectory(self, "Save sweeps in", str(self.out_path()))
        if d:
            self.out_dir.setText(d)
            self._settings_changed()
            self.refresh()

    def _open_path(self, p: Path) -> None:
        p.mkdir(parents=True, exist_ok=True)
        if sys.platform == "win32":
            os.startfile(str(p))  # noqa: S606
        else:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(p)))

    # --------------------------------------------------------- calibration
    def pick_cal(self) -> None:
        start = self.s.get("cal_file") or str(self.out_path())
        fn, _ = QFileDialog.getOpenFileName(self, "Calibration file", start,
                                            "Calibration Files (*.cal);;All files (*.*)")
        if fn:
            self.load_cal(fn)

    def load_cal(self, fn: str, quiet: bool = False) -> None:
        try:
            txt = self.engine.load_calibration(fn)
            self.prev_res = None  # not comparable with sweeps under another calibration
            self.cal_label.setText("✔ " + txt)
            self.cal_label.setStyleSheet("color:#1f9d55")
            self.s["cal_file"] = fn
            self._persist()
        except Exception as exc:  # noqa: BLE001
            self.cal_label.setText(f"Calibration failed: {exc}")
            self.cal_label.setStyleSheet("color:#c53030")
            if not quiet:
                QMessageBox.warning(self, "Calibration", str(exc))
        self._check_cal_range()

    def clear_cal(self) -> None:
        self.engine.clear_calibration()
        self.prev_res = None
        self.cal_label.setText("No calibration (raw data)")
        self.cal_label.setStyleSheet("color:#c53030")
        self.s["cal_file"] = ""
        self._persist()
        self._check_cal_range()

    def start_calibration(self) -> None:
        if self.busy() or self.cal:
            return
        if not self.engine.is_connected():
            self.speaker.say("The VNA is not connected.")
            self.l_status.setText("⚠ VNA not connected.")
            return
        self.cal = GuidedCal()
        self.l_status.setText("Calibrating with the current sweep settings. Esc / “stop” cancels.")
        self.refresh()
        self.announce(prefix="Calibration. ")

    def _cal_command(self, cmd: str) -> None:
        """What the commands do while a guided calibration is open."""
        if self.busy():
            if cmd == "stop":
                self.stop_sweep()
            elif cmd == "sweep":
                self.speaker.say("Still sweeping.")
        elif cmd == "sweep":
            self.begin(self.cal.current.key, None, False)
        elif cmd in ("redo", "back"):
            self.cal.back()
            self.refresh()
            self.announce(prefix="Back. ")
        elif cmd == "skip":
            if not self.cal.skip():
                self.speaker.say(f"The {self.cal.current.key} can't be skipped.")
            else:
                self._cal_next("Skipped. ")
        elif cmd == "status":
            self.speaker.say(f"Calibration, standard {self.cal.index + 1} of {len(STANDARDS)}.")
        elif cmd == "repeat":
            self.announce()
        elif cmd == "stop":
            self.cal = None
            self.l_status.setText("Calibration cancelled, nothing changed.")
            self.speaker.say("Calibration cancelled.", interrupt=True)
            self.refresh()

    def _cal_sweep_done(self, res: SweepResult) -> None:
        name = self.cal.current.key
        problem = self.cal.accept(res.raw11, res.raw21)
        if problem:
            self.speaker.beep("error")
            self.l_status.setText(f"⚠ {name} not kept: {problem}.<br>Check it and sweep again. "
                                  "If it is right, the next sweep will be kept.")
            self.speaker.say(f"Not kept, {problem}. Check it and sweep again.", interrupt=True)
            self.refresh()
            return
        self.speaker.beep("done")
        self.l_status.setText(f"✔ {name} measured")
        self._cal_next("Got it. ")

    def _cal_next(self, prefix: str) -> None:
        if not self.cal.done:
            self.refresh()
            self.announce(prefix=prefix)
            return
        guided, self.cal = self.cal, None
        sw = self.engine.settings_dict()
        try:
            cal = guided.build(f"{sw['device']}, {sw['averages']} averages")
            out = self.out_path()
            out.mkdir(parents=True, exist_ok=True)
            lo, hi = cal.dataset.freq_min() / 1e6, cal.dataset.freq_max() / 1e6
            path = out / f"cal_{lo:g}-{hi:g}MHz_{time.strftime('%Y%m%d-%H%M%S')}.cal"
            cal.save(str(path))
        except (OSError, ValueError) as exc:
            self.l_status.setText(f"⚠ Calibration not saved: {exc}")
            self.speaker.say("The calibration could not be saved.")
            self.refresh()
            return
        self.load_cal(str(path))
        if self.engine.app.calibration.source != path.name:  # load_cal has shown the reason
            self.refresh()
            return
        self.l_status.setText(f"✔ Calibration saved as <b>{path.name}</b> and in use")
        self.refresh()
        self.announce(prefix="Calibration saved and in use. ")

    # -------------------------------------------------------------- device
    def scan_ports(self) -> None:
        cur = self.port.currentText()
        self.port.clear()
        devices = Engine.find_devices()
        for iface in devices:
            self.port.addItem(f"{iface.port}  ({iface.comment})", iface)
        known = {i.port for i in devices}
        for p in Engine.all_ports():
            if p not in known:
                self.port.addItem(p, None)
        last = self.s.get("last_port")
        for i in range(self.port.count()):
            if self.port.itemText(i).split()[0] in (last, cur.split()[0] if cur else ""):
                self.port.setCurrentIndex(i)
                break
        self.statusBar().showMessage(f"Found {len(devices)} VNA(s)")

    def toggle_connect(self) -> None:
        if self.engine.is_connected():
            self.engine.disconnect_device()
        else:
            self.connect_port()

    def connect_port(self) -> None:
        if self.demo:
            self.engine.connect_demo()
            return
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            iface = self.port.currentData()
            if iface is None:
                text = self.port.currentText().split()[0] if self.port.currentText() else ""
                if not text:
                    raise IOError("No port selected")
                iface = Engine.interface_for_port(text)
            self.engine.connect_device(iface)
            self.s["last_port"] = iface.port
            self._persist()
        except Exception as exc:  # noqa: BLE001
            logger.exception("connect")
            self.dev_label.setText(f"Connect failed: {exc}")
            self.dev_label.setStyleSheet("color:#c53030; font-weight:bold")
        finally:
            QApplication.restoreOverrideCursor()

    def on_connected(self, info: str) -> None:
        self.dev_label.setText("● " + info)
        self.dev_label.setStyleSheet("color:#1f9d55; font-weight:bold")
        self.b_connect.setText("Disconnect")
        self._fill_points(self.engine.valid_points(), self.s["points"])
        self.table.setFocus()
        self.start.setMaximum(self.engine.max_freq() / 1e9)
        self.stop.setMaximum(self.engine.max_freq() / 1e9)
        self.refresh()

    def on_disconnected(self) -> None:
        self.dev_label.setText("Not connected")
        self.dev_label.setStyleSheet("color:#c53030; font-weight:bold")
        self.b_connect.setText("Connect")
        self.refresh()

    # --------------------------------------------------------------- voice
    def toggle_voice(self) -> None:
        if self.voice and self.voice.running():
            self.voice.stop()
            self.voice = None
            self.s["voice"] = False
            self._persist()
            self._voice_ui("off")
        else:
            self.s["voice"] = True
            self._persist()
            self.start_voice()

    def _voice_ui(self, state: str) -> None:
        self.b_voice.setChecked(state in ("on", "loading", "paused"))
        self.b_voice.setText({"on": "🎤 Voice: listening", "loading": "🎤 Voice: loading…",
                              "paused": "🎤 Voice: paused", "off": "🎤 Voice: off"}[state])
        color = {"on": "#1f9d55", "loading": "#b7791f", "paused": "#b7791f", "off": "#4a5568"}[state]
        self.b_voice.setStyleSheet(f"color:{color}; font-weight:bold")

    def start_voice(self) -> None:
        base = config_dir() / "models"
        mdir = model_dir(base)
        if not (mdir / "am").exists() and not (mdir / "conf").exists():
            self._voice_ui("loading")
            self.statusBar().showMessage("Downloading the offline speech model (~40 MB, once)…")
            self.model_loader = ModelLoader(base)
            self.model_loader.progress.connect(
                lambda p: self.statusBar().showMessage(f"Downloading speech model… {p * 100:.0f}%"))
            self.model_loader.done.connect(self._model_ready)
            self.model_loader.start()
            return
        self._model_ready(str(mdir), "")

    def _model_ready(self, path: str, err: str) -> None:
        if err:
            self._voice_ui("off")
            self.statusBar().showMessage("Voice unavailable: " + err)
            QMessageBox.warning(self, "Voice", f"Could not download the speech model:\n{err}\n\n"
                                "Buttons and keys still work. Check the internet connection and "
                                "press the Voice button to try again.")
            return
        self.voice = VoiceListener(Path(path), self.s["voice_conf"])
        self.voice.command.connect(self.on_voice)
        self.voice.status.connect(lambda m: self.statusBar().showMessage(m, 4000))
        self.voice.failed.connect(self._voice_failed)
        self.voice.level.connect(lambda v: self.mic.setValue(int(v * 100)))
        self.voice.heard.connect(lambda t, c: self.heard.setText(f'Heard: "{t}" ({c:.2f})'))
        self.speaker.speaking.connect(self.voice.set_muted)
        self.voice.start()
        self._voice_ui("on")

    def _voice_failed(self, msg: str) -> None:
        self._voice_ui("off")
        self.voice = None
        self.statusBar().showMessage(msg)
        QMessageBox.warning(self, "Voice", msg)

    def on_voice(self, cmd: str, text: str) -> None:
        self.heard.setText(f'✔ "{text}" → {cmd}')
        if cmd == "pause":
            self._voice_ui("paused")
            self.speaker.say("Listening paused. Say resume listening.")
            return
        if cmd == "resume":
            self._voice_ui("on")
            self.speaker.say("Listening.")
            return
        self.command(cmd)

    # ------------------------------------------------------------ commands
    def eventFilter(self, obj: QObject, ev: QEvent) -> bool:  # noqa: N802
        if (ev.type() == QEvent.Type.KeyPress and isinstance(obj, QWidget)
                and obj.window() is self):
            if is_text_input(QApplication.focusWidget()) or self.table.state() == QAbstractItemView.State.EditingState:
                return False
            key = ev.key()
            if ev.modifiers() & (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.AltModifier):
                return False
            m = {Qt.Key.Key_Space: "sweep", Qt.Key.Key_Return: "sweep", Qt.Key.Key_Enter: "sweep",
                 Qt.Key.Key_R: "redo", Qt.Key.Key_S: "skip", Qt.Key.Key_B: "back",
                 Qt.Key.Key_Escape: "stop"}
            if key in m:
                if ev.isAutoRepeat():
                    return True
                self.command(m[key])
                return True
        return super().eventFilter(obj, ev)

    def command(self, cmd: str) -> None:
        if self.cal and cmd != "result":
            self._cal_command(cmd)
        elif cmd == "calibrate":
            self.start_calibration()
        elif cmd == "result":
            self.say_result()
        elif cmd == "sweep":
            self.sweep_current()
        elif cmd == "redo":
            self.redo_last()
        elif cmd == "skip":
            self.skip()
        elif cmd == "back":
            self.back()
        elif cmd == "repeat":
            self.announce(full=True)
        elif cmd == "status":
            done = sum(st.status == "done" for st in self.steps)
            self.speaker.say(f"{done} of {len(self.steps)} done. " if self.steps else "No plan loaded. ")
        elif cmd == "stop":
            self.stop_sweep()

    def say_result(self) -> None:
        if not self.last_readings:
            self.speaker.say("No sweep yet.")
            return
        text = self.last_readings.spoken()
        for r in self.last_limits:
            text += f" {r.status if r.status != 'unchecked' else 'Not checked'}: {r.spoken()}."
        self.speaker.say(text, interrupt=True)

    def busy(self) -> bool:
        return (self.engine.is_sweeping() or self._countdown.isActive()
                or self.target is not None)

    def sweep_current(self) -> None:
        if self.busy():
            self.speaker.say("Still sweeping.")
            return
        if self.steps and self.cur < len(self.steps):
            st = self.steps[self.cur]
            redo = st.status == "done"
            self.begin(st.name, self.cur, redo)
        elif self.steps:
            self.speaker.say("All steps are finished. Say redo, or load a new plan.")
            self.finish_report()
        else:
            self.begin(self.next_quick_name(), None, False)

    def redo_last(self) -> None:
        if self.busy():
            return
        if self.last_done is None or not self.steps:
            if not self.steps and self._last_quick:
                self.begin(self._last_quick, None, True)
                return
            self.speaker.say("Nothing to redo yet.")
            return
        self.begin(self.steps[self.last_done].name, self.last_done, True)

    def skip(self) -> None:
        if self.busy() or not self.steps or self.cur >= len(self.steps):
            return
        st = self.steps[self.cur]
        if st.status != "done":
            st.status = "skipped"
        self.cur = self._next_index(self.cur)
        self.save_session()
        self.refresh()
        self.announce(prefix=f"Skipped {speakable(st.name)}. ")

    def back(self) -> None:
        if self.busy() or not self.steps:
            return
        self.cur = max(0, self.cur - 1)
        self.save_session()
        self.refresh()
        self.announce(prefix="Back. ")

    def stop_sweep(self) -> None:
        if self._countdown.isActive():
            self._countdown.stop()
            self.target = None
            self.l_status.setText("Cancelled.")
            self.speaker.say("Cancelled.", interrupt=True)
            self.refresh()
        elif self.engine.is_sweeping():
            self.engine.stop_sweep()
            self.speaker.say("Stopping.", interrupt=True)

    # --------------------------------------------------------------- sweep
    _last_quick: str = ""

    def next_quick_name(self) -> str:
        prefix = self.s["quick_prefix"] or "sweep"
        ext = "." + self.s["format"]
        n = 1
        while (self.out_path() / f"{prefix}{n:03d}{ext}").exists():
            n += 1
        return f"{prefix}{n:03d}"

    def begin(self, name: str, idx: int | None, redo: bool) -> None:
        if not self.engine.is_connected():
            self.l_status.setText("⚠ VNA not connected.")
            self.speaker.say("The VNA is not connected.")
            self.speaker.beep("error")
            return
        try:
            self.apply_settings()
        except ValueError as exc:
            self.l_status.setText(f"⚠ {exc}")
            self.speaker.say(str(exc))
            return
        self.target = (name, idx, redo)
        self.retry = 0
        if self.demo and self.engine.vna:
            self.engine.vna.part = name if self.cal else "filter"
            self.engine.vna.step = idx or 0
        delay = float(self.s["settle_s"])
        self.b_sweep.setEnabled(False)
        verb = "Redoing" if redo else "Sweeping"
        self.l_status.setText(f"{verb} {name} in {delay:.1f} s — step back…" if delay else f"{verb} {name}…")
        self.progress.setValue(0)
        if delay > 0:
            self.speaker.beep("tick")
        self._countdown.start(int(delay * 1000))

    def _start_engine(self) -> None:
        try:
            self.speaker.beep("start")
            self.engine.start_sweep()
            name = self.target[0] if self.target else ""
            self.l_status.setText(f"Sweeping {name}… ({self.s['averages']} averages)")
        except Exception as exc:  # noqa: BLE001
            self.on_sweep_failed(str(exc))

    def on_sweep_failed(self, msg: str) -> None:
        self.b_sweep.setEnabled(True)
        name = self.target[0] if self.target else ""
        self.target = None
        self.l_status.setText(f"⚠ Not saved: {msg}")
        self.speaker.beep("error")
        self.speaker.say(f"Sweep failed. {name} was not saved.")
        self.refresh()

    def on_sweep_done(self, res: SweepResult) -> None:
        if not self.target:
            self.b_sweep.setEnabled(True)
            return
        name, idx, redo = self.target
        # a known failure mode: the VNA hands back the previous sweep
        last = self.last_raw
        if last and same_raw(res.raw21, last.raw21) and same_raw(res.raw11, last.raw11):
            if self.retry < 1:
                self.retry += 1
                self.l_status.setText("Identical to the previous sweep — the VNA didn't sweep. Retrying…")
                self.engine.start_sweep()
                return
            self.on_sweep_failed("the VNA returned exactly the previous sweep twice. Check the USB cable / power-cycle the VNA.")
            return
        self.last_raw = res
        self.target = None
        self.b_sweep.setEnabled(True)
        if self.cal:
            self._cal_sweep_done(res)
            return
        out = self.out_path()
        try:
            out.mkdir(parents=True, exist_ok=True)
            path = out / f"{name}.{self.s['format']}"
            backup = None
            if path.exists():
                backup = unique_backup(path)
                shutil.move(str(path), str(backup))
            save_touchstone(str(path), res.s11, res.s21, 4 if self.s["format"] == "s2p" else 1)
            lines = path.read_text(encoding="utf-8").splitlines()
            if len(lines) != len(res.s11) + 1:
                raise IOError(f"wrote {len(lines) - 1} of {len(res.s11)} points")
        except Exception as exc:  # noqa: BLE001
            self.on_sweep_failed(f"could not write the file: {exc}")
            return
        diff = rms_diff_db(res.s21, self.prev_res.s21) if self.prev_res else None
        limits = parse_limits(self.steps[idx].limits)[0] if idx is not None else []
        self.last_limits = [check_limit(lim, res.s11, res.s21) for lim in limits]
        self.last_readings = readings(res.s11, res.s21)
        result = verdict(self.last_limits)
        self.plot(res, limits)
        self.prev_res = res
        stamp = time.strftime("%H:%M:%S")
        if idx is not None:
            st = self.steps[idx]
            st.status = "done"
            st.saved_path = str(path)
            st.saved_at = time.strftime("%Y-%m-%d %H:%M:%S")
            st.message = f"{res.duration:.1f} s" + (" (redo)" if redo else "")
            st.verdict = result
            st.readings = str(self.last_readings)
            self.last_done = idx
            if not redo or idx == self.cur:
                self.cur = self._next_index(idx)
        else:
            self._last_quick = name
        self.write_log(name, idx, res, path, redo, backup, diff, result)
        self.save_session()
        msg = f"✔ Saved <b>{path.name}</b> at {stamp} · {res.duration:.1f} s · {self.last_readings}"
        if diff is not None:
            msg += f" · change vs previous sweep {diff:.1f} dB"
        for lr in self.last_limits:
            colour = {"pass": "#1f9d55", "fail": "#c53030"}.get(lr.status, "#b7791f")
            msg += (f"<br><b style='color:{colour}'>{VERDICT_TEXT[lr.status]}</b> "
                    + str(lr).replace("<", "&lt;"))
        if result and not res.calibrated:
            msg += "<br>⚠ Limits were checked on uncalibrated data"
        if backup:
            msg += f"<br>Old {path.name} kept in _replaced\\{backup.name}"
        self.l_status.setText(msg)
        self.speaker.beep("error" if result == "fail" else "done")
        self.refresh()
        if self.steps and idx is not None:
            said = ("Redone. " if redo else "Saved. ") + self._spoken_verdict(result)
            if all(s.status != "pending" for s in self.steps):
                if result:
                    self.speaker.say(said)
                self.finish_report()
            else:
                self.announce(prefix=said)
        else:
            self.speaker.say("Saved.")

    def _spoken_verdict(self, result: str) -> str:
        if result in ("", "pass"):
            return "Pass. " if result else ""
        bad = next(r for r in self.last_limits if r.status == result)
        return f"{'Fail. ' if result == 'fail' else ''}{bad.spoken()}. "

    def _next_index(self, i: int) -> int:
        for j in range(i + 1, len(self.steps)):
            if self.steps[j].status == "pending":
                return j
        for j in range(0, i + 1):
            if self.steps[j].status == "pending":
                return j
        return len(self.steps)

    def finish_report(self) -> None:
        missing = [s for s in self.steps if s.status != "done"]
        flagged = [s for s in self.steps if s.status == "done" and s.verdict in ("fail", "unchecked")]
        self.make_report()
        if not missing:
            text = f"All {len(self.steps)} sweeps saved."
            if flagged:
                text += (f" {len(flagged)} did not pass the limits: "
                         + ", ".join(s.name for s in flagged) + ".")
            self.speaker.say(text)
            self.l_summary.setText(("⚠ " if flagged else "✔ ") + text + f" Log: {LOG_FILE}, report: {REPORT_FILE}")
            return
        names = ", ".join(s.name for s in missing)
        self.speaker.say(f"Finished, but {len(missing)} steps were not saved.")
        self.l_summary.setText(f"⚠ Not saved ({len(missing)}): {names}")
        QMessageBox.information(self, "Plan finished",
                                f"{len(self.steps) - len(missing)} of {len(self.steps)} saved.\n\n"
                                f"Not saved: {names}\n\nSelect a row and press Space to sweep it.")

    def make_report(self) -> Path | None:
        try:
            return write_report(self.out_path())
        except (OSError, ValueError) as exc:
            logger.exception("report")
            self.statusBar().showMessage(f"Report not written: {exc}")
            return None

    def open_report(self) -> None:
        path = self.make_report()
        if path:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))

    # ------------------------------------------------------------ logging
    @staticmethod
    def _upgrade_log(f: Path) -> None:
        """Give a log from an older version the current columns."""
        with open(f, newline="", encoding="utf-8") as fh:
            rows = list(csv.reader(fh))
        if not rows or rows[0] == LOG_COLUMNS:
            return
        extra = LOG_COLUMNS[len(rows[0]):]
        if rows[0] + extra != LOG_COLUMNS:
            shutil.move(str(f), str(unique_backup(f)))  # not a log we know: keep it, start fresh
            return
        tmp = f.with_suffix(".tmp")
        with open(tmp, "w", newline="", encoding="utf-8") as fh:
            csv.writer(fh).writerows([LOG_COLUMNS] + [row + [""] * len(extra) for row in rows[1:]])
        os.replace(tmp, f)

    def write_log(self, name, idx, res: SweepResult, path: Path, redo, backup, diff, result) -> None:
        f = self.out_path() / LOG_FILE
        st = self.steps[idx] if idx is not None else None
        try:
            if f.exists():
                self._upgrade_log(f)
            new = not f.exists()
            with open(f, "a", newline="", encoding="utf-8") as fh:
                w = csv.writer(fh)
                if new:
                    w.writerow(LOG_COLUMNS)
                cfg = res.settings
                w.writerow([time.strftime("%Y-%m-%d %H:%M:%S"), (idx + 1) if idx is not None else "",
                            path.name, st.description if st else "", st.group if st else "",
                            "yes" if redo else "", cfg["start_hz"], cfg["stop_hz"], cfg["points"],
                            cfg["segments"], cfg["averages"], cfg["discard"], cfg["calibration"],
                            cfg["device"], f"{res.duration:.2f}",
                            f"{diff:.1f}" if diff is not None else "", backup.name if backup else "",
                            st.limits if st else "", result, str(self.last_readings)])
        except OSError:
            logger.exception("log")

    def save_session(self) -> None:
        if not self.steps:
            return
        try:
            self.out_path().mkdir(parents=True, exist_ok=True)
            (self.out_path() / SESSION_FILE).write_text(json.dumps(
                {"cur": self.cur, "last_done": self.last_done,
                 "steps": [asdict(s) for s in self.steps]}, indent=1), encoding="utf-8")
        except OSError:
            logger.exception("session")

    # ---------------------------------------------------------------- plan
    def load_plan_dialog(self) -> None:
        if self.busy():
            return
        d = PlanDialog(self)
        clip = QGuiApplication.clipboard().text()
        if "|" in clip or "\n" in clip:
            d.text.setPlainText(clip)
        d.reparse()
        if d.exec() == QDialog.DialogCode.Accepted and d.plan and d.plan.steps:
            self.set_plan(d.plan)

    def paste_plan_now(self) -> None:
        if self.busy():
            return
        p = parse_plan(QGuiApplication.clipboard().text())
        if not p.steps:
            QMessageBox.information(self, "Paste plan", "No sweeps found in the clipboard. Use Load plan… to see why.")
            return
        self.set_plan(p)

    def set_plan(self, plan: Plan) -> None:
        if self.steps and any(s.status == "pending" for s in self.steps) and any(s.status == "done" for s in self.steps):
            r = QMessageBox.question(self, "Replace plan?", "The current plan isn't finished. Replace it?")
            if r != QMessageBox.StandardButton.Yes:
                return
        self.steps = plan.steps
        self.cur = 0
        self.last_done = None
        existing = [s.name for s in self.steps
                    if (self.out_path() / f"{s.name}.{self.s['format']}").exists()]
        self.save_session()
        self.refresh()
        self.table.setFocus()
        warn = list(plan.warnings) + self._use_plan_settings(plan.settings)
        if existing:
            warn.append(f"{len(existing)} file(s) already exist in the folder and will be moved to "
                        f"_replaced when swept: " + ", ".join(existing[:12]) + ("…" if len(existing) > 12 else ""))
        if warn:
            QMessageBox.warning(self, "Plan loaded with warnings", "\n\n".join(warn))
        self.announce(prefix=f"Plan loaded, {len(self.steps)} sweeps. ")

    def _use_plan_settings(self, want: dict) -> list[str]:
        """Offer the sweep settings written in the procedure. Returns warnings."""
        warn: list[str] = []
        labels = {"start_ghz": "Start (GHz)", "stop_ghz": "Stop (GHz)", "points": "Points",
                  "segments": "Segments", "averages": "Averages", "discard": "Discard outliers"}
        # the spin boxes keep 6 decimals (1 kHz)
        change = {k: v for k, v in want.items() if k in labels and round(v, 6) != round(self.s[k], 6)}
        cal = None
        if name := want.get("cal_file"):
            if Path(self.s["cal_file"] or "").name.lower() != name.lower():
                name = Path(name).name
                near = [self.out_path() / name]
                if self.s["cal_file"]:
                    near.append(Path(self.s["cal_file"]).parent / name)
                cal = next((p for p in near if p.is_file()), None)
                if cal is None:
                    warn.append(f"The procedure asks for calibration {name}, which is not loaded "
                                "and not in the data folder.")
        if not change and not cal:
            return warn
        lines = [f"{labels[k]}: {self.s[k]:g} → {v:g}" for k, v in change.items()]
        if cal:
            lines.append(f"Calibration: {Path(self.s['cal_file']).name or 'none'} → {cal.name}")
        r = QMessageBox.question(self, "Use the procedure's settings?",
                                 "The procedure gives other sweep settings:\n\n" + "\n".join(lines)
                                 + "\n\nUse them?")
        if r != QMessageBox.StandardButton.Yes:
            return warn
        boxes = {"start_ghz": self.start, "stop_ghz": self.stop, "segments": self.segments,
                 "averages": self.averages, "discard": self.discard}
        for k, v in change.items():
            if k == "points":
                i = self.points.findData(v)
                if i < 0:
                    warn.append(f"{v} points is not available on this VNA; "
                                f"still using {self.points.currentText()}.")
                else:
                    self.points.setCurrentIndex(i)
                continue
            boxes[k].setValue(v)
            if abs(boxes[k].value() - v) > 1e-6:
                warn.append(f"{labels[k]} {v:g} is out of range; using {boxes[k].value():g}.")
        if cal:
            self.load_cal(str(cal))
        return warn

    def clear_plan(self) -> None:
        if self.busy():
            return
        self.steps = []
        self.cur = 0
        self.last_done = None
        f = self.out_path() / SESSION_FILE
        if f.exists():
            try:
                f.unlink()
            except OSError:
                pass
        self.refresh()

    def _row_clicked(self, row: int, col: int) -> None:
        if self.busy() or col in (1, 2) and self.table.state() == QAbstractItemView.State.EditingState:
            return
        if 0 <= row < len(self.steps):
            self.cur = row
            self.save_session()
            self.refresh(scroll=False)

    def _item_edited(self, item: QTableWidgetItem) -> None:
        if self._refreshing_table:
            return
        r, c = item.row(), item.column()
        if not (0 <= r < len(self.steps)):
            return
        if c == 1:
            name = item.text().strip()
            if name:
                self.steps[r].name = name
        elif c == 2:
            self.steps[r].description = item.text().strip()
        self.save_session()
        self.refresh(scroll=False)

    def insert_step(self) -> None:
        at = min(self.cur, len(self.steps))
        self.steps.insert(at, Step(name=self.next_quick_name(), description=""))
        self.save_session()
        self.refresh()

    def delete_step(self) -> None:
        rows = sorted({i.row() for i in self.table.selectedIndexes()}, reverse=True)
        for r in rows:
            if 0 <= r < len(self.steps):
                del self.steps[r]
                if self.last_done is not None and self.last_done >= r:
                    self.last_done = None
        self.cur = min(self.cur, len(self.steps))
        self.save_session()
        self.refresh()

    def move_step(self, d: int) -> None:
        r = self.table.currentRow()
        j = r + d
        if 0 <= r < len(self.steps) and 0 <= j < len(self.steps):
            self.steps[r], self.steps[j] = self.steps[j], self.steps[r]
            self.cur = j
            self.last_done = None
            self.save_session()
            self.refresh()
            self.table.selectRow(j)

    def mark_pending(self) -> None:
        for r in {i.row() for i in self.table.selectedIndexes()}:
            if 0 <= r < len(self.steps):
                self.steps[r].status = "pending"
        self.save_session()
        self.refresh()

    # ------------------------------------------------------------- display
    def announce(self, prefix: str = "", full: bool = False) -> None:
        if self.cal:
            self.speaker.say(prefix + speakable(self.cal.current.instruction) + ", then say sweep.",
                             interrupt=True)
            return
        if not self.steps:
            self.speaker.say(prefix + "No plan. Each sweep is saved with the next number.")
            return
        if self.cur >= len(self.steps):
            self.speaker.say(prefix + "All steps done.")
            return
        st = self.steps[self.cur]
        text = f"{prefix}Step {self.cur + 1} of {len(self.steps)}. {st.spoken()}."
        if full and st.group:
            text = f"{prefix}{speakable(st.group)}. Step {self.cur + 1} of {len(self.steps)}. {st.spoken()}."
        if full:
            text += f" File {' '.join(st.name)}."
        self.speaker.say(text, interrupt=True)

    def refresh(self, scroll: bool = True) -> None:
        connected = self.engine.is_connected()
        self.b_sweep.setEnabled(connected and not self.busy())
        if not connected:
            self.b_sweep.setText("Connect the VNA to sweep")
        elif self.cal:
            self.b_sweep.setText(f"MEASURE {self.cal.current.key.upper()}   (Space / “sweep”)")
        else:
            self.b_sweep.setText("SWEEP && SAVE   (Space / “sweep”)")
        self.b_guided.setEnabled(connected and not self.cal and not self.busy())
        n = len(self.steps)
        if self.cal:
            std = self.cal.current
            self.l_group.setText("Guided calibration")
            self.l_count.setText(f"STANDARD {self.cal.index + 1} / {len(STANDARDS)}")
            self.l_name.setText(std.key)
            self.l_desc.setText(std.instruction)
            self.l_note.setText({"isolation": "Skip (S) leaves out the leakage correction",
                                 "through": "Skip (S) makes an S11-only calibration"}.get(std.key, ""))
            self.l_next.setText("Next: " + STANDARDS[self.cal.index + 1].key
                                if self.cal.index + 1 < len(STANDARDS) else "Last standard")
        elif not n:
            self.l_group.setText("")
            self.l_count.setText("No plan — quick mode")
            self.l_name.setText(self.next_quick_name())
            self.l_desc.setText("Each sweep saves with the next free number. Load a plan to name files from a procedure.")
            self.l_note.setText("")
            self.l_next.setText("")
        elif self.cur >= n:
            self.l_group.setText("")
            self.l_count.setText(f"Finished — {sum(s.status == 'done' for s in self.steps)} of {n} saved")
            self.l_name.setText("✔ done")
            self.l_desc.setText("Click a row to re-sweep it, or load the next plan.")
            self.l_note.setText("")
            self.l_next.setText("")
        else:
            st = self.steps[self.cur]
            self.l_group.setText(st.group)
            tag = {"done": "  · already saved — sweeping again replaces it",
                   "skipped": "  · skipped earlier"}.get(st.status, "")
            self.l_count.setText(f"STEP {self.cur + 1} / {n}{tag}")
            self.l_name.setText(st.name)
            self.l_desc.setText(st.description or "(no instructions)")
            self.l_note.setText("\n".join(filter(None, (
                st.note, f"Limits: {st.limits}" if st.limits else ""))))
            nxt = self._next_index(self.cur)
            if nxt < n and nxt != self.cur:
                ns = self.steps[nxt]
                self.l_next.setText(f"Next: {ns.name} — {ns.description}")
            else:
                self.l_next.setText("Last step")
        # table
        self._refreshing_table = True
        self.table.setRowCount(n)
        for r, st in enumerate(self.steps):
            result = VERDICT_TEXT.get(st.verdict, "") if st.status == "done" else ""
            vals = [str(r + 1), st.name, st.description,
                    "  ".join(filter(None, (st.status, st.message, result)))]
            for c, v in enumerate(vals):
                it = self.table.item(r, c)
                if it is None:
                    it = QTableWidgetItem()
                    self.table.setItem(r, c, it)
                it.setText(v)
                flags = Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
                if c in (1, 2):
                    flags |= Qt.ItemFlag.ItemIsEditable
                it.setFlags(flags)
                it.setToolTip(st.group if c != 3 else "\n".join(filter(None, (st.saved_path, st.readings))))
                bg = QColor("#fef3c7") if r == self.cur else QColor(0, 0, 0, 0)
                it.setBackground(bg)
                if c == 3:
                    it.setForeground(QColor(STATUS_COLORS["failed"] if result == "FAIL"
                                            else STATUS_COLORS.get(st.status, "#000")))
        self._refreshing_table = False
        if scroll and 0 <= self.cur < n:
            self.table.scrollToItem(self.table.item(self.cur, 0), QAbstractItemView.ScrollHint.PositionAtCenter)
        done = sum(s.status == "done" for s in self.steps)
        skipped = sum(s.status == "skipped" for s in self.steps)
        if n:
            self.l_summary.setText(f"{done} saved · {skipped} skipped · {n - done - skipped} to go · "
                                   f"folder: {self.out_path()}")
        else:
            self.l_summary.setText(f"Folder: {self.out_path()}")
        self._update_bench_image()

    def _images_toggled(self, on: bool) -> None:
        self.s["show_images"] = on
        self._bench_key = None
        if not on:
            self.bench_win.hide()
        self._update_bench_image()

    def _update_bench_image(self) -> None:
        if not getattr(self, "cb_images", None) or not self.cb_images.isChecked():
            return
        if not self.steps or self.cur >= len(self.steps):
            return
        name = self.steps[self.cur].name
        path = find_step_image(name, image_dirs(self.out_path()))
        key = (name, str(path))
        if key == self._bench_key:
            return
        self._bench_key = key
        if path is None and self.bench_win.isHidden():
            return  # plans without pictures: never pop a window up
        self.bench_win.show_image(name, path)
        if path is not None and self.bench_win.isHidden():
            self.bench_win.show()
            self.vsplit.setSizes([3000, 150])  # picture big, plots in a short strip below

    def _plot_limits(self, limits: list, f: list[float]) -> None:
        for plot, item in self._limit_items:
            plot.removeItem(item)
        self._limit_items = []
        for lim in limits:
            plot = {"S21": self.p21, "S11": self.p11}.get(lim.quantity)
            if plot is None:
                continue  # VSWR has no plot
            lo = f[0] if lim.lo is None else lim.lo / 1e9
            hi = f[-1] if lim.hi is None else lim.hi / 1e9
            item = pg.PlotDataItem([lo, hi], [lim.value] * 2,
                                   pen=pg.mkPen("#ef4444", width=2, style=Qt.PenStyle.DashLine),
                                   symbol=("t" if lim.upper else "t1") if lo == hi else None,
                                   symbolBrush="#ef4444")
            plot.addItem(item)
            self._limit_items.append((plot, item))

    def plot(self, res: SweepResult, limits: list) -> None:
        f = [d.freq / 1e9 for d in res.s21]
        if self.prev_res and len(self.prev_res.s21) == len(res.s21):
            self.c21_prev.setData(f, [db(d.z) for d in self.prev_res.s21])
            self.c11_prev.setData(f, [db(d.z) for d in self.prev_res.s11])
        else:
            self.c21_prev.setData([], [])
            self.c11_prev.setData([], [])
        self._plot_limits(limits, f)
        self.c21.setData(f, [db(d.z) for d in res.s21])
        self.c11.setData(f, [db(d.z) for d in res.s11])

    def closeEvent(self, ev) -> None:  # noqa: N802
        if self.engine.is_sweeping():
            r = QMessageBox.question(self, "Quit?", "A sweep is running. Quit anyway?")
            if r != QMessageBox.StandardButton.Yes:
                ev.ignore()
                return
        if self.voice:
            self.voice.stop()
        self.save_session()
        self._settings_changed()
        try:
            self.engine.disconnect_device()
        except Exception:  # noqa: BLE001
            pass
        ev.accept()


def main(demo: bool = False) -> int:
    handlers: list[logging.Handler] = [
        logging.FileHandler(config_dir() / "sweeppilot.log", encoding="utf-8")]
    if sys.stderr:  # None under pythonw (desktop shortcut)
        handlers.append(logging.StreamHandler())
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
                        handlers=handlers)
    for noisy in ("NanoVNASaver",):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    app = QApplication.instance() or QApplication(sys.argv)
    app.setApplicationName("SweepPilot")
    app.setOrganizationName("SweepPilot")
    w = MainWindow(demo=demo)
    w.show()
    return app.exec()


__all__ = ["MainWindow", "main"]
