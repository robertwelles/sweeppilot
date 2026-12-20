"""End-to-end: fake LiteVNA-64 on a pty -> NanoVNA-Saver drivers -> .s2p.

Checks that SweepPilot's engine detects the device as NanoVNA-Saver would,
sweeps with averaging, applies a calibration file exactly like NanoVNA-Saver's
own code, and writes byte-for-byte the same Touchstone text.
"""
import cmath
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from PySide6.QtCore import QCoreApplication, QEventLoop, QTimer  # noqa: E402

from sweeppilot import engine as E  # noqa: E402
from NanoVNASaver.Calibration import Calibration  # noqa: E402
from NanoVNASaver.RFTools import Datapoint  # noqa: E402
from NanoVNASaver.Touchstone import Touchstone  # noqa: E402

app = QCoreApplication.instance() or QCoreApplication([])


def start_fake(ctrl: str):
    p = subprocess.Popen([sys.executable, str(ROOT / "tests" / "fake_litevna.py"), ctrl],
                         stdout=subprocess.PIPE, text=True)
    port = p.stdout.readline().strip()
    return p, port


def wait_sweep(eng: E.Engine, timeout=60):
    out = {}
    loop = QEventLoop()
    eng.sweep_done.connect(lambda r: (out.setdefault("r", r), loop.quit()))
    eng.sweep_failed.connect(lambda m: (out.setdefault("err", m), loop.quit()))
    QTimer.singleShot(timeout * 1000, loop.quit)
    eng.start_sweep()
    loop.exec()
    eng.sweep_done.disconnect()
    eng.sweep_failed.disconnect()
    return out


def make_cal(path: str, start: int, stop: int, n: int) -> None:
    """A 2-port calibration in NanoVNA-Saver's own file format."""
    cal = Calibration()
    step = (stop - start) / (n - 1)
    for i in range(n):
        f = round(start + i * step)
        ph = cmath.exp(-2j * cmath.pi * f * 1.2e-9)
        cal.insert("short", [Datapoint(f, (-0.9 * ph).real, (-0.9 * ph).imag)])
        cal.insert("open", [Datapoint(f, (0.92 * ph).real, (0.92 * ph).imag)])
        cal.insert("load", [Datapoint(f, 0.01, 0.002)])
        cal.insert("through", [Datapoint(f, 0.8, 0.1)])
        cal.insert("thrurefl", [Datapoint(f, 0.02, 0.01)])
        cal.insert("isolation", [Datapoint(f, 1e-5, 1e-5)])
    cal.save(path)


def main() -> int:
    tmp = Path(tempfile.mkdtemp())
    ctrl = str(tmp / "scene.json")
    Path(ctrl).write_text(json.dumps({"tag": False}))
    proc, port = start_fake(ctrl)
    fails = 0

    def check(name, ok, extra=""):
        nonlocal fails
        print(("PASS " if ok else "FAIL ") + name + (f"  ({extra})" if extra else ""))
        fails += 0 if ok else 1

    try:
        eng = E.Engine()
        iface = E.Engine.interface_for_port(port)
        check("detected as LiteVNA64 by NanoVNA-Saver's get_comment", iface.comment == "LiteVNA64", iface.comment)
        info = eng.connect_device(iface)
        check("driver is LiteVNA-64", eng.vna.name == "LiteVNA-64", info)
        check("valid points include 201", 201 in eng.valid_points())

        start, stop = 2_400_000_000, 6_200_000_000
        eng.configure(start, stop, 201, 1, averages=3, discard=0)

        # raw sweep
        t0 = time.time()
        r = wait_sweep(eng)
        check("raw sweep finished", "r" in r, r.get("err", f"{time.time()-t0:.1f}s"))
        res = r["r"]
        check("201 points", len(res.s11) == 201 and len(res.s21) == 201)
        check("first/last frequency", res.s11[0].freq == start and res.s11[-1].freq == stop,
              f"{res.s11[0].freq} .. {res.s11[-1].freq}")
        s21db = E.db(res.s21[100].z)
        check("uncalibrated S21 is the raw coupling (~-45 dB)", -47 < s21db < -43, f"{s21db:.1f} dB")

        # calibration exactly as NanoVNA-Saver
        calp = str(tmp / "cal_test.cal")
        make_cal(calp, start, stop, 201)
        txt = eng.load_calibration(calp)
        check("calibration loaded and calculated", eng.app.calibration.isCalculated and eng.app.calibration.isValid2Port(), txt)
        r = wait_sweep(eng)
        res2 = r["r"]
        ref = Calibration()
        ref.load(calp)
        el = ref.cal_element
        el.short_state = el.open_state = el.load_state = "IDEAL"
        el.through_is_ideal = True
        ref.calc_corrections()
        exp21 = [ref.correct21(dp, d11) for dp, d11 in zip(res2.raw21, res2.raw11)]
        exp11 = [ref.correct11(dp) for dp in res2.raw11]
        ok = all(abs(a.z - b.z) < 1e-12 for a, b in zip(exp21, res2.s21)) and all(
            abs(a.z - b.z) < 1e-12 for a, b in zip(exp11, res2.s11))
        check("calibrated data == NanoVNA-Saver Calibration.correct11/21 on the raw data", ok)
        check("fresh sweep differs from previous (not stale)", not E.same_raw(res.raw21, res2.raw21))
        check("stale detector flags an identical copy", E.same_raw(res2.raw21, list(res2.raw21)))

        # Touchstone output identical to NanoVNA-Saver's File > Save
        out = tmp / "kempty.s2p"
        E.save_touchstone(str(out), res2.s11, res2.s21)
        ts = Touchstone(str(tmp / "ref.s2p"))
        ts.sdata[0] = res2.s11
        ts.sdata[1] = res2.s21
        for dp in res2.s11:
            ts.sdata[2].append(Datapoint(dp.freq, 0, 0))
            ts.sdata[3].append(Datapoint(dp.freq, 0, 0))
        same = out.read_text() == ts.saves(4)
        check("s2p text identical to NanoVNA-Saver's exporter", same)
        back = Touchstone(str(out))
        back.load()
        check("s2p reloads with 201 points", len(back.s21) == 201)
        check("header is '# HZ S RI R 50'", out.read_text().splitlines()[0] == "# HZ S RI R 50")

        # a tag appears -> S21 changes
        Path(ctrl).write_text(json.dumps({"tag": True, "f0": 4.7e9, "angle": 45, "amp": 0.002}))
        r = wait_sweep(eng)
        d = E.rms_diff_db(r["r"].raw21, res2.raw21)
        check("tag in pocket changes S21 (rms diff)", d is not None and d > -70, f"{d:.1f} dB")

        # averaging 10 / discard 2 and 2 segments
        eng.configure(start, stop, 101, 2, averages=10, discard=2)
        r = wait_sweep(eng)
        ok = "r" in r and len(r["r"].s21) == 202 and r["r"].settings["averages"] == 10
        check("2 segments x 101 points, averaging 10 discard 2", ok, r.get("err", ""))
        fr = [d.freq for d in r["r"].s21]
        steps = {b - a for a, b in zip(fr, fr[1:])}
        check("segments contiguous, end within one step of stop (Saver rounding)", max(steps) - min(steps) <= 1 and abs(fr[-1] - stop) < max(steps), f"{fr[-1]}")

        eng.disconnect_device()
        check("disconnect", not eng.is_connected())
    finally:
        proc.kill()
    print("ALL PASSED" if not fails else f"{fails} FAILED")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
