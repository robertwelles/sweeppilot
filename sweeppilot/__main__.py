"""python -m sweeppilot [--fetch-model]"""
import sys


def _fetch_model() -> int:
    from .app import config_dir
    from .voice import ensure_model

    def bar(p: float) -> None:
        print(f"\r  speech model: {p * 100:5.1f}%", end="", flush=True)

    path = ensure_model(config_dir() / "models", bar)
    print(f"\n  speech model ready: {path}")
    return 0


if "--fetch-model" in sys.argv:
    sys.exit(_fetch_model())

from .app import main  # noqa: E402

sys.exit(main())
