"""CLI entrypoint for Soak Testing (sustained load for leak/degradation detection)."""
from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any

PERF_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PERF_DIR))

from config.settings import PerfConfig  # noqa: E402
from helpers.load_engine import add_common_cli_args, execute_cli_suite, run_suite  # noqa: E402
from helpers.safety import SafetyError, assert_valid_cli_params  # noqa: E402


def _build_stages(args: argparse.Namespace, cfg: PerfConfig) -> list[dict[str, Any]]:
    assert_valid_cli_params(
        vus=args.vus,
        duration_s=args.duration_s,
        think_ms=args.think_ms,
        max_rps=args.max_rps,
        cfg=cfg,
    )
    if args.duration_s < 3:
        raise SafetyError(
            "[BLOQUEADO POR SEGURANÇA] duration-s deve ser >= 3 para dividir em 3 janelas."
        )
    rps_extra = {"target_rps": args.max_rps} if args.max_rps is not None else {}
    # Split soak into 3 equal windows so we can observe latency/memory drift over time
    w = args.duration_s // 3
    return [
        {"name": "soak_window_1", "vus": args.vus, "duration_s": w, **rps_extra},
        {"name": "soak_window_2", "vus": args.vus, "duration_s": w, **rps_extra},
        {"name": "soak_window_3", "vus": args.vus, "duration_s": w, **rps_extra},
    ]


def main() -> int:
    ap = argparse.ArgumentParser(description="LocaPlay Soak Test Runner")
    add_common_cli_args(ap, default_think_ms=400)
    ap.add_argument("--vus", type=int, default=10)
    ap.add_argument("--duration-s", type=int, default=60, help="Total duration split in 3 windows")
    args = ap.parse_args()

    return execute_cli_suite(
        suite_name="soak",
        args=args,
        stages_builder=lambda cfg: _build_stages(args, cfg),
        perf_dir=PERF_DIR,
        stop_on_saturation=True,
        run_suite_fn=run_suite,
        interrupt_label="Soak",
    )


if __name__ == "__main__":
    raise SystemExit(main())
