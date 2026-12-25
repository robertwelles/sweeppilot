"""A simulated VNA for trying SweepPilot without hardware (``--demo``).

It implements NanoVNA-Saver's VNA driver interface, so everything after the
serial port (sweep worker, averaging, calibration, file output) is the real
code. The part on the bench is a bandpass filter that drifts 1 % lower with
every step; during a guided calibration it is the standard being asked for.
"""
from __future__ import annotations

import threading
import time

from NanoVNASaver.Hardware.VNA import VNA
from NanoVNASaver.utils import Version

from . import simbench


class DemoPort:
    """The part of a serial interface the VNA base class touches."""

    port = "demo"
    comment = "Simulated VNA"

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.is_open = True

    def open(self) -> None:
        self.is_open = True

    def close(self) -> None:
        self.is_open = False


class DemoVNA(VNA):
    name = "Simulated VNA"
    valid_datapoints = (201, 51, 101, 401, 801, 1601)
    sweep_points_max = 1601
    sweep_max_freq_hz = 6.3e9

    def __init__(self, iface: DemoPort) -> None:
        super().__init__(iface)
        self.part = "filter"
        self.step = 0
        self._freqs: list[int] = []
        self._data: list[tuple[complex, complex]] = []

    def read_fw_version(self) -> Version:
        return Version.parse("1.0.0")

    def init_features(self) -> None:
        self.features.add("Customizable data points")

    def _centre(self) -> float:
        lo, hi = self._freqs[0], self._freqs[-1]
        f0 = next((f for f in (433e6, 2.45e9) if lo < f < hi), (lo + hi) / 2)
        return f0 * (1 - 0.01 * (self.step % 20))

    def setSweep(self, start, stop) -> None:  # noqa: N802
        n = self.datapoints
        self._freqs = [round(start + (stop - start) * i / (n - 1)) for i in range(n)]
        f0 = self._centre()
        self._data = [simbench.analyzer(f, *simbench.part(self.part, f, f0), noise=1e-4)
                      for f in self._freqs]
        time.sleep(0.25)

    def readValues(self, value) -> list[complex]:  # noqa: N802
        if value == "frequencies":
            return [complex(f) for f in self._freqs]
        return [d[1 if value == "data 1" else 0] for d in self._data]
