"""CLI entrypoint for Load Testing (baseline + progressive stages)."""
from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

PERF_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PERF_DIR))

from config.settings import LOAD_STAGES_DEFAULT, PerfConfig  # noqa: E402
from helpers.load_engine import run_suite  # noqa: E402
from helpers.safety import SafetyError, sanitize_message  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser(description="LocaPlay Load Test Runner")
    ap.add_argument("--base-url", default=None)
    ap.add_argument("--frontend-url", default=None)
    ap.add_argument("--db-url", default=None)
    ap.add_argument("--scale", type=float, default=1.0, help="Duration scale factor")
    ap.add_argument("--max-vus", type=int, default=20)
    ap.add_argument("--think-ms", type=int, default=300)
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
        {**s, "duration_s": max(5, int(s["duration_s"] * args.scale))}
        for s in LOAD_STAGES_DEFAULT
        if s["vus"] <= args.max_vus
    ]
    if not stages or max(s["vus"] for s in stages) < args.max_vus:
        stages.append({"name": f"load_{args.max_vus}", "vus": args.max_vus, "duration_s": 15})

    try:
        report = asyncio.run(
            run_suite(
                suite_name="load",
                stages=stages,
                cfg=cfg,
                manifest_path=PERF_DIR / "reports" / "seed_manifest.json",
                report_dir=PERF_DIR / "reports",
                think_ms=args.think_ms,
                target_pid=args.target_pid,
            )
        )
    except SafetyError as exc:
        print(sanitize_message(str(exc)), file=sys.stderr)
        return 3
    except KeyboardInterrupt:
        print("[INTERROMPIDO] Carga encerrada com segurança via Ctrl+C.", file=sys.stderr)
        return 130

    if report["aborted_reasons"]:
        return 2
    for st in report["stages"]:
        if st["overall"]["unexpected_error_rate_pct"] > cfg.target_unexpected_error_rate * 100:
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
