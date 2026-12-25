"""Guided calibration, limits, report and demo mode through the real window.

The simulated analyzer has known error terms, so a calibration made with it can
be checked against the true S-parameters of the part.
"""
import csv
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

os.environ["QT_QPA_PLATFORM"] = "offscreen"
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
TMP = Path(tempfile.mkdtemp())
os.environ["HOME"] = os.environ["USERPROFILE"] = str(TMP)
os.environ["XDG_DATA_HOME"] = os.environ["APPDATA"] = str(TMP / "data")

from PySide6.QtCore import QEventLoop, QTimer  # noqa: E402
from PySide6.QtWidgets import QApplication, QMessageBox  # noqa: E402

app = QApplication([])

from sweeppilot import app as A  # noqa: E402
from sweeppilot import simbench  # noqa: E402
from sweeppilot.engine import Calibration, Touchstone  # noqa: E402
from sweeppilot.plan import parse_plan  # noqa: E402
from sweeppilot.report import build_report  # noqa: E402

popups = []
QMessageBox.warning = staticmethod(lambda *a, **k: popups.append(a[2]))
QMessageBox.information = staticmethod(lambda *a, **k: popups.append(a[2]))
QMessageBox.question = staticmethod(lambda *a, **k: QMessageBox.StandardButton.Yes)
fails = 0


def check(name, ok, extra=""):
    global fails
    print(("PASS " if ok else "FAIL ") + name + (f"  ({extra})" if extra else ""))
    fails += 0 if ok else 1


def pump(ms=100):
    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec()


def run(w, cmd):
    w.command(cmd)
    for _ in range(600):
        if not w.busy():
            return
        pump(50)
    raise TimeoutError(cmd)


def errors(w, out, name, f0):
    """Largest error of a saved file against the true filter."""
    ts = Touchstone(str(out / f"{name}.s2p"))
    ts.load()
    e11 = max(abs(d.z - simbench.bandpass(d.freq, f0)[0]) for d in ts.s11)
    e21 = max(abs(d.z - simbench.bandpass(d.freq, f0)[1]) for d in ts.s21)
    return e11, e21


def hardware_path():
    """Guided calibration through the serial protocol of the fake LiteVNA-64."""
    out = TMP / "cal run"
    ctrl = TMP / "scene.json"

    def attach(part, noise=2e-5):
        ctrl.write_text(json.dumps({"part": part, "noise": noise}))

    attach("filter")
    proc = subprocess.Popen([sys.executable, str(ROOT / "tests" / "fake_litevna.py"), str(ctrl)],
                            stdout=subprocess.PIPE, text=True)
    port = proc.stdout.readline().strip()
    A.load_settings = lambda: dict(A.DEFAULTS, out_dir=str(out), voice=False, speak=False, settle_s=0.0,
                                   start_ghz=0.3, stop_ghz=0.6, auto_connect=False)
    try:
        w = A.MainWindow()
        said = []
        w.speaker.say = lambda text, interrupt=False: said.append(text)
        w.show()
        pump(400)
        w.command("calibrate")
        check("no calibration without a VNA", w.cal is None and "not connected" in said[-1])
        w.port.setCurrentIndex(-1)
        w.port.setEditText(port)
        w.connect_port()
        run(w, "sweep")
        raw11, _ = errors(w, out, "sweep001", 433e6)
        check("uncalibrated reading is visibly wrong", raw11 > 0.2, f"{raw11:.3f}")

        w.command("calibrate")
        check("starts with the short", w.l_name.text() == "short" and "SHORT" in said[-1])
        w.command("skip")
        check("the short can't be skipped", w.cal.index == 0)
        attach("short")
        run(w, "sweep")
        check("then the open", w.l_name.text() == "open")
        run(w, "sweep")  # still the short
        check("sweeping the short twice is caught", w.l_name.text() == "open" and "same as the short" in said[-1])
        attach("open")
        run(w, "sweep")
        run(w, "sweep")  # still the open
        check("an open in place of the load is caught", w.l_name.text() == "load"
              and "doesn't look like a load" in said[-1])
        w.averages.setValue(2)
        w.stop.setValue(0.7)
        attach("load")
        run(w, "sweep")
        check("changed sweep range is refused", w.l_name.text() == "load" and "settings changed" in said[-1])
        w.stop.setValue(0.6)
        run(w, "sweep")
        attach("isolation")
        run(w, "sweep")
        check("then the through", w.l_name.text() == "through")
        run(w, "sweep")  # not connected
        check("a missing through is caught", w.l_name.text() == "through" and "almost nothing" in said[-1])
        attach("through")
        run(w, "sweep")
        cals = list(out.glob("cal_*.cal"))
        check("calibration saved, loaded and announced", w.cal is None and len(cals) == 1
              and w.engine.app.calibration.source == cals[0].name and "in use" in said[-1], w.cal_label.text())
        back = Calibration()
        back.load(str(cals[0]))
        check("file is a complete 2-port NanoVNA-Saver calibration", back.isValid2Port() and back.size() == 201)
        check("standards were not saved as sweeps", not list(out.glob("short*")))
        attach("filter")
        run(w, "sweep")
        e11, e21 = errors(w, out, "sweep002", 433e6)
        check("calibrated reading matches the true part", e11 < 2e-3 and e21 < 2e-3, f"{e11:.1e} {e21:.1e}")
        rows = list(csv.DictReader(open(out / A.LOG_FILE, encoding="utf-8")))
        check("no 'change vs previous' across a calibration change", rows[-1]["change_vs_prev_db"] == "")

        # S11-only calibration, back, cancel
        w.command("calibrate")
        for part in ("short", "open"):
            attach(part)
            run(w, "sweep")
        w.command("back")
        check("back returns to the open", w.l_name.text() == "open")
        run(w, "sweep")
        attach("load")
        run(w, "sweep")
        w.command("skip")
        pump(1100)  # file names have one-second stamps
        w.command("skip")
        cal = w.engine.app.calibration
        check("skipping the through gives an S11-only calibration", cal.isCalculated and not cal.isValid2Port())
        source = cal.source
        w.command("calibrate")
        w.command("stop")
        check("cancel keeps the calibration in use", w.cal is None and w.engine.app.calibration.source == source)

        # a log written by 2.0.0
        log = out / A.LOG_FILE
        old = [r[:17] for r in csv.reader(open(log, encoding="utf-8"))]
        with open(log, "w", newline="", encoding="utf-8") as fh:
            csv.writer(fh).writerows(old)
        attach("filter")
        run(w, "sweep")
        rows = list(csv.reader(open(log, encoding="utf-8")))
        check("older log gets the new columns, rows kept", rows[0] == A.LOG_COLUMNS
              and len(rows) == len(old) + 1 and all(len(r) == len(A.LOG_COLUMNS) for r in rows))
        html = build_report(out)
        check("report without a plan lists the logged files", "3 of 3 sweeps saved" in html)
        w.close()
    finally:
        proc.kill()


def demo_path():
    """The example with limits, on the simulated VNA."""
    A.load_settings = lambda: dict(A.DEFAULTS, voice=False, speak=False, settle_s=0.0, start_ghz=2.4, stop_ghz=6.2,
                                   cal_file="someone's.cal")
    real = A.config_dir() / "settings.json"
    before = real.read_text(encoding="utf-8")
    w = A.MainWindow(demo=True)
    said = []
    w.speaker.say = lambda text, interrupt=False: said.append(text)
    w.show()
    pump(400)
    out = w.out_path()
    check("demo connects by itself, in its own folder", w.engine.is_connected() and out.name == "SweepPilot demo")
    w.command("result")
    check("result before any sweep", said[-1] == "No sweep yet.")
    w.set_plan(parse_plan((ROOT / "examples" / "filter-check.md").read_text(encoding="utf-8")))
    check("procedure settings applied", (w.start.value(), w.stop.value(), w.averages.value()) == (0.3, 0.6, 3))
    w.command("calibrate")
    for _ in range(5):
        run(w, "sweep")
    check("demo calibration", w.engine.app.calibration.isValid2Port())
    check("plan is where it was", w.l_name.text() == "filter_a" and "Connect the filter" in said[-1])
    run(w, "sweep")
    check("pass is shown and said", w.steps[0].verdict == "pass" and "Saved. Pass." in said[-1]
          and "PASS" in w.table.item(0, 3).text(), w.l_status.text())
    w.command("result")
    check("result reads the numbers", "S 1 1 minimum minus" in said[-1] and "433 megahertz" in said[-1], said[-1])
    for _ in range(3):
        run(w, "sweep")
    check("drifted filter fails, with the value spoken", w.steps[3].verdict == "fail"
          and any("Fail. S 2 1 is minus" in t for t in said), [s.verdict for s in w.steps])
    check("a failed limit still saves the file", (out / "filter_d.s2p").exists())
    check("summary names it", "did not pass" in w.l_summary.text() and "filter_d" in w.l_summary.text())
    rows = list(csv.DictReader(open(out / A.LOG_FILE, encoding="utf-8")))
    check("log has verdict and readings", rows[0]["verdict"] == "pass" and rows[-1]["verdict"] == "fail"
          and "S11 min" in rows[-1]["readings"])
    html = (out / "_report.html").read_text(encoding="utf-8")
    n_fail = sum(s.verdict == "fail" for s in w.steps)
    check("report written at the end", f"4 of 4 sweeps saved · {4 - n_fail} passed · {n_fail} failed" in html)
    w.steps[1].description = "<script>x</script>"
    (out / "filter_c.s2p").unlink()
    w.save_session()
    html = build_report(out)
    check("report escapes text and shows a missing file as not checked",
          "<script>x" not in html and "file missing" in html and "1 not checked" in html)
    w.close()
    check("demo leaves the real settings alone", real.read_text(encoding="utf-8") == before)
    r = subprocess.run([sys.executable, "-m", "sweeppilot", "--report", str(out)], cwd=ROOT,
                       capture_output=True, text=True)
    check("--report", r.returncode == 0 and "_report.html" in r.stdout, r.stderr[-200:])
    (TMP / "empty").mkdir()
    r = subprocess.run([sys.executable, "-m", "sweeppilot", "--report", str(TMP / "empty")], cwd=ROOT,
                       capture_output=True, text=True)
    check("--report on an empty folder says why", r.returncode == 1 and "no SweepPilot run" in r.stderr)
    if os.environ.get("KEEP_REPORT"):
        import shutil
        shutil.copytree(out, os.environ["KEEP_REPORT"], dirs_exist_ok=True)


hardware_path()
demo_path()
print(f"popups seen: {popups}")
print("ALL PASSED" if not fails else f"{fails} FAILED")
sys.exit(1 if fails else 0)
