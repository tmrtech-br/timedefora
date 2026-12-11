"""CLI entrypoint for Spike Testing (traffic surge)."""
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
    ap = argparse.ArgumentParser(description="LocaPlay Spike Test Runner")
    ap.add_argument("--base-url", default=None)
    ap.add_argument("--frontend-url", default=None)
    ap.add_argument("--db-url", default=None)
    ap.add_argument("--peak-vus", type=int, default=20)
    ap.add_argument("--scale", type=float, default=1.0)
    ap.add_argument("--target-pid", type=int, default=None)
    args = ap.parse_args()

    cfg = PerfConfig()
    if args.base_url:
        cfg.base_url = args.base_url
    if args.frontend_url:
        cfg.frontend_url = args.frontend_url
    if args.db_url:
        cfg.database_url = args.db_url

    stages = [
        {"name": "pre_spike", "vus": min(5, args.peak_vus), "duration_s": max(10, int(20 * args.scale))},
        {"name": "spike_peak", "vus": args.peak_vus, "duration_s": max(10, int(20 * args.scale)), "ramp_up_s": 3},
        {"name": "recovery", "vus": min(5, args.peak_vus), "duration_s": max(10, int(20 * args.scale))},
    ]

    try:
        report = asyncio.run(
            run_suite(
                suite_name="spike",
                stages=stages,
                cfg=cfg,
                manifest_path=PERF_DIR / "reports" / "seed_manifest.json",
                report_dir=PERF_DIR / "reports",
                think_ms=200,
                target_pid=args.target_pid,
                stop_on_saturation=False,
            )
        )
    except SafetyError as exc:
        print(sanitize_message(str(exc)), file=sys.stderr)
        return 3
    except KeyboardInterrupt:
        print("[INTERROMPIDO] Spike encerrado com segurança via Ctrl+C.", file=sys.stderr)
        return 130

    rec = report["stages"][-1]
    if rec["overall"]["unexpected_error_rate_pct"] > 1.0:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
