"""Drive the real SweepPilot window (offscreen) through a whole plan.

Fake LiteVNA-64 -> Connect -> load cal -> paste a 25-step rotation procedure ->
sweep every step with keyboard, voice-command and button paths, redo, skip,
back, stale-sweep guard, quick mode, resume file and log.
"""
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
os.environ["HOME"] = str(TMP)  # settings / models go to a throwaway home
os.environ["XDG_DATA_HOME"] = str(TMP / "data")

from PySide6.QtCore import QEventLoop, Qt, QTimer  # noqa: E402
from PySide6.QtGui import QKeyEvent  # noqa: E402
from PySide6.QtWidgets import QApplication, QMessageBox  # noqa: E402

app = QApplication([])

from sweeppilot import app as A  # noqa: E402
from sweeppilot.plan import parse_plan  # noqa: E402
from tests.test_engine import make_cal  # noqa: E402

# never block on dialogs
popups = []
QMessageBox.warning = staticmethod(lambda *a, **k: popups.append(("warning", a[2] if len(a) > 2 else "")))
QMessageBox.information = staticmethod(lambda *a, **k: popups.append(("info", a[2] if len(a) > 2 else "")))
QMessageBox.question = staticmethod(lambda *a, **k: QMessageBox.StandardButton.Yes)

fails = 0


def check(name, ok, extra=""):
    global fails
    print(("PASS " if ok else "FAIL ") + name + (f"  ({extra})" if extra else ""))
    fails += 0 if ok else 1


def wait_idle(w, timeout=30):
    loop = QEventLoop()
    t = QTimer()
    t.setInterval(50)
    t.timeout.connect(lambda: (not w.busy()) and loop.quit())
    t.start()
    QTimer.singleShot(timeout * 1000, loop.quit)
    loop.exec()
    t.stop()


def pump(ms=100):
    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec()


def main():
    out = TMP / "sweeps"
    out.mkdir()
    ctrl = TMP / "scene.json"
    ctrl.write_text(json.dumps({"tag": False}))
    proc = subprocess.Popen([sys.executable, str(ROOT / "tests" / "fake_litevna.py"), str(ctrl)],
                            stdout=subprocess.PIPE, text=True)
    port = proc.stdout.readline().strip()
    cal = out / "bench.cal"
    make_cal(str(cal), 2_400_000_000, 6_200_000_000, 201)

    def settings():
        s = dict(A.DEFAULTS)
        s.update(out_dir=str(out), cal_file=str(cal), voice=False, speak=False, start_ghz=2.4, stop_ghz=6.2,
                 settle_s=0.0, last_port=port, averages=3)
        return s

    A.load_settings = settings
    try:
        w = A.MainWindow()
        w.show()
        pump(400)  # startup()
        check("calibration auto-loaded", w.engine.app.calibration.isCalculated, w.cal_label.text())
        w.port.setEditText(port)
        w.port.setCurrentIndex(-1)
        w.port.setEditText(port)
        w.connect_port()
        check("connected to fake LiteVNA-64", w.engine.is_connected(), w.dev_label.text())
        check("points list from driver, 201 selected", w.points.currentData() == 201)

        # quick mode (no plan)
        w.command("sweep")
        wait_idle(w)
        check("quick mode saves sweep001.s2p", (out / "sweep001.s2p").exists(), w.l_status.text()[:80])
        w.command("sweep")
        wait_idle(w)
        check("quick mode next number sweep002", (out / "sweep002.s2p").exists())

        # load the rotation plan
        plan = parse_plan((ROOT / "tests" / "fixtures" / "rotation.md").read_text(encoding="utf-8"))
        w.set_plan(plan)
        check("plan loaded: 25 steps", len(w.steps) == 25)
        check("card shows step 1 calempty", w.l_name.text() == "calempty" and "STEP 1 / 25" in w.l_count.text())

        # step 1 via Space key on the main window
        QApplication.sendEvent(w, QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_Space, Qt.KeyboardModifier.NoModifier))
        wait_idle(w)
        check("Space sweeps & saves calempty.s2p", (out / "calempty.s2p").exists())
        check("advanced to step 2", w.cur == 1 and w.l_name.text() == "cal0s0")

        # step 2 via a voice command (as the recogniser would emit it)
        from sweeppilot.voice import VoiceListener
        vl = VoiceListener(TMP, 0.7)
        got = []
        vl.command.connect(lambda c, t: (got.append(c), w.on_voice(c, t)))
        vl.handle_result({"text": "okay run sweep", "result": [{"word": "okay", "conf": 0.95},
                          {"word": "run", "conf": 0.9}, {"word": "sweep", "conf": 0.97}]})
        wait_idle(w)
        check("voice 'okay run sweep' -> cal0s0.s2p", (out / "cal0s0.s2p").exists() and got == ["sweep"])
        vl.handle_result({"text": "sweep", "result": [{"word": "sweep", "conf": 0.4}]})
        pump(200)
        check("low-confidence 'sweep' ignored", not (out / "cal0s45.s2p").exists() and w.cur == 2)
        vl.handle_result({"text": "[unk] sweep", "result": [{"word": "sweep", "conf": 0.99}]})
        pump(200)
        check("'[unk] sweep' (chatter) ignored", w.cur == 2)

        # stale guard: make the fake return identical data -> engine must not save
        prev = w.prev_res
        orig = w.engine._on_finished

        def stale_finish():
            w.engine.app.data11 = list(prev.s11)
            w.engine.app.data21 = list(prev.s21)
            w.engine.worker.rawData11 = list(prev.raw11)
            w.engine.worker.rawData21 = list(prev.raw21)
            orig()

        w.engine.worker.signals.finished.disconnect()
        w.engine.worker.signals.finished.connect(stale_finish)
        w.command("sweep")
        wait_idle(w)
        pump(300)
        wait_idle(w)
        check("identical-to-previous sweep is NOT saved (stale-sweep guard)",
              not (out / "cal0s45.s2p").exists() and "previous sweep twice" in w.l_status.text(),
              w.l_status.text()[:90])
        w.engine.worker.signals.finished.disconnect()
        w.engine.worker.signals.finished.connect(orig)

        # redo last (cal0s0) -> old copy backed up
        w.command("redo")
        wait_idle(w)
        backups = list((out / "_replaced").glob("cal0s0_*.s2p"))
        check("redo re-sweeps cal0s0 and keeps old copy in _replaced", len(backups) == 1)
        check("redo doesn't move the cursor", w.cur == 2)

        # skip, back
        w.command("skip")
        check("skip marks cal0s45 skipped, moves on", w.steps[2].status == "skipped" and w.cur == 3)
        w.command("back")
        check("back returns to cal0s45", w.cur == 2)

        # the rest by button, changing the scene for the TEST piece
        n = 0
        while w.cur < len(w.steps) and n < 40:
            st = w.steps[w.cur]
            ctrl.write_text(json.dumps({"tag": st.name.startswith("test"), "angle": 45, "amp": 0.002}))
            w.b_sweep.click()
            wait_idle(w)
            n += 1
        names = [s.name for s in plan.steps]
        missing = [nm for nm in names if not (out / f"{nm}.s2p").exists()]
        check("every one of the 25 rows saved", not missing, ", ".join(missing))
        check("all steps marked done", all(s.status == "done" for s in w.steps))
        check("finish summary", "All 25 sweeps saved" in w.l_summary.text(), w.l_summary.text())

        # file content
        txt = (out / "cal135s90.s2p").read_text().splitlines()
        check("s2p: header + 201 lines, 9 columns", txt[0] == "# HZ S RI R 50" and len(txt) == 202
              and len(txt[1].split()) == 9)
        f0 = int(txt[1].split()[0])
        check("s2p starts at 2.4 GHz", f0 == 2_400_000_000)

        # log + session
        rows = (out / "_sweeplog.csv").read_text(encoding="utf-8").splitlines()
        check("log has a header + one row per saved sweep (2 quick + 25 + 1 redo)", len(rows) == 1 + 2 + 25 + 1, str(len(rows)))
        check("log records the step description", "Seat CAL-45" in "".join(rows))
        sess = json.loads((out / "_sweeppilot_session.json").read_text())
        check("session file saved", len(sess["steps"]) == 25)

        # sweeping a finished row again via click
        w._row_clicked(5, 0)
        w.command("sweep")
        wait_idle(w)
        check("click a done row + sweep = re-sweep with backup",
              len(list((out / "_replaced").glob("cal45s0_*.s2p"))) == 1)

        # resume prompt on a fresh window
        for s in w.steps[20:]:
            s.status = "pending"
        w.cur = 20
        w.save_session()
        w.close()
        w2 = A.MainWindow()
        pump(500)
        check("new window offers to resume an unfinished plan", len(w2.steps) == 25 and w2.cur == 20)
        w2.close()

        # settings sanity
        w3 = A.MainWindow()
        pump(300)
        w3.stop.setValue(6.2)
        w3.start.setValue(6.3)
        try:
            w3.apply_settings()
            check("start>stop rejected", False)
        except ValueError:
            check("start>stop rejected", True)
        w3.close()
    finally:
        proc.kill()
    print(f"popups seen: {popups}")
    print("ALL PASSED" if not fails else f"{fails} FAILED")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
