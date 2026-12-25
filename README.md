[![tests](../../actions/workflows/tests.yml/badge.svg)](../../actions/workflows/tests.yml)
![Python 3.12](https://img.shields.io/badge/python-3.12-blue)
![License: GPL-3.0](https://img.shields.io/badge/license-GPL--3.0-green)
![Platform: Windows | Linux | macOS](https://img.shields.io/badge/platform-Windows%20%7C%20Linux%20%7C%20macOS-lightgrey)

# SweepPilot

**Hands-free, procedure-driven sweeping for NanoVNA-family vector network analyzers.**

Say **"sweep"** (or press Space). The VNA sweeps, the Touchstone file is saved
under the next name in your test procedure, and SweepPilot reads out the next
step. No clicking, no Save dialog, no typing file names, so your hands stay on
the fixture.

![SweepPilot during a 25-step turntable procedure: current step, sweep button, live S21/S11 against the previous sweep, and the plan with saved files](docs/sweeppilot-main.png)

<p align="center"><img src="docs/how-it-works.svg" alt="Procedure to plan to voice command to NanoVNA-Saver engine to saved Touchstone file" width="100%"></p>

SweepPilot is built on the engine of [NanoVNA-Saver](https://github.com/NanoVNA-Saver/nanovna-saver)
v0.7.3. It uses the same device drivers, sweep worker, calibration and Touchstone
writer, so its measurements are the same as NanoVNA-Saver's. What it adds is
everything around the sweep that makes long bench sessions reliable.

## Why

Characterising a device often means dozens of sweeps: every angle on a
turntable, every setting of a fixture, before-and-after pairs. In NanoVNA-Saver
each one is *sweep → File → Save → type a name → OK*, while your hands are busy
with the device under test. Files get misnamed, skipped or saved twice, and a
USB hiccup can silently save a stale sweep.

## Features

- **Procedure in, files out.** Paste a markdown procedure. Every table with a
  *File* / *Save as* column becomes the ordered list of sweeps, and the other
  columns ("What to do", "Turntable", …) become the spoken instructions.
  - Ranges like `wb0, wb22, … wb157` paired with `0, 22.5, … 157.5°` expand into one sweep each.
  - Rows with two file columns (`ua0a … turn to 45° … ua0b`) become two steps.
  - File names that only appear in the prose are offered so they don't get lost.
  - Plain text works too: one file name per line, optionally followed by what to do.
  - No plan? Sweeps are saved as `sweep001`, `sweep002`, … or as a numbered series.
- **Settings from the procedure.** A `Settings:` line or heading (range, points,
  segments, averaging, `.cal` file) is offered when the plan is loaded.
- **Pass/fail limits.** Add a *Limit* column with entries like
  `S11 < -10 dB @ 2.4-2.5 GHz`. Each sweep is checked, and the result is spoken
  with the worst value and its frequency. See [Limits](#limits).
- **Guided calibration.** Say "calibrate" and SweepPilot asks for short, open,
  load, isolation and through in turn. It saves a NanoVNA-Saver `.cal` file and
  uses it. It notices when a standard was not swapped before the sweep.
- **Run report.** `_report.html` in the data folder lists every step with its
  readings, limit results and plots.
- **Offline voice control** ([Vosk](https://alphacephei.com/vosk/)) that only
  knows the commands below, so bench chatter is ignored. Spoken prompts read the
  next step aloud; the mic is muted while the computer talks.
- **Bench pictures.** Put `<file name>.png` in `bench_images/` and it is shown
  for that step, following every sweep, skip and back.
- **Data-safety checks**
  - *Stale-sweep guard*: if the VNA returns exactly the previous sweep, it
    re-sweeps once, then refuses to save and tells you to check the USB.
  - Every saved file is read back to confirm all points were written.
  - *Change vs previous sweep* (dB) after each save, and the plots overlay the
    previous sweep, so you can see the DUT actually changed.
  - Warning when the sweep range is outside the calibration file's band.
  - Nothing is ever overwritten: an existing file is moved to `_replaced/` with a timestamp.
  - End-of-run report lists any step that was not saved.
- **Bench log and resume.** `_sweeplog.csv` records time, step, file,
  instructions, sweep settings, calibration and change vs previous. Progress is
  saved, so a crash or closed window can pick up where it left off.
- **Every VNA NanoVNA-Saver supports**: NanoVNA (V1, H, H4, F, V2), LiteVNA-64,
  SV4401A / SV6301A, JNCRadio VNA 3G, AVNA, TinySA.

## Commands

| Say | Key | Does |
|---|---|---|
| "sweep", "run sweep", "okay sweep" | Space / Enter | Sweep and save the current step |
| "redo", "again" | R | Sweep the last saved step again (old file kept in `_replaced/`) |
| "skip" | S | Mark this step skipped, go on |
| "go back", "back" | B | Previous step |
| "repeat", "what's next" | | Read the current step aloud |
| "status" | | "12 of 25 done" |
| "result" | | Read out the last sweep: S11 minimum, -10 dB bandwidth, S21 maximum, limits |
| "calibrate" | | Start the guided calibration |
| "stop", "cancel" | Esc | Cancel the countdown or the running sweep |
| "pause listening" / "resume listening" | | Ignore everything except "resume listening" |

Click any row to jump there; double-click a file name or instruction to edit it.
*Insert / Delete / ▲ ▼ / Mark pending* edit the plan.

## Try it without a VNA

```bash
python -m sweeppilot --demo
```

This connects a simulated VNA with a bandpass filter attached. Load
[`examples/filter-check.md`](examples/filter-check.md), calibrate and sweep.
Demo files go to `Documents/SweepPilot demo`, and your settings are not changed.

## Install

### Windows

1. Download or clone this repository.
2. Double-click **`install.bat`**. It creates a private Python 3.12 environment
   (via [uv](https://github.com/astral-sh/uv), avoiding Anaconda's Qt DLL
   conflicts), installs the libraries, downloads the offline speech model
   (~40 MB) and adds a SweepPilot shortcut to the desktop and Start menu.
3. Close NanoVNA-Saver (only one program can use the VNA's port), plug in the
   VNA and start SweepPilot. With exactly one VNA plugged in, it connects by itself.

`SweepPilot.bat` starts it with a console showing the log. Run `install.bat`
again any time to update or repair.

### Linux / macOS

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt   # needs PortAudio (e.g. apt install libportaudio2)
python -m sweeppilot --fetch-model
python -m sweeppilot
```

## Running a test

1. Set the sweep range, points, averaging and (optionally) load a NanoVNA-Saver
   `.cal` file, and choose the data folder. Settings are remembered.
2. Press **Paste plan** (or **Load plan…**) with your procedure, for example
   [`examples/rotation-procedure.md`](examples/rotation-procedure.md).
3. The big card shows the step: file name, what to do, what's next.
4. Set up the bench and say **"sweep"**. After a short step-back delay it
   beeps, sweeps, saves `name.s2p` (or `.s1p`), beeps twice and reads the next step.
5. At the end it tells you whether every step was saved.

## Limits

| Limit | Meaning |
|---|---|
| `S11 < -10 dB @ 2.4-2.5 GHz` | at or below -10 dB everywhere in the band |
| `S21 > -3 dB @ 100 MHz` | at one frequency, interpolated between points |
| `VSWR < 2` | over the whole sweep |
| `S21 > -1 dB @ 433 MHz; S21 < -40 dB @ 0.8-1 GHz` | several limits |

A sweep that fails is still saved, and the plan moves on; say "redo" to repeat it.
If the sweep does not cover the whole band, the result is "not checked", never a
pass. A limit that can't be read gives a warning when the plan is loaded.
Limits checked without a calibration are marked as such.

## Calibration

Set the sweep range first, then press **Calibrate…** or say "calibrate". Each
standard is measured with "sweep". "Back" repeats the previous one, "stop"
cancels. "Skip" at isolation leaves out the leakage correction, and "skip" at
through makes an S11-only calibration. Standards are treated as ideal, as in
NanoVNA-Saver's default. The file is saved in the data folder.

To make a report for an earlier run: `python -m sweeppilot --report <folder>`.

## Same measurements as NanoVNA-Saver

`vendor/NanoVNASaver` is NanoVNA-Saver v0.7.3 (commit `e2785672`), byte-for-byte,
except `__init__.py`, which no longer imports the GUI. SweepPilot calls its:

- device detection and drivers (`Hardware/`),
- `SweepWorker`: segments, averaging with outlier discarding, retries,
- `Calibration`: the same `.cal` loading and error correction with ideal standards,
- `Touchstone` writer: the same file as *File → Save 2-port file*.

The tests check this: calibrated data equals NanoVNA-Saver's
`correct11/correct21` applied to the raw sweep, and the saved file is identical
to NanoVNA-Saver's exporter output.

## Tests

`tests/fake_litevna.py` is a fake LiteVNA-64 that speaks the real USB binary
protocol on a pseudo-terminal (Linux/macOS), so the whole app can be tested
without hardware.

```bash
python tests/test_plan.py     # procedure parsing and voice phrases (runs anywhere)
python tests/test_measure.py  # limits, readings, settings in a procedure
QT_QPA_PLATFORM=offscreen python tests/test_engine.py   # detection, sweeps, averaging, calibration, file output
QT_QPA_PLATFORM=offscreen python tests/test_gui.py      # drives the real window through a 25-step plan
QT_QPA_PLATFORM=offscreen python tests/test_images.py   # bench pictures follow the steps
QT_QPA_PLATFORM=offscreen python tests/test_workflow.py # guided calibration against known error terms, limits, report, demo
```

## Project layout

```
sweeppilot/   app.py (window), engine.py (NanoVNA-Saver wrapper), plan.py (procedure parser),
              measure.py (limits and readings), calibrate.py (guided calibration), report.py (HTML report),
              voice.py (offline commands), speech.py (spoken prompts and beeps),
              demo.py and simbench.py (simulated VNA)
tests/        fake LiteVNA-64 and test suites
vendor/       NanoVNA-Saver v0.7.3 engine (GPL-3.0)
examples/     sample procedures
```

## Troubleshooting

- **"Connect failed"**: close NanoVNA-Saver, unplug/replug, press *Rescan*. You can also type the port (e.g. `COM8`, `/dev/ttyACM0`).
- **Voice doesn't react**: check the mic bar moves when you talk, pick the right default microphone, or lower *Confidence needed*.
- **Space does nothing**: the cursor is in a text box; click the step card or the plan table.
- Log file: `%APPDATA%\SweepPilot\sweeppilot.log` (Windows) or `~/.local/share/SweepPilot/sweeppilot.log`.

## License

GPL-3.0, because it includes NanoVNA-Saver (GPL-3.0, © Rune B. Broberg and the
NanoVNA-Saver authors; see `vendor/licenses/`).
