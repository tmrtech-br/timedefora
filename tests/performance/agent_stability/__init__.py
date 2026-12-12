"""PS5 ConsoleAgent 5-session stability and resource recovery QA harness (Card #274)."""
from __future__ import annotations

from agent_stability.guards import (
    BLOCKED_LONG_STAGE_STATUS,
    LONG_STAGE_AUTH_ENV,
    PHYSICAL_BENCH_AUTH_ENV,
    ROTATION_PASS_QUALIFIER,
    STABILITY_LONG_STAGES,
    STABILITY_QA_DISCLAIMER,
    assert_long_stage_authorized,
    assert_stability_opt_in,
    build_blocked_long_stages_matrix,
    check_host_readiness_for_stability,
    format_rotation_pass_qualifier,
    sanitize_host_guard_reason,
)
from agent_stability.runner import (
    DEFAULT_JSON_REPORT_NAME,
    DEFAULT_MD_REPORT_NAME,
    get_consoleagent_audit_findings,
    render_markdown_report,
    run_stability_suite,
    validate_stability_report,
)
from agent_stability.scenarios import (
    run_controlled_loopback_5sessions,
    run_five_session_audio_privacy_isolation_scenario,
    run_five_session_rotation_scenario,
    run_stuck_close_failure_scenario,
)
from agent_stability.telemetry import (
    ResourceBudget,
    ResourceSnapshot,
    capture_resource_snapshot,
    evaluate_resource_recovery,
)

__all__ = [
    "BLOCKED_LONG_STAGE_STATUS",
    "DEFAULT_JSON_REPORT_NAME",
    "DEFAULT_MD_REPORT_NAME",
    "LONG_STAGE_AUTH_ENV",
    "PHYSICAL_BENCH_AUTH_ENV",
    "ROTATION_PASS_QUALIFIER",
    "STABILITY_LONG_STAGES",
    "STABILITY_QA_DISCLAIMER",
    "ResourceBudget",
    "ResourceSnapshot",
    "assert_long_stage_authorized",
    "assert_stability_opt_in",
    "build_blocked_long_stages_matrix",
    "capture_resource_snapshot",
    "check_host_readiness_for_stability",
    "evaluate_resource_recovery",
    "format_rotation_pass_qualifier",
    "get_consoleagent_audit_findings",
    "render_markdown_report",
    "run_controlled_loopback_5sessions",
    "run_five_session_audio_privacy_isolation_scenario",
    "run_five_session_rotation_scenario",
    "run_stability_suite",
    "run_stuck_close_failure_scenario",
    "sanitize_host_guard_reason",
    "validate_stability_report",
]
