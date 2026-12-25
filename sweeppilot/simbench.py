"""A simulated bench: what an uncorrected VNA would read for a few known parts.

Used by the demo mode and by the tests' fake LiteVNA-64. The analyzer has
one-port error terms (directivity, source match, tracking), a transmission
tracking term and leakage, so an uncalibrated sweep is visibly wrong and a
calibration has something real to correct.
"""
from __future__ import annotations

import cmath
import math
import random

STANDARDS = {  # (S11, S21) seen at the calibration plane
    "short": (-1, 0),
    "open": (1, 0),
    "load": (0, 0),
    "isolation": (0, 0),
    "through": (0, 1),
}


def bandpass(freq: float, f0: float, q: float = 12.0) -> tuple[complex, complex]:
    """S11, S21 of a slightly lossy single-resonator bandpass filter."""
    h = 1 / complex(1, q * (freq / f0 - f0 / freq))
    return 1 - 0.95 * h, 0.93 * h


def analyzer(freq: float, s11: complex, s21: complex, noise: float = 0.0) -> tuple[complex, complex]:
    """Raw readings for a part with the given S-parameters."""
    def turn(delay_s: float) -> complex:
        return cmath.exp(-2j * math.pi * freq * delay_s)

    e00 = 0.06 * turn(0.7e-9)
    e11 = 0.08 * turn(1.1e-9)
    track = 0.85 * turn(1.5e-9)
    raw11 = e00 + track * s11 / (1 - e11 * s11)
    raw21 = 2e-4 * turn(2e-9) + 0.8 * turn(1.9e-9) * s21 / (1 - e11 * s11)
    if noise:
        raw11 += complex(random.gauss(0, noise), random.gauss(0, noise))
        raw21 += complex(random.gauss(0, noise), random.gauss(0, noise))
    return raw11, raw21


def part(name: str, freq: float, f0: float) -> tuple[complex, complex]:
    """A calibration standard by name, otherwise the filter."""
    return STANDARDS[name] if name in STANDARDS else bandpass(freq, f0)
