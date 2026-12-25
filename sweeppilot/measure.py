"""Readings and pass/fail limits for a finished sweep.

A limit is written the way it would be in a test procedure:

    S11 < -10 dB @ 2.4-2.5 GHz
    S21 > -3 dB @ 100 MHz; S21 < -40 dB @ 300-900 MHz
    VSWR < 2 @ 2.45 GHz

Without an ``@`` part the limit covers the whole sweep. Several limits are
separated by ``;``, ``,``, ``and`` or ``<br>``. Limits are inclusive.

A limit whose band was not completely swept can fail, but it can never pass:
it is reported as "not checked".
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass

UNITS = {"hz": 1.0, "khz": 1e3, "mhz": 1e6, "ghz": 1e9}
NUM = r"\d+(?:\.\d+)?"
UNIT = r"[GMk]?Hz"
RANGE_RE = re.compile(
    rf"(?P<lo>{NUM})\s*(?P<ulo>{UNIT})?\s*(?:-|–|—|to|\.\.+)\s*(?P<hi>{NUM})\s*(?P<uhi>{UNIT})\b", re.I)
FREQ_RE = re.compile(rf"(?P<f>{NUM})\s*(?P<u>{UNIT})\b", re.I)
LIMIT_RE = re.compile(
    rf"^\|?(?P<q>S11|S21|VSWR|SWR)\|?\s*(?P<op><=|>=|≤|≥|<|>|below|under|above|over)\s*"
    rf"(?P<v>[-−–+]?{NUM})\s*(?P<unit>dB)?\s*"
    rf"(?:(?:@|at|from|over|in)\s*(?P<band>{NUM}.*))?$", re.I)
SPLIT_RE = re.compile(r"\s*(?:;|,|<br\s*/?>|\band\b)\s*", re.I)
FREQ_TOL = 1.0  # Hz, so rounding of the sweep grid doesn't count as "not covered"


def parse_range(text: str) -> tuple[float, float] | None:
    """First "2.4-6.2 GHz" / "50 MHz to 0.9 GHz" in the text, in Hz."""
    m = RANGE_RE.search(text)
    if not m:
        return None
    hi = float(m["hi"]) * UNITS[m["uhi"].lower()]
    lo = float(m["lo"]) * UNITS[(m["ulo"] or m["uhi"]).lower()]
    return lo, hi


def format_freq(hz: float) -> str:
    for unit, scale in (("GHz", 1e9), ("MHz", 1e6), ("kHz", 1e3)):
        if hz >= scale:
            return f"{hz / scale:.4g} {unit}"
    return f"{hz:.4g} Hz"


@dataclass(frozen=True)
class Limit:
    quantity: str  # S11 | S21 (dB) | VSWR
    upper: bool  # True: value must stay at or below `value`
    value: float
    lo: float | None = None  # Hz; None = whole sweep
    hi: float | None = None

    @property
    def unit(self) -> str:
        return "" if self.quantity == "VSWR" else " dB"

    def __str__(self) -> str:
        text = f"{self.quantity} {'<' if self.upper else '>'} {self.value:g}{self.unit}"
        if self.lo is None:
            return text
        if self.lo == self.hi:
            return f"{text} @ {format_freq(self.lo)}"
        return f"{text} @ {format_freq(self.lo)} to {format_freq(self.hi)}"


@dataclass(frozen=True)
class LimitResult:
    limit: Limit
    status: str  # pass | fail | unchecked
    worst: float | None = None
    freq: float | None = None

    def __str__(self) -> str:
        if self.worst is None:
            return f"{self.limit}: not checked, band not swept"
        at = f"worst {self.worst:.1f}{self.limit.unit} at {format_freq(self.freq)}"
        if self.status == "unchecked":
            return f"{self.limit}: not checked, band only partly swept ({at})"
        return f"{self.limit}: {self.status}, {at}"

    def spoken(self) -> str:
        if self.status == "unchecked":
            return f"{_say_quantity(self.limit.quantity)} limit was not checked, the band was not fully swept"
        return (f"{_say_quantity(self.limit.quantity)} is {say_number(self.worst)}"
                f"{' dB' if self.limit.unit else ''} at {say_freq(self.freq)}")


def parse_limits(text: str) -> tuple[list[Limit], list[str]]:
    """Return (limits, the parts that could not be understood)."""
    limits: list[Limit] = []
    bad: list[str] = []
    for part in SPLIT_RE.split(text.replace("`", "").replace("**", "").strip()):
        if not part or part in {"-", "–", "—", "n/a", "none"}:
            continue
        limit = _parse_one(part)
        if limit:
            limits.append(limit)
        else:
            bad.append(part)
    return limits, bad


def _parse_one(part: str) -> Limit | None:
    m = LIMIT_RE.match(part)
    if not m:
        return None
    quantity = m["q"].upper()
    if quantity == "SWR":
        quantity = "VSWR"
    if quantity == "VSWR" and m["unit"]:
        return None
    value = float(m["v"].replace("−", "-").replace("–", "-"))
    upper = m["op"].lower() in {"<", "<=", "≤", "below", "under"}
    lo = hi = None
    if m["band"]:
        band = m["band"].strip()
        if r := RANGE_RE.fullmatch(band):
            lo, hi = parse_range(r.group(0))
            if hi < lo:
                return None
        elif f := FREQ_RE.fullmatch(band):
            lo = hi = float(f["f"]) * UNITS[f["u"].lower()]
        else:
            return None
    return Limit(quantity, upper, value, lo, hi)


# ---------------------------------------------------------------- readings
def to_db(z: complex) -> float:
    return 20 * math.log10(max(abs(z), 1e-15))


def vswr(z: complex) -> float:
    g = abs(z)
    return (1 + g) / (1 - g) if g < 1 else math.inf


def _curve(quantity: str, s11, s21) -> list[tuple[float, float]]:
    if quantity == "S21":
        return [(d.freq, to_db(d.z)) for d in s21]
    if quantity == "S11":
        return [(d.freq, to_db(d.z)) for d in s11]
    return [(d.freq, vswr(d.z)) for d in s11]


def _at(curve: list[tuple[float, float]], f: float) -> float:
    """Value at f, linear between the two nearest points."""
    if f <= curve[0][0]:
        return curve[0][1]
    for (f0, v0), (f1, v1) in zip(curve, curve[1:]):
        if f0 <= f <= f1:
            if f == f0:
                return v0
            if f == f1 or math.isinf(v0) or math.isinf(v1):
                return v1 if f == f1 else math.inf
            return v0 + (v1 - v0) * (f - f0) / (f1 - f0)
    return curve[-1][1]


def check_limit(limit: Limit, s11, s21) -> LimitResult:
    curve = _curve(limit.quantity, s11, s21)
    if not curve:
        return LimitResult(limit, "unchecked")
    first, last = curve[0][0], curve[-1][0]
    lo = first if limit.lo is None else limit.lo
    hi = last if limit.hi is None else limit.hi
    covered = lo >= first - FREQ_TOL and hi <= last + FREQ_TOL
    a, b = max(lo, first), min(hi, last)
    if a > b + FREQ_TOL:
        return LimitResult(limit, "unchecked")
    # the band edges usually fall between two sweep points
    pts = [(f, v) for f, v in curve if a <= f <= b] + [(a, _at(curve, a)), (b, _at(curve, b))]
    freq, worst = (max if limit.upper else min)(pts, key=lambda p: p[1])
    ok = worst <= limit.value if limit.upper else worst >= limit.value
    status = "fail" if not ok else ("pass" if covered else "unchecked")
    return LimitResult(limit, status, worst, freq)


def verdict(results: list[LimitResult]) -> str:
    """One word for a list of limit results ("" when there are none)."""
    states = {r.status for r in results}
    for s in ("fail", "unchecked", "pass"):
        if s in states:
            return s
    return ""


@dataclass(frozen=True)
class Readings:
    s11_min: float
    s11_freq: float
    s11_band: tuple[float, float] | None  # around the minimum, where S11 <= -10 dB
    s21_max: float
    s21_freq: float

    def __str__(self) -> str:
        text = f"S11 min {self.s11_min:.1f} dB @ {format_freq(self.s11_freq)}"
        if self.s11_band:
            lo, hi = self.s11_band
            text += f" (≤ -10 dB {format_freq(lo)} to {format_freq(hi)})"
        return f"{text} · S21 max {self.s21_max:.1f} dB @ {format_freq(self.s21_freq)}"

    def spoken(self) -> str:
        text = (f"S 1 1 minimum {say_number(self.s11_min)} dB at {say_freq(self.s11_freq)}. ")
        if self.s11_band:
            text += f"Bandwidth {say_freq(self.s11_band[1] - self.s11_band[0])}. "
        return text + f"S 2 1 maximum {say_number(self.s21_max)} dB at {say_freq(self.s21_freq)}."


def readings(s11, s21) -> Readings:
    c11, c21 = _curve("S11", s11, s21), _curve("S21", s11, s21)
    i = min(range(len(c11)), key=lambda k: c11[k][1])
    f21, v21 = max(c21, key=lambda p: p[1])
    return Readings(c11[i][1], c11[i][0], _band_below(c11, i, -10.0), v21, f21)


def _band_below(curve, i: int, level: float) -> tuple[float, float] | None:
    """Where the curve crosses `level` on each side of point i."""
    if curve[i][1] > level:
        return None

    def edge(step: int) -> float:
        k = i
        while 0 <= k + step < len(curve):
            (f0, v0), (f1, v1) = curve[k], curve[k + step]
            if v1 > level:
                return f0 + (f1 - f0) * (level - v0) / (v1 - v0)
            k += step
        return curve[k][0]  # still below the level at the end of the sweep

    return edge(-1), edge(1)


# ------------------------------------------------------------------ speech
def _say_quantity(q: str) -> str:
    return {"S11": "S 1 1", "S21": "S 2 1", "VSWR": "V S W R"}[q]


def say_number(v: float) -> str:
    if math.isinf(v):
        return "infinite"
    return f"{'minus ' if round(v, 1) < 0 else ''}{abs(v):.1f}"


def say_freq(hz: float) -> str:
    n, unit = format_freq(hz).split()
    return f"{n} {({'GHz': 'gigahertz', 'MHz': 'megahertz', 'kHz': 'kilohertz', 'Hz': 'hertz'})[unit]}"
