"""Plan parser checks on real procedure formats."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from sweeppilot.plan import numbered_plan, parse_plan, speakable  # noqa: E402
from sweeppilot.voice import match_command  # noqa: E402

F = ROOT / "tests" / "fixtures"
fails = 0


def check(name, ok, extra=""):
    global fails
    print(("PASS " if ok else "FAIL ") + name + (f"  ({extra})" if extra else ""))
    fails += 0 if ok else 1


p = parse_plan((F / "rotation.md").read_text(encoding="utf-8"))
check("rotation: 25 steps in order", [s.name for s in p.steps][:3] == ["calempty", "cal0s0", "cal0s45"] and len(p.steps) == 25)
check("rotation: description from 'What to do' + Turntable",
      p.steps[1].description == "Seat CAL-0, arrow toward the triangle · Turntable 0°", p.steps[1].description)
check("rotation: no warnings", not p.warnings, p.warnings)

p = parse_plan((F / "mixed-formats.md").read_text(encoding="utf-8"))
names = [s.name for s in p.steps]
check("mixed formats: comma list expands to 8 files", names[1:9] == ["wb0", "wb22", "wb45", "wb67", "wb90", "wb112", "wb135", "wb157"])
check("mixed formats: turntable list paired + unit added", p.steps[2].description == "Blank, seated once · Turntable 22.5°", p.steps[2].description)
check("mixed formats: two file columns -> a then b", names[9:11] == ["ua0a", "ua0b"])
check("mixed formats: b step says turn to", p.steps[10].description.startswith("Turn to 45°"), p.steps[10].description)
check("mixed formats: '(saved as ...)' note keeps planned name", "r135a" in names and "135a" not in names)
check("mixed formats: group from bold Part line", p.steps[9].group == "Part B, piece 2S-A", p.steps[9].group)
check("mixed formats: prose names offered", p.mentioned == ["wb0z", "wb45z", "wempty2"], p.mentioned)

p = parse_plan("kempty\n2. k445 - tile + strip at 45\nk4135: turntable 135\n\n- kground\tground tile alone")
check("line mode", [s.name for s in p.steps] == ["kempty", "k445", "k4135", "kground"]
      and p.steps[3].description == "ground tile alone")
p = parse_plan("| # | File |\n|---|---|\n| 1 | a1 |\n| 2 | A1 |\n| 3 | b?x |")
check("duplicate names (case-insensitive) warned", any("same file name" in w for w in p.warnings), p.warnings)
p = numbered_plan("ang", 100, 1, 3, "next angle")
check("numbered: ang001..ang100", p.steps[0].name == "ang001" and p.steps[-1].name == "ang100")
check("speakable", speakable("Turn to 45° · same seating") == "Turn to 45 degrees. same seating")

for text, want in [("sweep", "sweep"), ("okay run sweep", "sweep"), ("redo", "redo"), ("go back", "back"),
                   ("hey skip", "skip"), ("pause listening", "pause"), ("sweep sweep", None), ("hello", None)]:
    check(f"voice phrase '{text}' -> {want}", match_command(text) == want)
print("ALL PASSED" if not fails else f"{fails} FAILED")
sys.exit(1 if fails else 0)
