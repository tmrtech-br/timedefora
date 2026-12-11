"""CLI entrypoint for Soak Testing (sustained load for leak/degradation detection)."""
from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

PERF_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PERF_DIR))

from config.settings import PerfConfig  # noqa: E402
from helpers.load_engine import run_suite  # noqa: E402
from helpers.safety import SafetyError, sanitize_message  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser(description="LocaPlay Soak Test Runner")
    ap.add_argument("--base-url", default=None)
    ap.add_argument("--frontend-url", default=None)
    ap.add_argument("--db-url", default=None)
    ap.add_argument("--vus", type=int, default=10)
    ap.add_argument("--duration-s", type=int, default=60, help="Total duration split in 3 windows")
    ap.add_argument("--target-pid", type=int, default=None)
    args = ap.parse_args()

    cfg = PerfConfig()
    if args.base_url:
        cfg.base_url = args.base_url
    if args.frontend_url:
        cfg.frontend_url = args.frontend_url
    if args.db_url:
        cfg.database_url = args.db_url

    # Split soak into 3 equal windows so we can observe latency/memory drift over time
    w = max(10, args.duration_s // 3)
    stages = [
        {"name": "soak_window_1", "vus": args.vus, "duration_s": w},
        {"name": "soak_window_2", "vus": args.vus, "duration_s": w},
        {"name": "soak_window_3", "vus": args.vus, "duration_s": w},
    ]

    try:
        report = asyncio.run(
            run_suite(
                suite_name="soak",
                stages=stages,
                cfg=cfg,
                manifest_path=PERF_DIR / "reports" / "seed_manifest.json",
                report_dir=PERF_DIR / "reports",
                think_ms=400,
                target_pid=args.target_pid,
                stop_on_saturation=True,
            )
        )
    except SafetyError as exc:
        print(sanitize_message(str(exc)), file=sys.stderr)
        return 3
    except KeyboardInterrupt:
        print("[INTERROMPIDO] Soak encerrado com segurança via Ctrl+C.", file=sys.stderr)
        return 130

    return 0 if not report["aborted_reasons"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
