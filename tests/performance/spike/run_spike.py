"""CLI entrypoint for Spike Testing (traffic surge)."""
from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any

PERF_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PERF_DIR))

from config.settings import PerfConfig  # noqa: E402
from helpers.load_engine import add_common_cli_args, execute_cli_suite, run_suite  # noqa: E402
from helpers.safety import assert_valid_cli_params  # noqa: E402


def _build_stages(args: argparse.Namespace, cfg: PerfConfig) -> list[dict[str, Any]]:
    assert_valid_cli_params(
        vus=args.peak_vus,
        scale=args.scale,
        think_ms=args.think_ms,
        max_rps=args.max_rps,
        cfg=cfg,
    )
    rps_extra = {"target_rps": args.max_rps} if args.max_rps is not None else {}
    dur = max(10, int(20 * args.scale))
    return [
        {"name": "pre_spike", "vus": min(5, args.peak_vus), "duration_s": dur, **rps_extra},
        {"name": "spike_peak", "vus": args.peak_vus, "duration_s": dur, "ramp_up_s": 3, **rps_extra},
        {"name": "recovery", "vus": min(5, args.peak_vus), "duration_s": dur, **rps_extra},
    ]


def main() -> int:
    ap = argparse.ArgumentParser(description="LocaPlay Spike Test Runner")
    add_common_cli_args(ap, default_think_ms=200)
    ap.add_argument("--peak-vus", type=int, default=20)
    ap.add_argument("--scale", type=float, default=1.0)
    args = ap.parse_args()

    return execute_cli_suite(
        suite_name="spike",
        args=args,
        stages_builder=lambda cfg: _build_stages(args, cfg),
        perf_dir=PERF_DIR,
        stop_on_saturation=False,
        run_suite_fn=run_suite,
        interrupt_label="Spike",
    )


if __name__ == "__main__":
    raise SystemExit(main())
