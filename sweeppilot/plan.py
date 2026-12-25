"""Turn a pasted test procedure into an ordered list of sweeps.

Understands markdown procedure tables (hand-written or AI-generated), e.g.

    | # | What to do | Turntable | Save as |
    |---|---|---|---|
    | 1 | Pocket empty | 0° | calempty |
    | 2–9 | Blank, seated once | 0, 22.5, 45, ... 157.5° | rb0, rb22, ..., rb157 |
    | 10–11 | 1 | 0° | ua0a | 45° | ua0b | 0 / 67.5° |     (two files per row)

* Any column headed File / Files / Save as / Saved as / Filename / Name holds
  file names. A row with two file columns becomes two sweeps; the cells
  between them describe the second one ("Turn to 45°").
* A cell with a comma list of N names becomes N sweeps; other cells in that
  row with N comma items are paired up with them.
* Notes like ``r135a (saved as `135a`)`` keep the planned name (r135a).
* A heading or bold line above a table ("**Part B, piece 2S-A:**") becomes the
  group label shown with each step.
* A Limit / Limits / Pass if / Spec column holds pass/fail limits for every
  sweep in that row, e.g. ``S11 < -10 dB @ 2.4-2.5 GHz`` (see measure.py).
* Under a "Settings" heading, or on a line starting "Settings:", the range,
  points, segments, averaging and .cal file are read (see parse_settings).

Anything without a table is read as one sweep per line:
``name``, ``name - what to do``, ``3. name: what to do`` or ``name<TAB>what``.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from .measure import parse_limits, parse_range

FILE_HEADERS = {"file", "files", "save as", "saved as", "filename", "file name",
                "name", "save", "save to", "output"}
LIMIT_HEADERS = {"limit", "limits", "pass if", "spec", "specs"}
NUMBER_HEADERS = {"#", "no", "no.", "step", "n", "sweep", "sweep #"}
PLAIN_HEADERS = {"what to do", "in the pocket", "action", "do", "setup", "what",
                 "instruction", "instructions", "description", "piece", "on the stand"}
NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_\-.+]*")
BAD_CHARS = re.compile(r'[<>:"/\\|?*]')


@dataclass
class Step:
    name: str
    description: str = ""
    group: str = ""
    note: str = ""
    status: str = "pending"  # pending | done | skipped | failed
    saved_path: str = ""
    saved_at: str = ""
    message: str = ""
    limits: str = ""
    verdict: str = ""  # pass | fail | unchecked, "" when there are no limits
    readings: str = ""

    def spoken(self) -> str:
        return speakable(self.description or self.name)


@dataclass
class Plan:
    steps: list[Step] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    source: str = ""
    # file-name-like `names` mentioned in prose outside the tables
    mentioned: list[str] = field(default_factory=list)
    settings: dict = field(default_factory=dict)


def speakable(text: str) -> str:
    t = text.replace("°", " degrees").replace("→", " to ").replace("×", " by ")
    t = re.sub(r"\*\*|`|_", "", t)
    t = re.sub(r"\s+/\s+", " and ", t)
    t = t.replace(" · ", ". ")
    return re.sub(r"\s+", " ", t).strip()


def _clean(cell: str) -> str:
    c = cell.replace("**", "").replace("`", "").strip()
    return re.sub(r"\s+", " ", c)


def _cells(line: str) -> list[str]:
    s = line.strip()
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|"):
        s = s[:-1]
    return [c.strip() for c in s.split("|")]


def _is_separator(line: str) -> bool:
    s = line.strip()
    return s.startswith("|") and bool(re.fullmatch(r"\|?(\s*:?-{2,}:?\s*\|)+\s*:?-*:?\s*\|?", s))


def _names(cell: str) -> list[str]:
    """File names in a cell; drops notes in parentheses."""
    text = re.sub(r"\([^)]*\)", "", _clean(cell))
    out = []
    for part in text.split(","):
        part = part.strip()
        if not part or part in {"-", "—", "–", "n/a", "none"}:
            continue
        m = NAME_RE.search(part)
        if m:
            name = m.group(0)
            name = re.sub(r"\.(s1p|s2p)$", "", name, flags=re.I)
            out.append(name)
    return out


def _split_list(cell: str, n: int) -> list[str] | None:
    parts = [p.strip() for p in _clean(cell).split(",")]
    if n > 1 and len(parts) == n:
        # "0, 22.5, ..., 157.5°" -> put the unit on every item
        unit = re.search(r"(°|deg|mm|cm|GHz|MHz)$", parts[-1])
        if unit:
            parts = [p if p.endswith(unit.group(1)) or not re.fullmatch(r"[-+]?\d+(\.\d+)?", p)
                     else p + unit.group(1) for p in parts]
        return parts
    return None


def _describe(pairs: list[tuple[str, str]]) -> str:
    bits = []
    for header, value in pairs:
        if not value or value in {"-", "—"}:
            continue
        h = header.strip().lower()
        if not header or h in PLAIN_HEADERS:
            bits.append(value)
        else:
            bits.append(f"{header} {value}")
    return " · ".join(bits)


def _table_steps(header: list[str], rows: list[list[str]], group: str,
                 warnings: list[str]) -> list[Step]:
    hdr = [_clean(h) for h in header]
    low = [h.lower() for h in hdr]
    file_cols = [i for i, h in enumerate(low) if h in FILE_HEADERS]
    if not file_cols:
        return []
    limit_cols = [i for i, h in enumerate(low) if h in LIMIT_HEADERS]
    not_text = {i for i, h in enumerate(low) if h in NUMBER_HEADERS} | set(limit_cols)
    steps: list[Step] = []
    for row in rows:
        cells = row + [""] * (len(hdr) - len(row))
        limits = "; ".join(filter(None, (_clean(cells[i]) for i in limit_cols)))
        prev = -1
        for k, fc in enumerate(file_cols):
            names = _names(cells[fc])
            if not names:
                prev = fc
                continue
            seg = [i for i in range(prev + 1, fc) if i not in not_text]
            if k == 0:
                seg = [i for i in range(0, fc) if i not in not_text]
            n = len(names)
            lists = {i: _split_list(cells[i], n) for i in seg}
            last_fc = file_cols[-1]
            trailing = [(hdr[i], _clean(cells[i])) for i in range(last_fc + 1, len(hdr))
                        if _clean(cells[i]) and i not in not_text]
            for j, name in enumerate(names):
                pairs = []
                for i in seg:
                    v = lists[i][j] if lists[i] else _clean(cells[i])
                    pairs.append((hdr[i], v))
                desc = _describe(pairs)
                if k > 0:
                    desc = (desc + " · " if desc else "") + "same seating, don't touch the piece"
                note = ""
                if k == 0 and trailing:
                    note = "; ".join(f"{h}: {v}" for h, v in trailing)
                steps.append(Step(name=name, description=desc, group=group, note=note,
                                  limits=limits))
            prev = fc
    return steps


def _line_steps(lines: list[str]) -> list[Step]:
    steps = []
    pat = re.compile(
        r"^\s*(?:[-*•]\s*)?(?:\d+[.)]\s*)?(?P<name>[A-Za-z0-9][A-Za-z0-9_\-.+]*)"
        r"(?:\s*(?:\t|:|-|–|—|=|\s{2,})\s*(?P<desc>.*))?$")
    for line in lines:
        if not line.strip() or line.strip().startswith("#"):
            continue
        m = pat.match(line.replace("`", "").replace("**", ""))
        if m:
            name = re.sub(r"\.(s1p|s2p)$", "", m.group("name"), flags=re.I)
            steps.append(Step(name=name, description=(m.group("desc") or "").strip()))
    return steps


def parse_plan(text: str) -> Plan:
    plan = Plan(source=text)
    lines = text.splitlines()
    group = ""
    i = 0
    found_table = False
    while i < len(lines):
        raw = lines[i]
        s = raw.strip()
        if s.startswith("#"):
            group = re.sub(r"^#+\s*", "", s).strip()
            i += 1
            continue
        mb = re.match(r"^\*\*(.+?)\*\*", s)
        if mb and not s.startswith("|"):
            g = mb.group(1).strip().rstrip(":").strip()
            if len(g) <= 80:
                group = g
            i += 1
            continue
        if s.startswith("|") and i + 1 < len(lines) and _is_separator(lines[i + 1]):
            header = _cells(s)
            rows = []
            i += 2
            while i < len(lines) and lines[i].strip().startswith("|"):
                if not _is_separator(lines[i]):
                    rows.append(_cells(lines[i]))
                i += 1
            st = _table_steps(header, rows, group, plan.warnings)
            if st:
                found_table = True
                plan.steps.extend(st)
            continue
        i += 1
    if not found_table:
        plan.steps = _line_steps(lines)
    else:
        plan.mentioned = _prose_names(lines, {st.name.lower() for st in plan.steps})
    plan.settings = parse_settings(text)
    _check(plan)
    return plan


def parse_settings(text: str) -> dict:
    """Sweep settings written in the procedure, using the app's setting names.

    Only text under a heading that starts with "Settings" / "Sweep settings",
    or on a line starting with those words, is read, so numbers elsewhere in
    the procedure can't change the sweep.
    """
    chunks: list[str] = []
    inside = False
    for line in text.splitlines():
        s = line.strip().replace("**", "").replace("`", "")
        if s.startswith("|"):
            inside = False
            continue
        starts = re.match(r"(?:#+\s*)?(?:sweep\s+)?settings\b", s, re.I)
        if s.startswith("#") or (line.strip().startswith("**") and not starts):
            inside = bool(starts)
        if starts or inside:
            chunks.append(s)
    body = "\n".join(chunks)
    out: dict = {}
    if rng := parse_range(body):
        if rng[0] < rng[1]:
            out["start_ghz"], out["stop_ghz"] = rng[0] / 1e9, rng[1] / 1e9
    for key, before, after in (
            ("points", r"points(?:\s*/\s*segment)?", r"points"),
            ("segments", r"segments?", r"segments?"),
            ("averages", r"averag(?:es|ing|e)", r"averages"),
            ("discard", r"discard(?:\s+outliers)?", None)):
        # "201 points" is read before "points 201", or "201 points, 3 averages" gives 3 points
        m = re.search(rf"\b(\d+)\s*{after}\b", body, re.I) if after else None
        m = m or re.search(rf"\b{before}\s*[:=]?\s*(\d+)\b", body, re.I)
        if m and (int(m.group(1)) > 0 or key == "discard"):
            out[key] = int(m.group(1))
    if m := re.search(r"([^\s,;()]+\.cal)\b", body, re.I):
        out["cal_file"] = m.group(1)
    return out


SKIP_EXT = re.compile(r"\.(py|cal|svg|png|zip|stl|md|txt|csv|npy|json|pdf|exe|bat)$", re.I)


def _prose_names(lines: list[str], known: set[str]) -> list[str]:
    """Back-ticked names in prose that look like sweep files but aren't in a
    table, e.g. "blank at 0° (`wb0z`)", so the user can add them."""
    out: list[str] = []
    for line in lines:
        if line.strip().startswith("|"):
            continue
        for tok in re.findall(r"`([^`]+)`", line):
            tok = re.sub(r"\.(s1p|s2p)$", "", tok.strip(), flags=re.I)
            if (re.fullmatch(r"[A-Za-z][A-Za-z0-9_\-]{1,40}", tok) and not SKIP_EXT.search(tok)
                    and tok.lower() not in known and tok not in out):
                out.append(tok)
    return out


def numbered_plan(prefix: str, count: int, start: int = 1, pad: int = 3,
                  description: str = "") -> Plan:
    plan = Plan()
    for k in range(start, start + count):
        plan.steps.append(Step(name=f"{prefix}{k:0{pad}d}", description=description))
    _check(plan)
    return plan


def _check(plan: Plan) -> None:
    seen: dict[str, int] = {}
    for n, st in enumerate(plan.steps, 1):
        if BAD_CHARS.search(st.name):
            plan.warnings.append(f"Step {n}: '{st.name}' has characters Windows can't use")
        for part in parse_limits(st.limits)[1]:
            plan.warnings.append(f"Step {n}: limit '{part}' was not understood and will not be checked")
        key = st.name.lower()  # Windows file names are case-insensitive
        if key in seen:
            plan.warnings.append(
                f"Step {n}: '{st.name}' is the same file name as step {seen[key]}")
        else:
            seen[key] = n
