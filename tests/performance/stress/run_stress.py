"""CLI entrypoint for Stress Testing."""
from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any

PERF_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PERF_DIR))

from config.settings import STRESS_STAGES_DEFAULT, PerfConfig  # noqa: E402
from helpers.load_engine import add_common_cli_args, execute_cli_suite, run_suite  # noqa: E402
from helpers.safety import assert_valid_cli_params  # noqa: E402


def _build_stages(args: argparse.Namespace, cfg: PerfConfig) -> list[dict[str, Any]]:
    assert_valid_cli_params(
        vus=args.max_vus,
        duration_s=args.duration,
        think_ms=args.think_ms,
        max_rps=args.max_rps,
        cfg=cfg,
    )
    rps_extra = {"target_rps": args.max_rps} if args.max_rps is not None else {}
    stages = [
        {**s, "duration_s": args.duration, **rps_extra}
        for s in STRESS_STAGES_DEFAULT
        if s["vus"] <= args.max_vus
    ]
    if not stages or max(s["vus"] for s in stages) < args.max_vus:
        stages.append(
            {
                "name": f"stress_{args.max_vus}",
                "vus": args.max_vus,
                "duration_s": args.duration,
                **rps_extra,
            }
        )
    stages.append({"name": "recovery_post_stress", "vus": min(5, args.max_vus), "duration_s": 15, **rps_extra})
    return stages


def main() -> int:
    ap = argparse.ArgumentParser(description="LocaPlay Stress Test Runner")
    add_common_cli_args(ap, default_think_ms=100)
    ap.add_argument("--duration", type=int, default=20)
    ap.add_argument("--max-vus", type=int, default=20)
    args = ap.parse_args()

    return execute_cli_suite(
        suite_name="stress",
        args=args,
        stages_builder=lambda cfg: _build_stages(args, cfg),
        perf_dir=PERF_DIR,
        stop_on_saturation=True,
        run_suite_fn=run_suite,
        interrupt_label="Estresse",
    )


if __name__ == "__main__":
    raise SystemExit(main())
