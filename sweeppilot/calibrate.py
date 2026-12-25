"""Guided calibration: the state behind "attach the short, say sweep".

Collects raw sweeps of the standards in the same order as NanoVNA-Saver's
calibration assistant and builds NanoVNA-Saver's own Calibration object, so the
saved ``.cal`` file also loads there.

Each sweep is compared with the earlier ones to catch the usual mistake of
sweeping before swapping the standard. The first suspicious sweep is refused;
a second one in a row is taken as intended and kept.
"""
from __future__ import annotations

import time
from dataclasses import dataclass
from statistics import median

from .engine import Calibration, Datapoint


@dataclass(frozen=True)
class Standard:
    key: str
    instruction: str


STANDARDS = (
    Standard("short", "Attach the SHORT to port 1 (CH0)"),
    Standard("open", "Attach the OPEN to port 1 (CH0)"),
    Standard("load", "Attach the LOAD to port 1 (CH0)"),
    Standard("isolation", "Leave the LOAD on port 1 and put a second load on port 2 (CH1) if you have one"),
    Standard("through", "Connect port 1 to port 2 with the THROUGH"),
)


class GuidedCal:
    def __init__(self) -> None:
        self.index = 0
        self.raw: dict[str, tuple[list[Datapoint], list[Datapoint]]] = {}
        self._refused = ""  # standard whose last sweep was refused

    @property
    def done(self) -> bool:
        return self.index >= len(STANDARDS)

    @property
    def current(self) -> Standard:
        return STANDARDS[self.index]

    def accept(self, raw11: list[Datapoint], raw21: list[Datapoint]) -> str:
        """Take a sweep of the current standard. Returns "" when it was kept,
        otherwise what looks wrong (and the same standard stays current)."""
        key = self.current.key
        others = [v for k, v in self.raw.items() if k != key]
        if others and [d.freq for d in others[0][0]] != [d.freq for d in raw11]:
            return ("the sweep settings changed since the first standard. "
                    "Change them back, or stop and start the calibration again")
        problem = self._check(key, raw11, raw21)
        if problem and self._refused != key:
            self._refused = key
            return problem
        self._refused = ""
        self.raw[key] = (list(raw11), list(raw21))
        self.index += 1
        return ""

    def skip(self) -> bool:
        """Skip isolation (no leakage correction) or the through (S11 only)."""
        key = self.current.key
        if key not in ("isolation", "through"):
            return False
        self.raw.pop(key, None)
        self._refused = ""
        self.index += 1
        return True

    def back(self) -> None:
        self.index = max(0, self.index - 1)
        self._refused = ""

    def _check(self, key: str, raw11, raw21) -> str:
        def apart(a, b) -> float:
            return median(abs(x.z - y.z) for x, y in zip(a, b))

        short = self.raw["short"][0] if "short" in self.raw else None
        opened = self.raw["open"][0] if "open" in self.raw else None
        if key == "open" and short and apart(raw11, short) < 0.1:
            return "this sweep looks the same as the short"
        if key == "load" and short and opened:
            # a load lands near the middle between open and short
            half = apart(short, opened) / 2
            if min(apart(raw11, short), apart(raw11, opened)) < half / 2:
                return "this doesn't look like a load, the open or short may still be attached"
        if key == "through":
            through = median(abs(d.z) for d in raw21)
            leak = median(abs(d.z) for d in self.raw["load"][1])
            if through < 10 * leak:
                return "almost nothing arrives at port 2, the through may not be connected"
        return ""

    def build(self, note: str = "") -> Calibration:
        cal = Calibration()
        cal.notes = [f"SweepPilot guided calibration {time.strftime('%Y-%m-%d %H:%M:%S')}"]
        if note:
            cal.notes.append(note)

        def put(name: str, trace: list[Datapoint]) -> None:
            # NanoVNA-Saver treats an exact zero as "not measured"
            cal.insert(name, [d if d.z else Datapoint(d.freq, 1e-12, 0.0) for d in trace])

        for key in ("short", "open", "load"):
            put(key, self.raw[key][0])
        if "through" in self.raw:
            thru11, thru21 = self.raw["through"]
            put("through", thru21)
            put("thrurefl", thru11)
            put("isolation", self.raw["isolation"][1] if "isolation" in self.raw
                else [Datapoint(d.freq, 0.0, 0.0) for d in thru21])
        return cal
