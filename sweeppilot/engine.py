"""The measurement engine: NanoVNA-Saver's own code, driven without its GUI.

Nothing here talks to the VNA directly. Device detection, the LiteVNA-64 /
NanoVNA drivers, the sweep loop (segments, averaging, discarding outliers,
retries), calibration error correction and the Touchstone writer are all the
unmodified NanoVNA-Saver v0.7.3 modules in ``vendor/NanoVNASaver``. This file
only supplies the handful of attributes those modules normally read from
NanoVNA-Saver's main window, and repeats the exact call sequences of its
Connect, Load calibration, Sweep and File > Save buttons.
"""
from __future__ import annotations

import logging
import math
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

from PySide6.QtCore import QObject, QTimer, Signal

VENDOR = Path(__file__).resolve().parent.parent / "vendor"
if str(VENDOR) not in sys.path:
    sys.path.insert(0, str(VENDOR))

# pylint: disable=wrong-import-position
from NanoVNASaver.Calibration import Calibration  # noqa: E402
from NanoVNASaver.Hardware.Hardware import (  # noqa: E402
    get_comment,
    get_interfaces,
    get_VNA,
)
from NanoVNASaver.Hardware.Serial import Interface  # noqa: E402
from NanoVNASaver.Hardware.VNA import VNA  # noqa: E402
from NanoVNASaver.RFTools import Datapoint  # noqa: E402
from NanoVNASaver.Settings.Sweep import Sweep, SweepMode  # noqa: E402
from NanoVNASaver.SweepWorker import SweepWorker  # noqa: E402
from NanoVNASaver.Touchstone import Touchstone  # noqa: E402

logger = logging.getLogger(__name__)


class _SaverApp:
    """The attributes of NanoVNA-Saver's main window that SweepWorker uses."""

    def __init__(self) -> None:
        self.vna: VNA | None = None
        self.sweep = Sweep()
        self.calibration = Calibration()
        self.s21att = 0.0
        self.data11: list[Datapoint] = []
        self.data21: list[Datapoint] = []

    # NanoVNASaver.saveData (minus the chart/marker bookkeeping)
    def saveData(self, data, data21, source=None):  # noqa: N802
        self.data11 = list(data)
        self.data21 = list(data21)


@dataclass
class SweepResult:
    s11: list[Datapoint]
    s21: list[Datapoint]
    raw11: list[Datapoint]
    raw21: list[Datapoint]
    started: float
    finished: float
    calibrated: bool
    settings: dict = field(default_factory=dict)

    @property
    def duration(self) -> float:
        return self.finished - self.started


def db(z: complex) -> float:
    return 20 * math.log10(max(abs(z), 1e-15))


def rms_diff_db(a: list[Datapoint], b: list[Datapoint]) -> float | None:
    """RMS of the complex difference between two traces, in dB."""
    if not a or not b or len(a) != len(b):
        return None
    if any(x.freq != y.freq for x, y in zip(a, b)):
        return None
    s = sum(abs(x.z - y.z) ** 2 for x, y in zip(a, b)) / len(a)
    return 10 * math.log10(max(s, 1e-300))


def same_raw(a: list[Datapoint], b: list[Datapoint]) -> bool:
    """True when two raw sweeps are bit-identical (the device did not sweep)."""
    return bool(a) and len(a) == len(b) and all(
        x.freq == y.freq and x.re == y.re and x.im == y.im for x, y in zip(a, b)
    )


def save_touchstone(path: str, s11: list[Datapoint], s21: list[Datapoint],
                    nr_params: int = 4) -> None:
    """NanoVNA-Saver's Files.exportFile, without the file dialog."""
    ts = Touchstone(path)
    ts.sdata[0] = s11
    if nr_params > 1:
        ts.sdata[1] = s21
        for dp in s11:
            ts.sdata[2].append(Datapoint(dp.freq, 0, 0))
            ts.sdata[3].append(Datapoint(dp.freq, 0, 0))
    ts.save(nr_params)


class Engine(QObject):
    connected = Signal(str)
    disconnected = Signal()
    progress = Signal(float)
    sweep_done = Signal(object)  # SweepResult
    sweep_failed = Signal(str)

    def __init__(self) -> None:
        super().__init__()
        self.app = _SaverApp()
        self.worker = SweepWorker(self.app)
        self.worker.signals.finished.connect(self._on_finished)
        self.worker.signals.sweep_error.connect(self._on_error)
        self.interface: Interface | None = None
        self._started = 0.0
        self._failed = False
        self._timer = QTimer(self)
        self._timer.setInterval(150)
        self._timer.timeout.connect(
            lambda: self.progress.emit(float(self.worker.percentage))
        )

    # ---------------------------------------------------------------- ports
    @staticmethod
    def find_devices() -> list[Interface]:
        """NanoVNA-Saver's port scan (only USB IDs it recognises)."""
        try:
            return get_interfaces()
        except Exception as exc:  # noqa: BLE001  pragma: no cover
            logger.exception("Port scan failed: %s", exc)
            return []

    @staticmethod
    def all_ports() -> list[str]:
        from serial.tools import list_ports

        return [p.device for p in list_ports.comports()]

    @staticmethod
    def interface_for_port(port: str) -> Interface:
        """Build an Interface for a port typed by hand, detecting the type the
        same way NanoVNA-Saver's scan does."""
        iface = Interface("serial", "manual")
        iface.port = port
        iface.open()
        iface.comment = get_comment(iface)
        iface.close()
        return iface

    # ----------------------------------------------------------- connection
    @property
    def vna(self) -> VNA | None:
        return self.app.vna

    def is_connected(self) -> bool:
        return bool(self.app.vna) and self.app.vna.connected()

    def connect_device(self, iface: Interface) -> str:
        """SerialControl.connect_device, minus the GUI updates."""
        with iface.lock:
            iface.open()
            if not iface.isOpen():
                raise IOError(f"Unable to open port {iface.port}")
            iface.timeout = 0.05
        time.sleep(0.1)
        self.app.vna = get_VNA(iface)
        self.app.vna.validateInput = False  # NanoVNA-Saver's default
        self.interface = iface
        info = self.device_info()
        self.connected.emit(info)
        return info

    def connect_demo(self) -> str:
        """Use the simulated VNA instead of a serial port."""
        from .demo import DemoPort, DemoVNA

        self.interface = DemoPort()
        self.app.vna = DemoVNA(self.interface)
        info = self.device_info()
        self.connected.emit(info)
        return info

    def device_info(self) -> str:
        vna = self.app.vna
        if not vna:
            return "Not connected"
        text = f"{vna.name} on {self.interface.port}, firmware {vna.version}"
        try:
            vbat = [f for f in vna.get_features() if f.startswith("Vbat")]
            if vbat:
                text += f", {vbat[0].replace('Vbat: ', 'battery ')}"
        except Exception:  # noqa: BLE001
            pass
        return text

    def disconnect_device(self) -> None:
        if self.worker.isRunning():
            self.worker.quit()
            self.worker.wait(5000)
        if self.app.vna:
            try:
                self.app.vna.disconnect()
            except Exception:  # noqa: BLE001
                logger.exception("disconnect")
        self.app.vna = None
        self.disconnected.emit()

    # -------------------------------------------------------------- setting
    def valid_points(self) -> tuple[int, ...]:
        if self.app.vna:
            return tuple(sorted(self.app.vna.valid_datapoints))
        return (51, 101, 201, 401, 801, 1024, 1601)

    def max_freq(self) -> float:
        if self.app.vna and self.app.vna.sweep_max_freq_hz:
            return float(self.app.vna.sweep_max_freq_hz)
        return 6.3e9

    def configure(self, start: int, stop: int, points: int, segments: int,
                  averages: int, discard: int, offset_delay_ps: float = 0.0) -> None:
        """What the sweep controls and Sweep settings window set."""
        if self.app.vna:
            self.app.vna.datapoints = points
        self.app.sweep.update(start=start, end=stop, segments=segments, points=points)
        self.app.sweep.set_mode(SweepMode.AVERAGE if averages > 1 else SweepMode.SINGLE)
        self.app.sweep.set_averages(max(1, averages), max(0, discard))
        self.worker.offsetDelay = offset_delay_ps / 1e12

    # ---------------------------------------------------------- calibration
    def load_calibration(self, path: str) -> str:
        """CalibrationWindow.loadCalibration + calculate() with "Use ideal
        values" selected (NanoVNA-Saver's default)."""
        cal = Calibration()
        cal.load(path)
        if not cal.isValid1Port():
            raise ValueError("Not a complete short/open/load calibration file")
        el = cal.cal_element
        el.short_state = el.open_state = el.load_state = "IDEAL"
        el.through_is_ideal = True
        cal.calc_corrections()
        self.app.calibration = cal
        return self.calibration_text()

    def clear_calibration(self) -> None:
        self.app.calibration = Calibration()

    def calibration_text(self) -> str:
        cal = self.app.calibration
        if not cal.isCalculated:
            return "No calibration (raw data)"
        kind = "2-port (S11 + S21)" if cal.isValid2Port() else "1-port (S11 only)"
        lo, hi = cal.dataset.freq_min(), cal.dataset.freq_max()
        return (f"{cal.source}: {kind}, {cal.size()} points, "
                f"{lo / 1e9:.3f}-{hi / 1e9:.3f} GHz")

    def calibration_range(self) -> tuple[int, int] | None:
        cal = self.app.calibration
        if not cal.isCalculated:
            return None
        return cal.dataset.freq_min(), cal.dataset.freq_max()

    # ---------------------------------------------------------------- sweep
    def is_sweeping(self) -> bool:
        return self.worker.isRunning()

    def start_sweep(self) -> None:
        if not self.is_connected():
            raise IOError("VNA not connected")
        if self.worker.isRunning():
            raise RuntimeError("A sweep is already running")
        self._failed = False
        self._started = time.time()
        self.app.data11, self.app.data21 = [], []
        self._timer.start()
        self.worker.start()

    def stop_sweep(self) -> None:
        self.worker.quit()

    def settings_dict(self) -> dict:
        sw = self.app.sweep
        return {
            "start_hz": sw.start,
            "stop_hz": sw.end,
            "points": sw.points,
            "segments": sw.segments,
            "averages": sw.properties.averages[0]
            if sw.properties.mode == SweepMode.AVERAGE else 1,
            "discard": sw.properties.averages[1]
            if sw.properties.mode == SweepMode.AVERAGE else 0,
            "calibration": self.app.calibration.source
            if self.app.calibration.isCalculated else "",
            "device": self.app.vna.name if self.app.vna else "",
        }

    def _on_error(self) -> None:
        self._failed = True
        self._timer.stop()
        self.sweep_failed.emit(self.worker.error_message or "Sweep failed")

    def _on_finished(self) -> None:
        self._timer.stop()
        if self._failed:
            return
        s11 = list(self.app.data11)
        s21 = list(self.app.data21)
        expected = self.worker.sweep.points * self.worker.sweep.segments
        if self.worker._terminate:  # noqa: SLF001
            self.sweep_failed.emit("Sweep stopped")
            return
        if len(s11) != expected or any(
            dp.re == 0.0 and dp.im == 0.0 for dp in self.worker.rawData11
        ):
            self.sweep_failed.emit("Sweep incomplete: not every point was read")
            return
        res = SweepResult(
            s11=s11,
            s21=s21,
            raw11=list(self.worker.rawData11),
            raw21=list(self.worker.rawData21),
            started=self._started,
            finished=time.time(),
            calibrated=self.app.calibration.isCalculated,
            settings=self.settings_dict(),
        )
        self.progress.emit(100.0)
        self.sweep_done.emit(res)


def unique_backup(path: Path) -> Path:
    stamp = time.strftime("%Y%m%d-%H%M%S")
    d = path.parent / "_replaced"
    d.mkdir(exist_ok=True)
    cand = d / f"{path.stem}_{stamp}{path.suffix}"
    i = 1
    while cand.exists():
        cand = d / f"{path.stem}_{stamp}_{i}{path.suffix}"
        i += 1
    return cand


__all__ = [
    "Engine",
    "SweepResult",
    "save_touchstone",
    "rms_diff_db",
    "same_raw",
    "db",
    "unique_backup",
]
