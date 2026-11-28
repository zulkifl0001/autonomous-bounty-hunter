"""Thin launcher for the Autonomous Open-Source Bounty Hunter CLI."""

from __future__ import annotations

import sys
from pathlib import Path


def _configure_utf8_streams() -> None:
    """Force UTF-8 with replacement on Windows consoles so Unicode titles never crash."""
    for stream_name in ("stdout", "stderr"):
        stream = getattr(sys, stream_name, None)
        if stream is not None and hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


def main() -> None:
    _configure_utf8_streams()
    src_dir = Path(__file__).resolve().parent / "src"
    if str(src_dir) not in sys.path:
        sys.path.insert(0, str(src_dir))

    from bounty_hunter.cli import main as cli_main

    cli_main()


if __name__ == "__main__":
    main()
