"""Negative and isolation tests for QA performance safety guards (no real load generated)."""
from __future__ import annotations

import asyncio
import json
import socket
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import httpx
import psutil
import pytest

PERF_DIR = Path(__file__).resolve().parent
if str(PERF_DIR) not in sys.path:
    sys.path.insert(0, str(PERF_DIR))

from config.settings import PerfConfig  # noqa: E402
from fixtures.seed_perf import seed_performance_db  # noqa: E402
from helpers import load_engine, safety  # noqa: E402
from helpers.safety import (  # noqa: E402
    SafetyError,
    assert_full_qa_safety,
    assert_no_external_proxy,
    assert_no_real_credentials,
    assert_perf_opt_in,
    assert_safe_database_url,
    assert_safe_env_flags,
    assert_safe_load_limits,
    assert_safe_target_url,
    create_safe_async_client,
    redact_url_secrets,
    sanitize_message,
    verify_live_database_identity,
    verify_qa_process_identity,
    verify_target_health,
)
from load import run_load  # noqa: E402
from soak import run_soak  # noqa: E402
from spike import run_spike  # noqa: E402
from stress import run_stress  # noqa: E402
from agent import test_agent_capacity_sim  # noqa: E402


SAFE_ENV = {
    "PERF_QA_OPT_IN": "1",
    "APP_ENV": "development",
    "PAYMENT_PROVIDER": "simulated",
    "EMAIL_PROVIDER": "dev",
    "PERF_BASE_URL": "http://127.0.0.1:8019",
    "PERF_FRONTEND_URL": "http://127.0.0.1:3019",
    "PERF_DATABASE_URL": "postgresql://postgres@127.0.0.1:5439/locaplay_perf_test",
}


@pytest.fixture
def clean_qa_env(monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    """Provide a strictly isolated, opt-in local QA environment and clear dangerous vars."""
    for var in (
        *safety.PROXY_ENV_VARS,
        *safety.FORBIDDEN_CREDENTIAL_ENV_VARS,
        *safety.SECRET_KEY_ENV_VARS,
        "DATABASE_URL",
        "TEST_DATABASE_URL",
        "FRONTEND_URL",
        "API_PUBLIC_URL",
        "CORS_ORIGINS",
        "PGHOST",
        "PGSERVICE",
        "PERF_MAX_VUS",
        "PERF_MAX_RPS",
        "PERF_MAX_DURATION_S",
        "PERF_MAX_REQUESTS",
        "PERF_MAX_VU_SECONDS",
        "PERF_MAX_COST_BRL",
    ):
        monkeypatch.delenv(var, raising=False)
    for k, v in SAFE_ENV.items():
        monkeypatch.setenv(k, v)
    return dict(SAFE_ENV)


def _ok_health_transport(overrides: dict[str, Any] | None = None, status: int = 200, headers: dict[str, str] | None = None):
    payload: dict[str, Any] = {
        "status": "ok",
        "database": True,
        "env": "development",
        "payment_provider": "simulated",
        "payments_simulated": True,
        "email_provider": "dev",
        "real_consoles_validated": False,
    }
    if overrides:
        payload.update(overrides)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status_code=status, json=payload, headers=headers)

    return httpx.MockTransport(handler)


# ---------------------------------------------------------------------------
# 1. Opt-in obrigatório e bloqueio por padrão
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("opt_in_val", [None, "", "0", "false", "true", "yes"])
def test_blocks_by_default_without_explicit_opt_in(
    clean_qa_env: dict[str, str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path, opt_in_val: str | None
) -> None:
    if opt_in_val is None:
        monkeypatch.delenv("PERF_QA_OPT_IN", raising=False)
    else:
        monkeypatch.setenv("PERF_QA_OPT_IN", opt_in_val)

    with pytest.raises(SafetyError, match="PERF_QA_OPT_IN=1"):
        assert_perf_opt_in()

    cfg = PerfConfig()
    with pytest.raises(SafetyError, match="PERF_QA_OPT_IN=1"):
        asyncio.run(
            load_engine.run_suite(
                suite_name="load",
                stages=[{"name": "s1", "vus": 1, "duration_s": 5}],
                cfg=cfg,
                manifest_path=tmp_path / "missing_manifest.json",
                report_dir=tmp_path,
                health_transport=_ok_health_transport(),
            )
        )

    with pytest.raises(SafetyError, match="PERF_QA_OPT_IN=1"):
        seed_performance_db(SAFE_ENV["PERF_DATABASE_URL"])


# ---------------------------------------------------------------------------
# 2. Configuração / flags ausentes não assumem simulated/dev/development
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("missing_var", ["APP_ENV", "PAYMENT_PROVIDER", "EMAIL_PROVIDER"])
def test_missing_env_flag_blocks_without_safe_defaults(
    clean_qa_env: dict[str, str], monkeypatch: pytest.MonkeyPatch, missing_var: str
) -> None:
    monkeypatch.delenv(missing_var, raising=False)
    with pytest.raises(SafetyError, match="ausente"):
        assert_safe_env_flags()


@pytest.mark.parametrize("missing_cfg_var", ["PERF_BASE_URL", "PERF_FRONTEND_URL", "PERF_DATABASE_URL"])
def test_missing_target_or_db_config_blocks_by_default(
    clean_qa_env: dict[str, str], monkeypatch: pytest.MonkeyPatch, missing_cfg_var: str
) -> None:
    monkeypatch.delenv(missing_cfg_var, raising=False)
    cfg = PerfConfig()
    with pytest.raises(SafetyError, match="ausente"):
        assert_full_qa_safety(
            cfg,
            stages=[{"name": "s1", "vus": 1, "duration_s": 5}],
            health_transport=_ok_health_transport(),
        )


@pytest.mark.parametrize(
    "var,bad_val",
    [
        ("APP_ENV", "production"),
        ("APP_ENV", "staging"),
        ("APP_ENV", "prod"),
        ("PAYMENT_PROVIDER", "mercadopago"),
        ("EMAIL_PROVIDER", "resend"),
        ("EMAIL_PROVIDER", "smtp"),
    ],
)
def test_unsafe_env_flag_values_blocked(
    clean_qa_env: dict[str, str], monkeypatch: pytest.MonkeyPatch, var: str, bad_val: str
) -> None:
    monkeypatch.setenv(var, bad_val)
    with pytest.raises(SafetyError):
        assert_safe_env_flags()


# ---------------------------------------------------------------------------
# 3. URLs proibidas (produção / externas / truques de userinfo / DNS adulterado)
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "bad_url",
    [
        "https://api.timedefora.com.br",
        "https://timedefora.com.br",
        "http://staging.timedefora.com.br:8000",
        "https://xyz.supabase.co",
        "https://aws-0-sa-east-1.pooler.supabase.com",
        "http://192.168.1.50:8000",
        "http://10.0.0.5:3000",
        "http://127.0.0.1@api.timedefora.com.br",
        "http://user:secret@127.0.0.1:8019",
        "ftp://127.0.0.1:8019",
        "http://127.0.0.1.timedefora.com.br",
    ],
)
def test_forbidden_and_external_urls_blocked(bad_url: str) -> None:
    with pytest.raises(SafetyError):
        assert_safe_target_url(bad_url, check_dns=False)


def test_dns_non_loopback_resolution_blocked(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_getaddrinfo(host: str, port: int, type: int = 0):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("54.210.10.20", port))]

    monkeypatch.setattr(socket, "getaddrinfo", fake_getaddrinfo)
    with pytest.raises(SafetyError, match="não loopback"):
        assert_safe_target_url("http://localhost:8019", check_dns=True)


# ---------------------------------------------------------------------------
# 4. Banco remoto / sem test ou perf / conninfo / live DB identity
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "bad_db",
    [
        "",
        "postgresql://postgres:pw@db.abc123.supabase.co:5432/postgres",
        "postgresql://postgres:pw@aws-0-sa-east-1.pooler.supabase.com:6543/postgres",
        "postgresql://postgres@192.168.0.20:5432/locaplay_perf_test",
        "postgresql://postgres@127.0.0.1:5439/locaplay",
        "postgresql://postgres@127.0.0.1:5439/postgres",
        "postgresql://postgres@127.0.0.1:5439/locaplay_perf_test?host=db.supabase.co",
        "postgresql://postgres@127.0.0.1:5439,db.timedefora.com.br:5432/locaplay_perf_test",
        "host=db.supabase.co port=5432 dbname=locaplay_perf_test user=postgres",
        "postgresql://postgres@127.0.0.1:5439/locaplay_perf_test?service=prod",
    ],
)
def test_forbidden_or_non_isolated_database_urls_blocked(bad_db: str) -> None:
    with pytest.raises(SafetyError):
        assert_safe_database_url(bad_db, check_dns=False)


def test_live_db_identity_rejects_remote_server_or_prod_dbname() -> None:
    class FakeCursor:
        def __init__(self, row):
            self._row = row

        def fetchone(self):
            return self._row

    class FakeConn:
        def __init__(self, row):
            self._row = row

        def execute(self, _sql: str):
            return FakeCursor(self._row)

    with pytest.raises(SafetyError, match="remoto"):
        verify_live_database_identity(FakeConn(("locaplay_perf_test", "52.10.20.30/32")))

    with pytest.raises(SafetyError, match="reservado|descartável"):
        verify_live_database_identity(FakeConn(("locaplay", "127.0.0.1/32")))


# ---------------------------------------------------------------------------
# 5. Proxy e redirect para host externo
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("proxy_var", ["HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "https_proxy"])
def test_proxy_env_var_blocks_before_requests(
    clean_qa_env: dict[str, str], monkeypatch: pytest.MonkeyPatch, proxy_var: str
) -> None:
    monkeypatch.setenv(proxy_var, "http://proxy.evil.com:8080")
    with pytest.raises(SafetyError, match="Proxy"):
        assert_no_external_proxy()
    with pytest.raises(SafetyError, match="Proxy"):
        assert_full_qa_safety(PerfConfig(), health_transport=_ok_health_transport())


def test_http_redirect_to_external_host_blocked_without_following() -> None:
    calls = 0

    def redirect_handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(
            status_code=302,
            headers={"Location": "https://api.timedefora.com.br/health"},
        )

    transport = httpx.MockTransport(redirect_handler)
    with pytest.raises(SafetyError, match="Redirect HTTP 302 bloqueado"):
        verify_target_health("http://127.0.0.1:8019", transport=transport)
    assert calls == 1

    async def attempt_client():
        async with create_safe_async_client("http://127.0.0.1:8019", transport=transport) as client:
            await client.get("/catalog/home")

    with pytest.raises(SafetyError, match="Redirect HTTP 302 bloqueado"):
        asyncio.run(attempt_client())


def test_real_local_http_server_redirect_blocked() -> None:
    class RedirectHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(307)
            self.send_header("Location", "https://api.timedefora.com.br/health")
            self.end_headers()

        def log_message(self, format, *args):
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), RedirectHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with pytest.raises(SafetyError, match="Redirect HTTP 307 bloqueado"):
            verify_target_health(f"http://127.0.0.1:{port}")
    finally:
        server.shutdown()
        server.server_close()


def test_spoofed_host_header_blocked() -> None:
    transport = _ok_health_transport()

    async def attempt():
        async with create_safe_async_client("http://127.0.0.1:8019", transport=transport) as client:
            await client.get("/health", headers={"Host": "api.timedefora.com.br"})

    with pytest.raises(SafetyError, match="Cabeçalho Host proibido"):
        asyncio.run(attempt())


# ---------------------------------------------------------------------------
# 6. Backend local apontando para recurso real / credenciais reais / /health
# ---------------------------------------------------------------------------
def test_local_backend_with_remote_database_url_env_blocked(
    clean_qa_env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql://postgres:pw@db.myproj.supabase.co:5432/postgres")
    cfg = PerfConfig()
    with pytest.raises(SafetyError):
        assert_full_qa_safety(cfg, health_transport=_ok_health_transport())


@pytest.mark.parametrize(
    "cred_var,cred_val",
    [
        ("MP_ACCESS_TOKEN", "APP_USR-123456-secret-token"),
        ("RESEND_API_KEY", "re_live_987654321"),
        ("SUPABASE_SERVICE_ROLE_KEY", "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.secret"),
        ("SUPABASE_URL", "https://myproj.supabase.co"),
        ("GOOGLE_CLIENT_SECRET", "GOCSPX-secret-value"),
        ("CLOUDFLARE_TURN_API_TOKEN", "cf-token-secret"),
    ],
)
def test_real_credentials_blocked_without_exposing_secret(
    clean_qa_env: dict[str, str], monkeypatch: pytest.MonkeyPatch, cred_var: str, cred_val: str
) -> None:
    monkeypatch.setenv(cred_var, cred_val)
    with pytest.raises(SafetyError) as exc_info:
        assert_no_real_credentials()
    msg = str(exc_info.value)
    assert cred_var in msg
    assert cred_val not in msg


@pytest.mark.parametrize(
    "bad_health",
    [
        {"env": "production"},
        {"env": "staging"},
        {"env": ""},
        {"payment_provider": "mercadopago", "payments_simulated": False},
        {"payments_simulated": False},
        {"email_provider": "resend"},
        {"database": False},
        {"status": "degraded"},
        {"real_consoles_validated": True},
    ],
)
def test_health_endpoint_rejects_non_qa_or_unsafe_target(bad_health: dict[str, Any]) -> None:
    transport = _ok_health_transport(bad_health)
    with pytest.raises(SafetyError):
        verify_target_health("http://127.0.0.1:8019", transport=transport)


def test_process_identity_blocks_target_pointing_to_remote_db_or_prod_dir(
    clean_qa_env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    class FakeProc:
        pid = 999999

        def cwd(self) -> str:
            return r"E:\LocadoraOnline\_worktrees\AGY-QA-PERFORMANCE"

        def cmdline(self) -> list[str]:
            return ["python", "-m", "uvicorn", "app.main:app"]

        def environ(self) -> dict[str, str]:
            return {
                "APP_ENV": "development",
                "PAYMENT_PROVIDER": "simulated",
                "EMAIL_PROVIDER": "dev",
                "DATABASE_URL": "postgresql://postgres:secret@db.prod.supabase.co:5432/postgres",
            }

    monkeypatch.setattr(psutil, "Process", lambda pid: FakeProc())
    with pytest.raises(SafetyError, match="Banco remoto/produção proibido"):
        verify_qa_process_identity("http://127.0.0.1:8019", target_pid=999999)

    class FakeProdDirProc(FakeProc):
        def cwd(self) -> str:
            return r"E:\LocadoraOnline\locaplay\backend"

    monkeypatch.setattr(psutil, "Process", lambda pid: FakeProdDirProc())
    with pytest.raises(SafetyError, match="diretório de produção"):
        verify_qa_process_identity("http://127.0.0.1:8019", target_pid=999999)


# ---------------------------------------------------------------------------
# 7. Limites baixos por padrão e bloqueio ao exceder
# ---------------------------------------------------------------------------
def test_default_limits_have_low_ceilings(clean_qa_env: dict[str, str]) -> None:
    cfg = PerfConfig()
    assert cfg.max_vus_limit <= 20
    assert cfg.max_rps_limit <= 50.0
    assert cfg.max_duration_s_limit <= 120
    assert cfg.max_requests_limit <= 2000
    assert cfg.max_vu_seconds_limit <= 1200
    assert cfg.max_cost_brl_limit == 0.0


@pytest.mark.parametrize(
    "bad_stages",
    [
        [{"name": "too_many_vus", "vus": 21, "duration_s": 10}],
        [{"name": "too_long", "vus": 5, "duration_s": 121}],
        [{"name": "s1", "vus": 10, "duration_s": 70}, {"name": "s2", "vus": 10, "duration_s": 60}],
        [{"name": "too_much_vu_s", "vus": 20, "duration_s": 70}],
        [{"name": "too_much_rps", "vus": 5, "duration_s": 10, "target_rps": 51}],
        [{"name": "too_many_reqs", "vus": 5, "duration_s": 50, "target_rps": 45}],
        [{"name": "real_cost", "vus": 1, "duration_s": 5, "estimated_cost_brl": 0.01}],
    ],
)
def test_exceeded_limits_block_before_load(
    clean_qa_env: dict[str, str], bad_stages: list[dict[str, Any]]
) -> None:
    cfg = PerfConfig()
    with pytest.raises(SafetyError):
        assert_safe_load_limits(bad_stages, cfg)


def test_cli_runners_do_not_bypass_max_vus_limit(
    clean_qa_env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sys, "argv", ["run_load.py", "--max-vus", "500"])
    assert run_load.main() == 3

    monkeypatch.setattr(sys, "argv", ["run_stress.py", "--max-vus", "500"])
    assert run_stress.main() == 3

    monkeypatch.setattr(sys, "argv", ["run_spike.py", "--peak-vus", "500"])
    assert run_spike.main() == 3

    monkeypatch.setattr(sys, "argv", ["run_soak.py", "--duration-s", "500"])
    assert run_soak.main() == 3

    monkeypatch.setattr(sys, "argv", ["test_agent_capacity_sim.py", "--max-sessions", "6"])
    assert test_agent_capacity_sim.main() == 3

    monkeypatch.delenv("PERF_QA_OPT_IN", raising=False)
    monkeypatch.setattr(sys, "argv", ["test_agent_capacity_sim.py", "--max-sessions", "1"])
    assert test_agent_capacity_sim.main() == 3


# ---------------------------------------------------------------------------
# 8. Interrupção segura (Ctrl+C / stop_event / timeout) sem vazar carga
# ---------------------------------------------------------------------------
def test_safe_interruption_stops_load_immediately(
    clean_qa_env: dict[str, str], tmp_path: Path
) -> None:
    requests_seen = 0

    async def _run() -> dict[str, Any]:
        nonlocal requests_seen
        stop_event = asyncio.Event()

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal requests_seen
            if request.url.path == "/health":
                return httpx.Response(
                    200,
                    json={
                        "status": "ok",
                        "database": True,
                        "env": "development",
                        "payment_provider": "simulated",
                        "payments_simulated": True,
                        "email_provider": "dev",
                        "real_consoles_validated": False,
                    },
                )
            requests_seen += 1
            if requests_seen >= 2:
                stop_event.set()
            return httpx.Response(200, json={"ok": True})

        cfg = PerfConfig(max_vus_limit=5, max_rps_limit=50.0, max_duration_s_limit=30)
        manifest = {"users": [], "games": [{"id": "1", "slug": "g1"}], "agent_token": ""}

        return await load_engine.run_stage(
            cfg=cfg,
            stage_name="interrupt_test",
            vus=3,
            duration_s=10,
            ramp_up_s=0,
            think_ms=50,
            manifest=manifest,
            auth_sessions=[],
            stop_event=stop_event,
            transport=httpx.MockTransport(handler),
            _preflight_done=False,
        )

    res = asyncio.run(_run())
    assert res["interrupted"] is True
    assert requests_seen <= 5
    assert res["configured_duration_s"] == 10
    assert res["duration_s"] < 3.0


def test_mid_suite_redirect_aborts_immediately(
    clean_qa_env: dict[str, str], tmp_path: Path
) -> None:
    manifest_file = tmp_path / "seed_manifest.json"
    manifest_file.write_text(json.dumps({"users": [], "games": [], "agent_token": ""}), encoding="utf-8")

    def health_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "status": "ok",
                "database": True,
                "env": "development",
                "payment_provider": "simulated",
                "payments_simulated": True,
                "email_provider": "dev",
                "real_consoles_validated": False,
            },
        )

    def load_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            302,
            headers={"Location": "https://api.timedefora.com.br/catalog/home"},
        )

    cfg = PerfConfig(max_vus_limit=2, max_rps_limit=10.0, max_duration_s_limit=10)
    with pytest.raises(SafetyError, match="Redirect HTTP 302 bloqueado"):
        asyncio.run(
            load_engine.run_suite(
                suite_name="load",
                stages=[{"name": "s1", "vus": 1, "duration_s": 5}],
                cfg=cfg,
                manifest_path=manifest_file,
                report_dir=tmp_path,
                think_ms=10,
                health_transport=httpx.MockTransport(health_handler),
                load_transport=httpx.MockTransport(load_handler),
            )
        )


# ---------------------------------------------------------------------------
# 9. Redação de segredos em mensagens e relatórios
# ---------------------------------------------------------------------------
def test_secrets_are_redacted_in_errors_and_helpers() -> None:
    secret_pw = "SuperSecretProdPass987!"
    secret_tok = "tok_live_abc123xyz"
    raw = f"postgresql://postgres:{secret_pw}@db.proj.supabase.co:5432/postgres?token={secret_tok}"

    redacted = redact_url_secrets(raw)
    assert secret_pw not in redacted
    assert secret_tok not in redacted
    assert "***" in redacted

    msg = sanitize_message(f"Authorization: Bearer {secret_tok} url={raw}")
    assert secret_pw not in msg
    assert secret_tok not in msg

    with pytest.raises(SafetyError) as exc_info:
        assert_safe_database_url(raw, check_dns=False)
    assert secret_pw not in str(exc_info.value)
    assert secret_tok not in str(exc_info.value)

    with pytest.raises(SafetyError) as url_exc:
        assert_safe_target_url(f"https://api.timedefora.com.br/?token={secret_tok}", check_dns=False)
    assert secret_tok not in str(url_exc.value)


# ---------------------------------------------------------------------------
# 10. R1-R4: falhar fechado em processo não inspecionável, stages=None, DB estrito e DNS rebinding
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("deny_method", ["environ", "cwd", "cmdline"])
def test_r1_uninspectable_target_process_fails_closed(
    clean_qa_env: dict[str, str], monkeypatch: pytest.MonkeyPatch, deny_method: str
) -> None:
    class DeniedProc:
        pid = 42424

        def cwd(self) -> str:
            if deny_method == "cwd":
                raise psutil.AccessDenied(self.pid)
            return r"E:\LocadoraOnline\_worktrees\AGY-QA-PERFORMANCE"

        def cmdline(self) -> list[str]:
            if deny_method == "cmdline":
                raise psutil.AccessDenied(self.pid)
            return ["python", "-m", "uvicorn", "app.main:app"]

        def environ(self) -> dict[str, str]:
            if deny_method == "environ":
                raise psutil.AccessDenied(self.pid)
            return {
                "APP_ENV": "development",
                "PAYMENT_PROVIDER": "simulated",
                "EMAIL_PROVIDER": "dev",
                "DATABASE_URL": SAFE_ENV["PERF_DATABASE_URL"],
            }

    monkeypatch.setattr(psutil, "Process", lambda pid: DeniedProc())
    with pytest.raises(SafetyError):
        verify_qa_process_identity("http://127.0.0.1:8019", target_pid=42424)


def test_r1_missing_listener_or_net_connections_denied_fails_closed(
    clean_qa_env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(psutil, "net_connections", lambda kind="inet": [])
    with pytest.raises(SafetyError, match="listener"):
        verify_qa_process_identity("http://127.0.0.1:8019")

    def deny_conns(kind="inet"):
        raise psutil.AccessDenied(0)

    monkeypatch.setattr(psutil, "net_connections", deny_conns)
    with pytest.raises(SafetyError):
        verify_qa_process_identity("http://127.0.0.1:8019")


def test_r2_stages_none_enforces_low_default_limits(clean_qa_env: dict[str, str]) -> None:
    res = assert_full_qa_safety(
        PerfConfig(),
        stages=None,
        health_transport=_ok_health_transport(),
    )
    assert res["limits"] is not None
    assert res["limits"]["peak_vus"] <= 20

    with pytest.raises(SafetyError):
        assert_full_qa_safety(
            PerfConfig(max_vus_limit=500),
            stages=None,
            health_transport=_ok_health_transport(),
        )

    with pytest.raises(SafetyError):
        assert_full_qa_safety(
            PerfConfig(max_duration_s_limit=3600),
            stages=None,
            health_transport=_ok_health_transport(),
        )


@pytest.mark.parametrize(
    "bad_db",
    [
        "postgresql://postgres@127.0.0.1:5439/prod_test",
        "postgresql://postgres@127.0.0.1:5439/test_prod",
        "postgresql://postgres@127.0.0.1:5439/production_perf",
        "postgresql://postgres@127.0.0.1:5439/live_test",
        "postgresql://postgres@127.0.0.1:5439/staging_perf",
        "postgresql://postgres@127.0.0.1:5439/mytestapp",
    ],
)
def test_r3_strict_disposable_db_naming_blocks_prod_substrings(bad_db: str) -> None:
    with pytest.raises(SafetyError):
        assert_safe_database_url(bad_db, check_dns=False)

    class FakeCursor:
        def __init__(self, row):
            self._row = row

        def fetchone(self):
            return self._row

    class FakeConn:
        def __init__(self, row):
            self._row = row

        def execute(self, _sql: str):
            return FakeCursor(self._row)

    dbname = bad_db.rsplit("/", 1)[-1]
    with pytest.raises(SafetyError):
        verify_live_database_identity(FakeConn((dbname, "127.0.0.1/32")))


@pytest.mark.parametrize(
    "good_db",
    [
        "postgresql://postgres@127.0.0.1:5439/locaplay_perf_test",
        "postgresql://postgres@127.0.0.1:5439/locaplay_test",
        "postgresql://postgres@127.0.0.1:5439/perf_qa",
        "postgresql://postgres@127.0.0.1:5439/test_db",
    ],
)
def test_r3_strict_disposable_db_allows_valid_names(good_db: str) -> None:
    assert assert_safe_database_url(good_db, check_dns=False) == good_db


def test_r4_dns_rebinding_detected_on_request_time(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = 0

    def rebinding_getaddrinfo(host: str, port: int, *args: Any, **kwargs: Any):
        nonlocal calls
        calls += 1
        if calls == 1:
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", port))]
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("54.1.2.3", port))]

    monkeypatch.setattr(socket, "getaddrinfo", rebinding_getaddrinfo)
    with safety.create_safe_sync_client("http://localhost:8019") as client:
        with pytest.raises(SafetyError, match="não loopback"):
            client.get("/catalog/home")

    calls = 0

    async def attempt_async() -> None:
        async with create_safe_async_client("http://localhost:8019") as client:
            await client.get("/catalog/home")

    with pytest.raises(SafetyError, match="não loopback"):
        asyncio.run(attempt_async())
