"""Limits, readings and procedure settings: plain numbers, no Qt window."""
import math
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from sweeppilot.measure import check_limit, parse_limits, readings, say_number, verdict  # noqa: E402
from sweeppilot.plan import parse_plan, parse_settings  # noqa: E402

fails = 0


def check(name, ok, extra=""):
    global fails
    print(("PASS " if ok else "FAIL ") + name + (f"  ({extra})" if extra else ""))
    fails += 0 if ok else 1


class P:
    def __init__(self, freq, level_db):
        self.freq, self.z = freq, complex(10 ** (level_db / 20), 0)


def trace(pairs):
    return [P(f * 1e6, v) for f, v in pairs]


def one(text, s11, s21=None):
    limits, bad = parse_limits(text)
    assert len(limits) == 1 and not bad, (limits, bad)
    return check_limit(limits[0], s11, s21 or s11)


# --- reading limits
lims, bad = parse_limits("S11 < -10 dB @ 2.4-2.5 GHz; S21 > −3 dB at 100 MHz<br>VSWR ≤ 2 @ 2450 MHz")
check("three limits, three separators", len(lims) == 3 and not bad, bad)
check("band in Hz", (lims[0].lo, lims[0].hi) == (2.4e9, 2.5e9))
check("unicode minus", lims[1].value == -3 and not lims[1].upper)
check("single frequency", lims[2].lo == lims[2].hi == 2.45e9 and lims[2].quantity == "VSWR")
lims, bad = parse_limits("S11 below -10 dB from 900 MHz to 1.1 GHz and S21 above -1")
check("words, mixed units, no band", len(lims) == 2 and lims[0].lo == 9e8 and lims[0].hi == 1.1e9
      and lims[1].lo is None and not bad, (lims, bad))
for text in ("looks fine", "S11 < -10 dB @ 2.4", "S11 < -10 dB @ 5-4 GHz", "S12 < -10 dB", "VSWR < 2 dB",
             "S11 < -10 dB @ 2.4 GHz roughly"):
    lims, bad = parse_limits(text)
    check(f"not guessed at: {text!r}", not lims and bad)
check("empty and dash cells mean no limit", parse_limits("") == ([], []) and parse_limits("—") == ([], []))

# --- checking limits
t = trace([(100, -5), (200, -20), (300, -12), (400, -3)])
r = one("S11 < -10 dB @ 200-300 MHz", t)
check("pass, worst point reported", r.status == "pass" and r.freq == 300e6 and abs(r.worst + 12) < 1e-9, r)
r = one("S11 < -10 dB @ 200-350 MHz", t)
check("band edge between points is interpolated", r.status == "fail" and r.freq == 350e6
      and abs(r.worst + 7.5) < 1e-9, r)
r = one("S11 < -10 dB @ 240-260 MHz", t)
check("band narrower than one step is still checked", r.status == "pass" and abs(r.worst + 15.2) < 1e-6, r)
check("limit is inclusive", one("S11 < -12 dB @ 300 MHz", trace([(300, -12.0), (400, -3)])).status in ("pass",))
r = one("S11 < 0 dB @ 300-500 MHz", t)
check("partly swept band never passes", r.status == "unchecked", r)
check("partly swept band can fail", one("S11 < -10 dB @ 300-500 MHz", t).status == "fail")
r = one("S11 < 0 dB @ 2 GHz", t)
check("band outside the sweep is not checked", r.status == "unchecked" and r.worst is None, r)
r = one("S21 > -4 dB", t, trace([(100, -1), (200, -3.5), (300, -2)]))
check("lower limit uses S21 and its lowest point", r.status == "pass" and r.freq == 200e6, r)
r = one("VSWR < 2 @ 200 MHz", t)
check("VSWR from S11", r.status == "pass" and abs(r.worst - 1.2222) < 1e-3, r)
r = one("VSWR < 2", trace([(100, 0), (200, -20)]))
check("total reflection is infinite VSWR", r.status == "fail" and math.isinf(r.worst) and "infinite" in r.spoken())
fail, ok, un = (one(x, t) for x in ("S11 < -30 dB", "S11 < 0 dB", "S11 < 0 dB @ 2 GHz"))
check("verdict: fail beats not checked beats pass",
      [verdict(x) for x in ([ok, un, fail], [ok, un], [ok], [])] == ["fail", "unchecked", "pass", ""])

# --- readings
r = readings(t, t)
check("S11 minimum", r.s11_freq == 200e6 and abs(r.s11_min + 20) < 1e-9)
check("-10 dB band interpolated", abs(r.s11_band[0] - 133.333e6) < 1e4 and abs(r.s11_band[1] - 322.222e6) < 1e4,
      r.s11_band)
check("no band when S11 never reaches -10 dB", readings(trace([(1, -3), (2, -5)]), t).s11_band is None)
check("speech has no minus zero", say_number(-0.04) == "0.0" and say_number(-8.2) == "minus 8.2")

# --- settings in a procedure
s = parse_settings("## Settings\n`cal_a.cal`, 2.4–6.2 GHz, Segments 1, averaging 10.\n\n## Procedure\n77 points")
check("settings heading", s == {"start_ghz": 2.4, "stop_ghz": 6.2, "segments": 1, "averages": 10,
                                "cal_file": "cal_a.cal"}, s)
s = parse_settings("Settings: 50 MHz to 0.9 GHz, 201 points, 3 averages, discard 1")
check("settings line", s == {"start_ghz": 0.05, "stop_ghz": 0.9, "points": 201, "averages": 3, "discard": 1}, s)
check("numbers outside settings are ignored", parse_settings("Sweep 1-2 GHz with 5 averages") == {})

# --- limits in a procedure
p = parse_plan("| What to do | Save as | Limit |\n|---|---|---|\n"
               "| A, B | a, b | S11 < -10 dB |\n| C | c | nice shape |\n| D | d | |")
check("limits apply to every file in the row", [x.limits for x in p.steps] == ["S11 < -10 dB"] * 2 + ["nice shape", ""])
check("limits are not read out as instructions", all("S11" not in x.description + x.note for x in p.steps))
check("a limit that can't be read is a warning", len(p.warnings) == 1 and "nice shape" in p.warnings[0], p.warnings)
p = parse_plan((ROOT / "examples" / "filter-check.md").read_text(encoding="utf-8"))
check("filter example", len(p.steps) == 4 and not p.warnings and p.settings["points"] == 201, p.settings)

print("ALL PASSED" if not fails else f"{fails} FAILED")
sys.exit(1 if fails else 0)
