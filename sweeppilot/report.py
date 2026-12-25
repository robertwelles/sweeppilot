"""One self-contained HTML page for a data folder: every step, its limits and plots.

Reads what a run leaves behind (the session file, the bench log and the
Touchstone files), so it can also be made later for a finished folder:

    python -m sweeppilot --report <folder>
"""
from __future__ import annotations

import csv
import json
import time
from html import escape
from pathlib import Path

from .engine import Touchstone
from .measure import check_limit, parse_limits, readings, to_db, verdict

REPORT_FILE = "_report.html"
SESSION_FILE = "_sweeppilot_session.json"
LOG_FILE = "_sweeplog.csv"
FLOOR_DB = -100.0
W, H, LEFT, RIGHT, TOP, BOTTOM = 460, 200, 40, 10, 10, 24
RESULT = {"pass": "✓ pass", "fail": "✕ fail", "unchecked": "? not checked"}


def _log_rows(folder: Path) -> list[dict]:
    f = folder / LOG_FILE
    if not f.exists():
        return []
    with open(f, newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def _steps(folder: Path, log: list[dict]) -> list[dict]:
    """The plan's steps, or the logged files when there was no plan."""
    f = folder / SESSION_FILE
    if f.exists():
        try:
            steps = json.loads(f.read_text(encoding="utf-8"))["steps"]
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError(f"{SESSION_FILE} can't be read: {exc}") from exc
        if steps:
            return steps
    latest = {row["file"]: row for row in log}  # a redo replaces the earlier row
    return [{"name": Path(name).stem, "description": row.get("what_to_do") or "",
             "status": "done", "limits": row.get("limits") or "", "saved_path": name}
            for name, row in latest.items()]


def _load(folder: Path, step: dict):
    """(S11, S21) of a saved step, or None. The folder may have been moved."""
    if step.get("status") != "done" or not step.get("saved_path"):
        return None
    # the path may have been written on Windows
    path = folder / str(step["saved_path"]).replace("\\", "/").rsplit("/", 1)[-1]
    if not path.is_file():
        return None
    ts = Touchstone(str(path))
    try:
        ts.load()
    except (OSError, ValueError, TypeError, IndexError):
        return None
    return (ts.s11, ts.s21) if ts.s11 else None


def _nice_range(values: list[float]) -> tuple[float, float]:
    lo, hi = min(values), max(values)
    lo = 10 * (lo // 10)
    hi = -10 * (-hi // 10) + 0.0  # + 0.0 turns -0.0 into 0
    return lo, hi if hi > lo else lo + 10


def _plot(name: str, label: str, curve: list[tuple[float, float]], limits: list,
          yr: tuple[float, float]) -> str:
    f0, f1 = curve[0][0], curve[-1][0]
    span = (f1 - f0) or 1
    y0, y1 = yr

    def x(f: float) -> float:
        return LEFT + (min(max(f, f0), f1) - f0) / span * (W - LEFT - RIGHT)

    def y(v: float) -> float:
        return TOP + (y1 - min(max(v, y0), y1)) / (y1 - y0) * (H - TOP - BOTTOM)

    parts = []
    tick = 10 if y1 - y0 <= 50 else 20
    v = y1 - (y1 % tick)
    while v >= y0:
        parts.append(f'<line class="grid" x1="{LEFT}" x2="{W - RIGHT}" y1="{y(v):.1f}" y2="{y(v):.1f}"/>'
                     f'<text x="{LEFT - 6}" y="{y(v) + 4:.1f}" text-anchor="end">{v + 0.0:g}</text>')
        v -= tick
    for f, anchor in ((f0, "start"), ((f0 + f1) / 2, "middle"), (f1, "end")):
        parts.append(f'<text x="{x(f):.1f}" y="{H - 6}" text-anchor="{anchor}">{f / 1e9:.4g} GHz</text>')
    path = " ".join(f"{x(f):.1f},{y(v):.1f}" for f, v in curve)
    parts.append(f'<polyline class="trace" points="{path}"/>')
    for lim in limits:
        a, b = x(lim.lo if lim.lo is not None else f0), x(lim.hi if lim.hi is not None else f1)
        if b - a < 8:  # a single frequency still needs a visible mark
            a, b = a - 4, b + 4
        parts.append(f'<line class="limit" x1="{a:.1f}" x2="{b:.1f}" y1="{y(lim.value):.1f}" '
                     f'y2="{y(lim.value):.1f}"/>')
    data = json.dumps({"x": [round(x(f), 1) for f, _ in curve],
                       "f": [round(f / 1e9, 6) for f, _ in curve],
                       "v": [round(v, 2) for _, v in curve]}, separators=(",", ":"))
    return (f'<figure><figcaption>{label} (dB)</figcaption>'
            f'<svg viewBox="0 0 {W} {H}" role="img" aria-label="{escape(f"{label} of {name}")}" '
            f'data-curve="{escape(data)}">{"".join(parts)}'
            f'<line class="cursor" y1="{TOP}" y2="{H - BOTTOM}" visibility="hidden"/></svg></figure>')


def build_report(folder: str | Path) -> str:
    folder = Path(folder)
    log = _log_rows(folder)
    steps = _steps(folder, log)
    if not steps:
        raise ValueError(f"no SweepPilot run found in {folder}")
    last = {row["file"]: row for row in log}

    loaded = []
    for st in steps:
        data = _load(folder, st)
        limits = parse_limits(st.get("limits") or "")[0]
        loaded.append((st, data, limits))
    curves = {}
    ranges = {}
    for i, q in enumerate(("S11", "S21")):  # one scale per quantity, so steps can be compared
        values = []
        for n, (_, data, limits) in enumerate(loaded):
            values += [lim.value for lim in limits if lim.quantity == q]
            if data and data[i]:
                curves[n, q] = [(d.freq, max(to_db(d.z), FLOOR_DB)) for d in data[i]]
                values += [v for _, v in curves[n, q]]
        ranges[q] = _nice_range(values) if values else (-10.0, 0.0)

    rows, details = [], []
    tally: dict[str, int] = {}
    for n, (st, data, limits) in enumerate(loaded):
        name = str(st.get("name", ""))
        status = st.get("status", "")
        saved = status == "done"
        results = [check_limit(lim, *data) for lim in limits] if data else []
        # limits on a sweep whose file is gone were not checked here
        word = verdict(results) or ("unchecked" if limits and saved else "")
        tally[word] = tally.get(word, 0) + 1
        info = "file missing" if saved and not data else ""
        if data and data[1]:
            info = str(readings(*data))
        cell = f'<span class="{word}">{RESULT[word]}</span>' if word else ""
        link = f'<a href="#s{n}">{escape(name)}</a>' if data else escape(name)
        rows.append(f"<tr><td>{n + 1}</td><td>{link}</td><td>{escape(st.get('description') or '')}</td>"
                    f"<td>{'saved' if saved else escape(status)}</td><td>{cell}</td><td>{escape(info)}</td></tr>")
        if not data:
            continue
        row = last.get(str(st.get("saved_path", "")).replace("\\", "/").rsplit("/", 1)[-1], {})
        meta = " · ".join(filter(None, (
            row.get("time"), row.get("device"),
            f"{row['averages']} averages" if row.get("averages") else "",
            f"calibration {row['calibration']}" if row.get("calibration")
            else ("uncalibrated" if row else ""))))
        lines = "".join(f'<li class="{r.status}">{escape(str(r))}</li>' for r in results)
        figs = "".join(_plot(name, q, curves[n, q], [lim for lim in limits if lim.quantity == q], ranges[q])
                       for q in ("S21", "S11") if (n, q) in curves)
        details.append(f'<section id="s{n}"><h2>{n + 1}. {escape(name)} {cell}</h2>'
                       f"<p>{escape(st.get('description') or '')}</p><p class=\"meta\">{escape(meta)}</p>"
                       f'<ul>{lines}</ul><div class="plots">{figs}</div></section>')

    done = sum(st.get("status") == "done" for st in steps)
    summary = [f"{done} of {len(steps)} sweeps saved"]
    summary += [f"{tally[k]} {text}" for k, text in
                (("pass", "passed"), ("fail", "failed"), ("unchecked", "not checked")) if tally.get(k)]
    limit_note = "<p class=\"meta\">Dashed lines are limits. All plots of one quantity share a scale.</p>" \
        if any(lims for _, _, lims in loaded) else ""
    title = escape(folder.resolve().name)
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>{title} sweep report</title><style>{CSS}</style></head><body>
<h1>{title}</h1>
<p>{escape(" · ".join(summary))}</p>
<p class="meta">Report written {time.strftime("%Y-%m-%d %H:%M")} by SweepPilot</p>
<div class="scroll"><table><thead><tr><th>#</th><th>File</th><th>What to do</th><th>Status</th>
<th>Limits</th><th>Readings</th></tr></thead><tbody>{"".join(rows)}</tbody></table></div>
{limit_note}{"".join(details)}
<div id="tip" hidden></div><script>{JS}</script></body></html>
"""


def write_report(folder: str | Path) -> Path:
    path = Path(folder) / REPORT_FILE
    path.write_text(build_report(folder), encoding="utf-8")
    return path


CSS = """
:root{color-scheme:light dark;--bg:#fff;--ink:#191919;--dim:#666;--line:#e3e3e3;--trace:#257de0;
--limit:#666;--pass:#0a6e1d;--fail:#b3261e;--warn:#8a5a00}
@media (prefers-color-scheme:dark){:root{--bg:#191919;--ink:#efefef;--dim:#9c9c9c;--line:#383838;
--trace:#338ced;--limit:#9c9c9c;--pass:#4cc764;--fail:#ff8a80;--warn:#e0a83c}}
body{font:15px/1.45 system-ui,sans-serif;background:var(--bg);color:var(--ink);max-width:1000px;
margin:24px auto;padding:0 16px}
h1{font-size:24px;margin:0}h2{font-size:18px;margin:0}p{margin:4px 0}a{color:inherit}
.meta,figcaption{color:var(--dim);font-size:13px}.scroll{overflow-x:auto;margin:16px 0}
table{border-collapse:collapse;width:100%;min-width:760px;font-size:14px}
th,td{text-align:left;padding:6px 10px 6px 0;border-bottom:1px solid var(--line);vertical-align:top}
section{border-top:1px solid var(--line);padding:16px 0;break-inside:avoid}
ul{margin:4px 0;padding-left:18px}.pass{color:var(--pass)}.fail{color:var(--fail)}.unchecked{color:var(--warn)}
td span,h2 span{white-space:nowrap}.plots{display:flex;flex-wrap:wrap;gap:16px}
figure{margin:0;flex:1 1 360px}svg{width:100%;display:block}svg text{fill:var(--dim);font-size:11px}
.grid{stroke:var(--line)}.trace{fill:none;stroke:var(--trace);stroke-width:2;stroke-linejoin:round}
.limit{stroke:var(--limit);stroke-width:2;stroke-dasharray:6 4}.cursor{stroke:var(--dim)}
#tip{position:fixed;background:var(--ink);color:var(--bg);padding:4px 8px;border-radius:4px;font-size:13px;
pointer-events:none}#tip b{margin-right:8px}
"""

JS = """
const tip=document.getElementById('tip');
document.querySelectorAll('svg[data-curve]').forEach(svg=>{
  let c; const cur=svg.querySelector('.cursor');
  svg.addEventListener('pointermove',e=>{
    c=c||JSON.parse(svg.dataset.curve);
    const box=svg.getBoundingClientRect(), x=(e.clientX-box.left)*svg.viewBox.baseVal.width/box.width;
    let i=0; c.x.forEach((v,k)=>{if(Math.abs(v-x)<Math.abs(c.x[i]-x))i=k});
    cur.setAttribute('x1',c.x[i]);cur.setAttribute('x2',c.x[i]);cur.setAttribute('visibility','visible');
    const b=document.createElement('b'); b.textContent=c.v[i].toFixed(1)+' dB';
    tip.replaceChildren(b,c.f[i]+' GHz'); tip.hidden=false;
    tip.style.left=Math.min(e.clientX+12,innerWidth-tip.offsetWidth-8)+'px'; tip.style.top=(e.clientY+12)+'px';
  });
  svg.addEventListener('pointerleave',()=>{cur.setAttribute('visibility','hidden');tip.hidden=true});
});
"""
