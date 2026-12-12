"""CLI entry point for `python -m streaming_lab` (with PYTHONPATH=tests/performance)."""
from __future__ import annotations

from streaming_lab.runner import main

if __name__ == "__main__":
    raise SystemExit(main())
