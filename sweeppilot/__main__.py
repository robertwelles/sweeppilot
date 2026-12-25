"""python -m sweeppilot [--demo | --fetch-model | --report FOLDER]"""
import argparse
import sys


def _fetch_model() -> int:
    from .app import config_dir
    from .voice import ensure_model

    def bar(p: float) -> None:
        print(f"\r  speech model: {p * 100:5.1f}%", end="", flush=True)

    path = ensure_model(config_dir() / "models", bar)
    print(f"\n  speech model ready: {path}")
    return 0


def _report(folder: str) -> int:
    from .report import write_report

    try:
        print(write_report(folder))
    except (OSError, ValueError) as exc:
        print(f"No report: {exc}", file=sys.stderr)
        return 1
    return 0


ap = argparse.ArgumentParser(prog="python -m sweeppilot", description="Hands-free VNA sweeping.")
group = ap.add_mutually_exclusive_group()
group.add_argument("--demo", action="store_true", help="use a simulated VNA, no hardware needed")
group.add_argument("--fetch-model", action="store_true", help="download the offline speech model and exit")
group.add_argument("--report", metavar="FOLDER", help="write _report.html for a data folder and exit")
args = ap.parse_args()

if args.fetch_model:
    sys.exit(_fetch_model())
if args.report:
    sys.exit(_report(args.report))

from .app import main  # noqa: E402

sys.exit(main(demo=args.demo))
