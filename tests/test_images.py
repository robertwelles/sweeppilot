"""Bench pictures: the panel shows with bench_images/**/<step name>.png and follows the step.

Uses a 61-step procedure (tests/fixtures/pictures.md) and pictures in a temp bench_images folder.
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
os.environ["HOME"] = str(TMP)
os.environ["XDG_DATA_HOME"] = str(TMP / "data")

from PySide6.QtCore import QEventLoop, QTimer  # noqa: E402
from PySide6.QtGui import QColor, QImage  # noqa: E402
from PySide6.QtWidgets import QApplication, QMessageBox  # noqa: E402

app = QApplication([])

from sweeppilot import app as A  # noqa: E402
from sweeppilot.plan import parse_plan  # noqa: E402
from tests.test_engine import make_cal  # noqa: E402

QMessageBox.warning = staticmethod(lambda *a, **k: None)
QMessageBox.information = staticmethod(lambda *a, **k: None)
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


def wait_idle(w, timeout=30):
    loop = QEventLoop()
    t = QTimer()
    t.setInterval(50)
    t.timeout.connect(lambda: (not w.busy()) and loop.quit())
    t.start()
    QTimer.singleShot(timeout * 1000, loop.quit)
    loop.exec()
    t.stop()


def main():
    out = TMP / "sweeps"
    out.mkdir()
    pics = TMP / "pics"
    (pics / "set1").mkdir(parents=True)
    plan = parse_plan((ROOT / "tests" / "fixtures" / "pictures.md").read_text(encoding="utf-8"))
    for st in plan.steps[:6]:  # pictures for the first 6 steps only
        img = QImage(160, 90, QImage.Format.Format_RGB32)
        img.fill(QColor("#336699"))
        img.save(str(pics / "set1" / f"{st.name}.png"))
    A.image_dirs = lambda out_dir: [pics]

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
        pump(400)
        w.port.setEditText(port)
        w.connect_port()
        check("no plan: picture panel hidden", w.bench_win.isHidden())
        w.set_plan(plan)
        check("plan: 61 steps", len(w.steps) == 61, str(len(w.steps)))
        check("step 1 is empty", w.steps[0].name == "empty")
        check("panel shows with empty.png", (not w.bench_win.isHidden())
              and w.bench_win.path is not None and w.bench_win.path.name == "empty.png", str(w.bench_win.path))
        check("picture is drawn", w.bench_win.pic.pixmap() is not None and not w.bench_win.pic.pixmap().isNull())
        w.command("sweep")
        wait_idle(w)
        check("sweep saved empty.s2p", (out / "empty.s2p").exists(), w.l_status.text()[:80])
        check("after sweep: picture follows to dut1s0", w.bench_win.path and w.bench_win.path.name == "dut1s0.png",
              str(w.bench_win.path))
        w.command("skip")
        check("skip: dut1s45 picture", w.bench_win.path and w.bench_win.path.name == "dut1s45.png")
        w.command("back")
        check("back: dut1s0 picture", w.bench_win.path and w.bench_win.path.name == "dut1s0.png")
        w.cur = 10
        w.refresh()
        check("step without a picture: window says so", w.bench_win.path is None
              and "No picture" in w.bench_win.pic.text())
        w.cb_images.setChecked(False)
        check("unticking hides the window", w.bench_win.isHidden())
        w.cur = 2
        w.refresh()
        check("unticked: stays hidden", w.bench_win.isHidden())
        w.cb_images.setChecked(True)
        check("ticking again shows the current picture", (not w.bench_win.isHidden())
              and w.bench_win.path.name == "dut1s45.png")
        w.close()
    finally:
        proc.terminate()
    print("ALL PASSED" if not fails else f"{fails} FAILED")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
