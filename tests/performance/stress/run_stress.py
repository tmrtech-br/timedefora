"""CLI entrypoint for Stress Testing."""
from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

PERF_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PERF_DIR))

from config.settings import STRESS_STAGES_DEFAULT, PerfConfig  # noqa: E402
from helpers.load_engine import run_suite  # noqa: E402
from helpers.safety import SafetyError, sanitize_message  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser(description="LocaPlay Stress Test Runner")
    ap.add_argument("--base-url", default=None)
    ap.add_argument("--frontend-url", default=None)
    ap.add_argument("--db-url", default=None)
    ap.add_argument("--duration", type=int, default=20)
    ap.add_argument("--max-vus", type=int, default=20)
    ap.add_argument("--think-ms", type=int, default=100)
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
        {**s, "duration_s": args.duration}
        for s in STRESS_STAGES_DEFAULT
        if s["vus"] <= args.max_vus
    ]
    if not stages or max(s["vus"] for s in stages) < args.max_vus:
        stages.append({"name": f"stress_{args.max_vus}", "vus": args.max_vus, "duration_s": args.duration})
    stages.append({"name": "recovery_post_stress", "vus": min(5, args.max_vus), "duration_s": 15})

    try:
        report = asyncio.run(
            run_suite(
                suite_name="stress",
                stages=stages,
                cfg=cfg,
                manifest_path=PERF_DIR / "reports" / "seed_manifest.json",
                report_dir=PERF_DIR / "reports",
                think_ms=args.think_ms,
                target_pid=args.target_pid,
                stop_on_saturation=True,
            )
        )
    except SafetyError as exc:
        print(sanitize_message(str(exc)), file=sys.stderr)
        return 3
    except KeyboardInterrupt:
        print("[INTERROMPIDO] Estresse encerrado com segurança via Ctrl+C.", file=sys.stderr)
        return 130

    return 0 if not report["aborted_reasons"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
