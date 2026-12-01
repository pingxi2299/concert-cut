"""concert-cut：自動剪輯演唱會影片。"""

__version__ = "0.3.0"


def main() -> None:
    from .cli import main as _main

    raise SystemExit(_main())
