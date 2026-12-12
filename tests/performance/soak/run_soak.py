"""CLI entrypoint for Progressive Soak Testing (sustained load, early-stop, leak & integrity analysis)."""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path
from typing import Any

PERF_DIR = Path(__file__).resolve().parents[1]
if str(PERF_DIR) not in sys.path:
    sys.path.insert(0, str(PERF_DIR))

from config.settings import PerfConfig  # noqa: E402
from helpers.load_engine import (  # noqa: E402
    add_common_cli_args,
    build_cli_config,
    run_suite,
)
from helpers.metrics import (  # noqa: E402
    EXIT_INTERRUPTED,
    EXIT_SAFETY_BLOCKED,
    evaluate_suite_report,
    format_evaluation_summary,
)
from helpers.safety import (  # noqa: E402
    SafetyError,
    assert_long_soak_authorization,
    assert_safe_load_limits,
    assert_valid_cli_params,
    sanitize_message,
    verify_target_health,
)
from helpers.soak_analysis import (  # noqa: E402
    SOAK_PROFILES,
    build_progressive_schedule_status,
    build_progressive_soak_stages,
    build_soak_budget,
    check_live_soak_early_stop,
    check_soak_window_stop_criteria,
    evaluate_db_integrity,
    snapshot_db_integrity,
)


def _build_stages(args: argparse.Namespace, cfg: PerfConfig) -> list[dict[str, Any]]:
    profile = getattr(args, "profile", None)
    if profile is not None:
        if profile not in SOAK_PROFILES:
            raise SafetyError(
                f"[BLOQUEADO POR SEGURANÇA] Perfil de soak inválido: {profile!r}. "
                f"Use: {', '.join(sorted(SOAK_PROFILES))}."
            )
        spec = SOAK_PROFILES[profile]
        vus = args.vus if args.vus is not None else int(spec["recommended_vus"])
        max_rps = args.max_rps if args.max_rps is not None else float(spec["recommended_max_rps"])
        include_recovery = not getattr(args, "no_recovery", False)
        recovery_s = getattr(args, "recovery_s", None)
        stages = build_progressive_soak_stages(
            profile,
            vus=vus,
            max_rps=max_rps,
            include_recovery=include_recovery,
            recovery_s=recovery_s,
        )
        total_dur = sum(int(st["duration_s"]) for st in stages)
        assert_long_soak_authorization(profile=profile, total_duration_s=total_dur)
        assert_valid_cli_params(
            vus=vus,
            duration_s=total_dur,
            think_ms=args.think_ms,
            max_rps=max_rps,
            cfg=cfg,
        )
        return stages

    vus = args.vus if args.vus is not None else 10
    windows = getattr(args, "windows", 3)
    if isinstance(windows, bool) or not isinstance(windows, int) or windows < 2:
        raise SafetyError("[BLOQUEADO POR SEGURANÇA] --windows deve ser inteiro >= 2.")
    recovery_s = getattr(args, "recovery_s", None) or 0
    if isinstance(recovery_s, bool) or not isinstance(recovery_s, int) or recovery_s < 0:
        raise SafetyError("[BLOQUEADO POR SEGURANÇA] --recovery-s deve ser inteiro >= 0.")

    assert_long_soak_authorization(profile=None, total_duration_s=args.duration_s + recovery_s)
    assert_valid_cli_params(
        vus=vus,
        duration_s=args.duration_s + recovery_s,
        think_ms=args.think_ms,
        max_rps=args.max_rps,
        cfg=cfg,
    )
    if args.duration_s < windows:
        raise SafetyError(
            f"[BLOQUEADO POR SEGURANÇA] duration-s ({args.duration_s}) deve ser >= {windows} "
            f"para dividir em {windows} janelas."
        )
    rps_extra = {"target_rps": args.max_rps} if args.max_rps is not None else {}
    w = args.duration_s // windows
    stages = [
        {"name": f"soak_window_{i}", "role": "nominal", "vus": vus, "duration_s": w, **rps_extra}
        for i in range(1, windows + 1)
    ]
    if recovery_s > 0:
        stages.append(
            {
                "name": "recovery_post_soak",
                "role": "recovery",
                "vus": max(1, min(5, vus)),
                "duration_s": recovery_s,
                **rps_extra,
            }
        )
    return stages


def _build_arg_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description="LocaPlay Progressive Soak Test Runner")
    add_common_cli_args(ap, default_think_ms=400)
    ap.add_argument(
        "--profile",
        choices=tuple(SOAK_PROFILES.keys()),
        default=None,
        help="Perfil progressivo estruturado (30m, 2h, 4h). Exige tetos de ambiente explícitos.",
    )
    ap.add_argument("--vus", type=int, default=None, help="VUs sustentados (padrão 10 ou recomendado do perfil)")
    ap.add_argument("--duration-s", type=int, default=60, help="Duração total no modo custom (dividida em --windows)")
    ap.add_argument("--windows", type=int, default=3, help="Número de janelas no modo custom (padrão: 3)")
    ap.add_argument("--recovery-s", type=int, default=None, help="Duração do estágio recovery_post_soak (s)")
    ap.add_argument("--no-recovery", action="store_true", help="Omitir estágio recovery_post_soak no perfil")
    ap.add_argument("--cooldown-s", type=int, default=None, help="Pausa de cooldown antes da recuperação (s)")
    ap.add_argument("--app-pool-size", type=int, default=12, help="Tamanho total do pool DB da API (10+2=12)")
    ap.add_argument(
        "--watch-path",
        action="append",
        default=[],
        help="Arquivo ou diretório de log/dados QA a monitorar crescimento em disco (pode repetir)",
    )
    ap.add_argument(
        "--skip-integrity",
        action="store_true",
        help="Pular snapshot de integridade de banco (apenas para testes offline)",
    )
    return ap


def main() -> int:
    ap = _build_arg_parser()
    args = ap.parse_args()

    try:
        cfg = build_cli_config(args)
        stages = _build_stages(args, cfg)
        assert_safe_load_limits(stages, cfg)

        profile = args.profile
        long_soak_auth_id = assert_long_soak_authorization(
            profile=profile,
            total_duration_s=sum(int(st["duration_s"]) for st in stages),
        )
        cooldown_s = (
            int(args.cooldown_s)
            if args.cooldown_s is not None
            else (int(SOAK_PROFILES[profile]["cooldown_s"]) if profile else 0)
        )
        budget_contract = build_soak_budget(
            stages,
            cfg,
            profile=profile,
            app_pool_size=args.app_pool_size,
            cooldown_s=cooldown_s,
            long_soak_auth_id=long_soak_auth_id,
        )
        print(
            f"[soak] orçamento pré-execução: profile={budget_contract['profile']} "
            f"vus={budget_contract['budget']['peak_vus']} (< limite estável {budget_contract['measured_stable_vus_limit']} VUs) "
            f"dur_total={budget_contract['budget']['total_duration_s']}s "
            f"janelas={budget_contract['windows_count']} recovery={budget_contract['has_recovery_stage']} "
            f"vu_s={budget_contract['budget']['total_vu_seconds']}/{budget_contract['budget']['max_vu_seconds_limit']} "
            f"est_reqs={budget_contract['budget']['estimated_requests']}/{budget_contract['budget']['max_requests_limit']}",
            flush=True,
        )

        cumulative_log_growth = [0.0]

        def _window_checker(
            stage_res: dict[str, Any], prev_windows: list[dict[str, Any]], _cfg: PerfConfig
        ) -> list[str]:
            reasons = check_soak_window_stop_criteria(
                stage_res,
                prev_windows,
                _cfg,
                cumulative_log_growth_mb=cumulative_log_growth[0],
            )
            win_log = float((stage_res.get("sys_metrics") or {}).get("watched_growth_mb") or 0.0)
            cumulative_log_growth[0] += max(win_log, 0.0)
            return reasons

        integrity_before: dict[str, Any] = {}

        def _pre_run(_safety_summary: dict[str, Any]) -> None:
            if args.skip_integrity:
                return
            integrity_before["snapshot"] = snapshot_db_integrity(cfg.database_url)

        def _post_run(report: dict[str, Any]) -> None:
            if not args.skip_integrity and "snapshot" in integrity_before:
                after_snap = snapshot_db_integrity(cfg.database_url)
                post_health: dict[str, Any] | None = None
                try:
                    post_health = verify_target_health(cfg.base_url)
                except SafetyError as exc:
                    post_health = {"status": "failed", "database": False, "error": sanitize_message(str(exc))}
                report["integrity"] = evaluate_db_integrity(
                    integrity_before["snapshot"], after_snap, post_health=post_health
                )
            temp_eval = evaluate_suite_report("soak", report, cfg)
            overall_cls = (temp_eval.get("soak_analysis") or {}).get("overall_classification")
            report["progressive_schedule"] = build_progressive_schedule_status(
                profile,
                executed_status=temp_eval.get("status"),
                overall_classification=overall_cls,
            )

        report = asyncio.run(
            run_suite(
                suite_name="soak",
                stages=stages,
                cfg=cfg,
                manifest_path=PERF_DIR / "reports" / "seed_manifest.json",
                report_dir=PERF_DIR / "reports",
                think_ms=args.think_ms,
                target_pid=args.target_pid,
                stop_on_saturation=True,
                watch_paths=args.watch_path,
                app_pool_size=args.app_pool_size,
                live_stop_checker=check_live_soak_early_stop,
                window_stop_checker=_window_checker,
                cooldown_before_recovery_s=cooldown_s,
                extra_report_fields={"soak_budget": budget_contract},
                pre_run_hook=_pre_run,
                post_run_hook=_post_run,
            )
        )
    except SafetyError as exc:
        print(sanitize_message(str(exc)), file=sys.stderr)
        return EXIT_SAFETY_BLOCKED
    except KeyboardInterrupt:
        print("[INTERROMPIDO] Soak encerrado com segurança via Ctrl+C.", file=sys.stderr)
        return EXIT_INTERRUPTED

    if profile and "profile" not in report and "soak_budget" not in report:
        report["profile"] = profile
    evaluation = evaluate_suite_report("soak", report, cfg)
    print(format_evaluation_summary(evaluation))
    if "soak_analysis" in evaluation:
        sa = evaluation["soak_analysis"]
        print(
            f"[soak] classificacao={sa['overall_classification']} "
            f"trends={json.dumps(sa['trends'], ensure_ascii=False)}"
        )
    return int(evaluation["exit_code"])


if __name__ == "__main__":
    raise SystemExit(main())
