"""Safety guards ensuring performance tests ONLY run against isolated local QA environments."""
from __future__ import annotations

import ipaddress
import math
import os
import re
import socket
import uuid
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse, urlunparse

import httpx
import psutil

try:
    from psycopg.conninfo import conninfo_to_dict
except ImportError:  # pragma: no cover - fallback when psycopg is absent
    conninfo_to_dict = None


class SafetyError(RuntimeError):
    """Raised when any QA performance isolation or safety guard blocks execution."""


ALLOWED_HOSTS = {"127.0.0.1", "localhost", "::1"}
ALLOWED_LOCAL_ENVS = {"development", "test", "qa", "local"}
FORBIDDEN_ENVS = {"production", "prod", "staging", "stage", "stg", "preview", "live"}

FORBIDDEN_DOMAINS = (
    "timedefora.com.br",
    "api.timedefora.com.br",
    "supabase.co",
    "supabase.com",
    "pooler.supabase.com",
    "mercadopago.com",
    "mercadopago.com.br",
    "api.mercadopago.com",
    "resend.com",
    "api.resend.com",
    "googleapis.com",
    "cloudflare.com",
)

FORBIDDEN_CREDENTIAL_ENV_VARS = (
    "MP_ACCESS_TOKEN",
    "MP_WEBHOOK_SECRET",
    "RESEND_API_KEY",
    "SMTP_HOST",
    "SMTP_USER",
    "SMTP_PASSWORD",
    "SUPABASE_URL",
    "SUPABASE_SERVICE_ROLE_KEY",
    "SUPABASE_ANON_KEY",
    "GOOGLE_CLIENT_ID",
    "GOOGLE_CLIENT_SECRET",
    "CLOUDFLARE_TURN_KEY_ID",
    "CLOUDFLARE_TURN_API_TOKEN",
    "OPENAI_API_KEY",
    "ANTHROPIC_API_KEY",
    "GEMINI_API_KEY",
    "GOOGLE_API_KEY",
)

SECRET_KEY_ENV_VARS = (
    "APP_SECRET_KEY",
    "DELETION_EMAIL_HMAC_KEYS",
    "TDF_CLIENT_IP_SECRET",
    "TDF_CLIENT_IP_SECRET_PREV",
)

LIVE_SECRET_PREFIXES = (
    "app_usr-",
    "re_",
    "sk-",
    "sk_",
    "ghp_",
    "gho_",
    "eyj",
    "sb_secret_",
    "sbp_",
)

PROXY_ENV_VARS = (
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "ALL_PROXY",
    "http_proxy",
    "https_proxy",
    "all_proxy",
)

RESERVED_FORBIDDEN_DB_NAMES = {
    "postgres",
    "template0",
    "template1",
    "production",
    "prod",
    "main",
    "locaplay",
}
FORBIDDEN_DB_SUBSTRINGS = (
    "prod",
    "production",
    "staging",
    "stage",
    "stg",
    "live",
    "release",
)
_DISPOSABLE_DB_NAME_RE = re.compile(
    r"^(?:(?:perf|test)(?:_[a-z0-9]+)*|[a-z0-9]+(?:_[a-z0-9]+)*_(?:perf|test))$"
)

DEFAULT_MAX_VUS = 20
DEFAULT_MAX_RPS = 50.0
DEFAULT_MAX_DURATION_S = 120
DEFAULT_MAX_REQUESTS = 2000
DEFAULT_MAX_VU_SECONDS = 1200
DEFAULT_MAX_COST_BRL = 0.0
DEFAULT_MAX_AGENT_SESSIONS = 2

# Independent hard ceilings: never expandable by CLI flags or env overrides.
ABSOLUTE_MAX_VUS = 500
ABSOLUTE_MAX_RPS = 500.0
ABSOLUTE_MAX_DURATION_S = 14400
ABSOLUTE_MAX_REQUESTS = 500_000
ABSOLUTE_MAX_VU_SECONDS = 2_000_000
ABSOLUTE_MAX_COST_BRL = 0.0

LONG_SOAK_MIN_DURATION_S = 7200  # >= 2h requires dedicated window authorization
LONG_SOAK_AUTH_ENV_VAR = "PERF_SOAK_LONG_AUTH"
LONG_SOAK_PROFILES = {"2h", "4h"}
_LONG_SOAK_AUTH_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{2,63}$")
_TRIVIAL_AUTH_PLACEHOLDERS = {"1", "0", "true", "false", "yes", "no", "sim", "nao", "ok", "on"}

_CONNINFO_SECRET_RE = re.compile(r"(?i)\b(password|pass|token|secret|apikey|api_key|key)=([^\s]+)")
_QUERY_SECRET_RE = re.compile(r"(?i)([?&](?:password|pass|token|secret|apikey|api_key|key)=)([^&\s]+)")
_BEARER_RE = re.compile(r"(?i)\b(Bearer\s+)[A-Za-z0-9._\-+/=]+")
_EMBEDDED_URL_RE = re.compile(r"[a-zA-Z][a-zA-Z0-9+.-]*://[^\s'\"<>]+")


def _redact_single_url(url: str) -> str:
    try:
        parsed = urlparse(url)
        if parsed.username is not None or parsed.password is not None:
            host_part = parsed.hostname or ""
            if ":" in host_part and not host_part.startswith("["):
                host_part = f"[{host_part}]"
            port_part = f":{parsed.port}" if parsed.port else ""
            netloc = f"***@{host_part}{port_part}"
            return urlunparse(parsed._replace(netloc=netloc))
    except ValueError:
        return "<redacted-url>"
    return url


def redact_url_secrets(raw: str) -> str:
    """Strip credentials, passwords, and token parameters from URLs/conninfo strings."""
    if not raw:
        return ""
    cleaned = _CONNINFO_SECRET_RE.sub(r"\1=***", raw)
    cleaned = _QUERY_SECRET_RE.sub(r"\1***", cleaned)
    return _EMBEDDED_URL_RE.sub(lambda m: _redact_single_url(m.group(0)), cleaned)


def sanitize_message(text: str) -> str:
    """Redact bearer tokens and inline secrets from log/error text."""
    return _BEARER_RE.sub(r"\1***", redact_url_secrets(text))


def _contains_forbidden_domain(value: str) -> bool:
    lower = value.lower()
    return any(dom in lower for dom in FORBIDDEN_DOMAINS)


def _normalize_host(host: str | None) -> str:
    if not host:
        return ""
    h = host.strip().lower()
    if h.startswith("[") and h.endswith("]"):
        h = h[1:-1]
    return h


def _is_production_directory(path_str: str) -> bool:
    if not path_str:
        return False
    norm = path_str.replace("/", "\\").lower()
    # Explicitly block main production tree (E:\LocadoraOnline\locaplay), never _worktrees.
    if "\\_worktrees\\" in norm:
        return False
    return bool(re.search(r"(^|\\)locaplay(\\|$)", norm))


def assert_perf_opt_in() -> None:
    """Block by default unless explicit opt-in PERF_QA_OPT_IN=1 is present."""
    raw = os.getenv("PERF_QA_OPT_IN")
    if raw is None or raw.strip() != "1":
        raise SafetyError(
            "[BLOQUEADO POR SEGURANÇA] Execução de carga bloqueada por padrão. "
            "Defina PERF_QA_OPT_IN=1 explicitamente para autorizar QA em ambiente local isolado."
        )


def assert_long_soak_authorization(
    *,
    profile: str | None = None,
    total_duration_s: int | None = None,
) -> str | None:
    """Require dedicated PERF_SOAK_LONG_AUTH=<window_id> gate for >=2h soak runs (fail-closed)."""
    is_long = (profile in LONG_SOAK_PROFILES) or (
        total_duration_s is not None
        and not isinstance(total_duration_s, bool)
        and int(total_duration_s) >= LONG_SOAK_MIN_DURATION_S
    )
    if not is_long:
        return None

    raw = os.getenv(LONG_SOAK_AUTH_ENV_VAR)
    val = raw.strip() if isinstance(raw, str) else ""
    if (
        not val
        or val.lower() in _TRIVIAL_AUTH_PLACEHOLDERS
        or not _LONG_SOAK_AUTH_ID_RE.fullmatch(val)
    ):
        scope = f"perfil={profile!r}" if profile else f"duração={total_duration_s}s"
        raise SafetyError(
            f"[BLOQUEADO POR SEGURANÇA] Soak longo (>=2h; {scope}) exige autorização explícita de janela "
            f"via {LONG_SOAK_AUTH_ENV_VAR}=<id_janela> (3-64 chars alfanuméricos/._:-, ex.: janela-265-2h)."
        )
    return val


def assert_no_external_proxy() -> None:
    """Block if any HTTP/HTTPS/ALL proxy environment variable is configured."""
    for var in PROXY_ENV_VARS:
        val = os.getenv(var)
        if val is not None and val.strip() != "":
            raise SafetyError(
                f"[BLOQUEADO POR SEGURANÇA] Proxy configurado em {var}; "
                "proxies são proibidos para impedir vazamento de tráfego."
            )


def assert_host_resolves_loopback(host: str, port: int = 80) -> None:
    """Resolve host via OS/DNS and assert every returned IP is strictly loopback."""
    norm = _normalize_host(host)
    if norm not in ALLOWED_HOSTS:
        raise SafetyError(f"[BLOQUEADO POR SEGURANÇA] Host não local para resolução: {norm!r}.")
    try:
        infos = socket.getaddrinfo(norm, port, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise SafetyError(
            f"[BLOQUEADO POR SEGURANÇA] Falha ao resolver host local {norm!r}: {type(exc).__name__}."
        ) from exc
    if not infos:
        raise SafetyError(f"[BLOQUEADO POR SEGURANÇA] Nenhum endereço resolvido para {norm!r}.")
    for _, _, _, _, sockaddr in infos:
        raw_ip = str(sockaddr[0]).split("%")[0]
        try:
            ip = ipaddress.ip_address(raw_ip)
        except ValueError as exc:
            raise SafetyError(f"[BLOQUEADO POR SEGURANÇA] Endereço IP inválido resolvido para {norm!r}.") from exc
        if not ip.is_loopback:
            raise SafetyError(
                f"[BLOQUEADO POR SEGURANÇA] Host {norm!r} resolveu para IP não loopback ({raw_ip}); "
                "possível redirecionamento ou adulteração de DNS/hosts."
            )


def assert_safe_target_url(url: str | None, *, label: str = "alvo", check_dns: bool = True) -> str:
    """Abort immediately if URL is missing, credentialed, forbidden, or not strictly local."""
    if not isinstance(url, str) or not url.strip():
        raise SafetyError(f"[BLOQUEADO POR SEGURANÇA] URL de {label} ausente; ausência = bloqueio.")
    candidate = url.strip()
    if any(ch.isspace() for ch in candidate):
        raise SafetyError(f"[BLOQUEADO POR SEGURANÇA] URL de {label} contém espaços/quebras inválidas.")

    parsed = urlparse(candidate)
    if parsed.scheme.lower() not in ("http", "https"):
        raise SafetyError(
            f"[BLOQUEADO POR SEGURANÇA] Esquema inválido na URL de {label}: {parsed.scheme!r}."
        )
    if parsed.username is not None or parsed.password is not None:
        raise SafetyError(
            f"[BLOQUEADO POR SEGURANÇA] URL de {label} não pode conter credenciais ou '@'."
        )

    if parsed.port == 8000:
        raise SafetyError("[BLOQUEADO POR SEGURANÇA] Porta 8000 reservada para produção.")
    host = _normalize_host(parsed.hostname)
    if _contains_forbidden_domain(candidate) or _contains_forbidden_domain(host) or host not in ALLOWED_HOSTS:
        raise SafetyError(
            f"[BLOQUEADO POR SEGURANÇA] Alvo proibido para {label}: {redact_url_secrets(candidate)!r}. "
            "Use apenas 127.0.0.1, localhost ou ::1."
        )

    if check_dns:
        port = parsed.port or (443 if parsed.scheme.lower() == "https" else 80)
        assert_host_resolves_loopback(host, port)

    return candidate.rstrip("/")


def _extract_db_fields(db_url: str) -> tuple[list[str], str, int, list[str]]:
    """Extract host list, dbname, port, and auxiliary flags from URI or libpq conninfo."""
    hosts: list[str] = []
    dbname = ""
    port = 5432
    services: list[str] = []

    if "://" in db_url:
        parsed = urlparse(db_url)
        if parsed.scheme.lower() not in ("postgresql", "postgres", "postgresql+psycopg"):
            raise SafetyError(
                f"[BLOQUEADO POR SEGURANÇA] Esquema de banco inválido: {parsed.scheme!r}."
            )
        netloc = parsed.netloc.rsplit("@", 1)[-1]
        for chunk in netloc.split(","):
            chunk = chunk.strip()
            if not chunk:
                continue
            sub = urlparse(f"postgresql://{chunk}")
            if sub.hostname:
                hosts.append(_normalize_host(sub.hostname))
            if sub.port:
                port = sub.port
        dbname = (parsed.path or "").lstrip("/").strip().lower()
        qs = parse_qs(parsed.query, keep_blank_values=True)
        for q_key in ("host", "hostaddr"):
            for val in qs.get(q_key, []):
                for part in val.split(","):
                    if part.strip():
                        hosts.append(_normalize_host(part))
        services.extend(s for s in qs.get("service", []) if s.strip())
    elif conninfo_to_dict is not None:
        try:
            info = conninfo_to_dict(db_url)
        except Exception as exc:
            raise SafetyError("[BLOQUEADO POR SEGURANÇA] String de conexão de banco inválida.") from exc
        for k in ("host", "hostaddr"):
            raw_h = str(info.get(k) or "").strip()
            for part in raw_h.split(","):
                if part.strip():
                    hosts.append(_normalize_host(part))
        dbname = str(info.get("dbname") or "").strip().lower()
        if info.get("port"):
            try:
                port = int(str(info["port"]))
            except ValueError:
                pass
        if info.get("service"):
            services.append(str(info["service"]))
    else:
        raise SafetyError("[BLOQUEADO POR SEGURANÇA] Formato de URL de banco não suportado.")

    return hosts, dbname, port, services


def _assert_disposable_db_name(dbname: str) -> None:
    if not dbname or dbname in RESERVED_FORBIDDEN_DB_NAMES:
        raise SafetyError(
            f"[BLOQUEADO POR SEGURANÇA] Nome do banco {dbname!r} reservado ou ausente."
        )
    if any(sub in dbname for sub in FORBIDDEN_DB_SUBSTRINGS):
        raise SafetyError(
            f"[BLOQUEADO POR SEGURANÇA] Nome do banco {dbname!r} contém substring proibida de produção/staging."
        )
    if not _DISPOSABLE_DB_NAME_RE.fullmatch(dbname):
        raise SafetyError(
            f"[BLOQUEADO POR SEGURANÇA] Nome do banco {dbname!r} deve seguir padrão descartável "
            "(prefixo/sufixo 'perf_'/'_perf' ou 'test_'/'_test')."
        )


def assert_safe_database_url(db_url: str | None, *, check_dns: bool = True) -> str:
    """Abort immediately if database URL is missing, remote, forbidden, or not test/perf."""
    if not isinstance(db_url, str) or not db_url.strip():
        raise SafetyError("[BLOQUEADO POR SEGURANÇA] URL de banco ausente; ausência = bloqueio.")
    candidate = db_url.strip()

    if _contains_forbidden_domain(candidate):
        raise SafetyError("[BLOQUEADO POR SEGURANÇA] Banco remoto/produção proibido.")

    hosts, dbname, port, services = _extract_db_fields(candidate)
    if services:
        raise SafetyError("[BLOQUEADO POR SEGURANÇA] Parâmetro PGSERVICE/service é proibido no banco de QA.")
    if not hosts:
        raise SafetyError(
            "[BLOQUEADO POR SEGURANÇA] Host do banco ausente; exija host explícito 127.0.0.1/localhost/::1."
        )
    for host in hosts:
        if _contains_forbidden_domain(host) or host not in ALLOWED_HOSTS:
            raise SafetyError(
                f"[BLOQUEADO POR SEGURANÇA] Host de banco não local: {host!r}. "
                "Use apenas banco PostgreSQL local isolado."
            )
        if check_dns:
            assert_host_resolves_loopback(host, port)

    _assert_disposable_db_name(dbname)
    return candidate


def _assert_safe_env_mapping(env: dict[str, str] | os._Environ[str], *, context: str = "ambiente") -> None:
    """Validate env flags, credentials, and embedded target/database URLs without defaults."""
    for var in PROXY_ENV_VARS:
        val = env.get(var)
        if val is not None and val.strip() != "":
            raise SafetyError(
                f"[BLOQUEADO POR SEGURANÇA] Proxy configurado em {var} ({context}); proxies são proibidos."
            )

    for var in FORBIDDEN_CREDENTIAL_ENV_VARS:
        val = env.get(var)
        if val is not None and val.strip() != "":
            raise SafetyError(
                f"[BLOQUEADO POR SEGURANÇA] Credencial real/externa detectada em {var} ({context}); "
                "remova antes de rodar QA."
            )

    for var in SECRET_KEY_ENV_VARS:
        val = (env.get(var) or "").strip()
        if not val:
            continue
        low = val.lower()
        if any(low.startswith(pref) for pref in LIVE_SECRET_PREFIXES):
            raise SafetyError(
                f"[BLOQUEADO POR SEGURANÇA] Segredo com formato de chave externa/produção em {var} ({context})."
            )

    if (env.get("PGSERVICE") or "").strip():
        raise SafetyError(f"[BLOQUEADO POR SEGURANÇA] PGSERVICE proibido ({context}).")
    pghost = (env.get("PGHOST") or "").strip()
    if pghost and _normalize_host(pghost) not in ALLOWED_HOSTS:
        raise SafetyError(f"[BLOQUEADO POR SEGURANÇA] PGHOST não local ({context}).")

    for db_var in ("DATABASE_URL", "TEST_DATABASE_URL", "PERF_DATABASE_URL"):
        db_val = env.get(db_var)
        if db_val is not None and db_val.strip() != "":
            assert_safe_database_url(db_val, check_dns=False)

    for url_var in ("FRONTEND_URL", "API_PUBLIC_URL", "PERF_BASE_URL", "PERF_FRONTEND_URL"):
        url_val = env.get(url_var)
        if url_val is not None and url_val.strip() != "":
            assert_safe_target_url(url_val, label=url_var, check_dns=False)

    cors_raw = (env.get("CORS_ORIGINS") or "").strip()
    if cors_raw:
        for origin in cors_raw.split(","):
            if origin.strip():
                assert_safe_target_url(origin.strip(), label="CORS_ORIGINS", check_dns=False)

    raw_env = env.get("APP_ENV")
    if raw_env is None or not raw_env.strip():
        raise SafetyError(
            f"[BLOQUEADO POR SEGURANÇA] APP_ENV ausente ({context}); ausência não assume development."
        )
    app_env = raw_env.strip().lower()
    if app_env in FORBIDDEN_ENVS or app_env not in ALLOWED_LOCAL_ENVS:
        raise SafetyError(
            f"[BLOQUEADO POR SEGURANÇA] APP_ENV={app_env!r} proibido ({context}); "
            "use apenas ambiente local isolado (ex.: 'development' ou 'test')."
        )

    raw_pay = env.get("PAYMENT_PROVIDER")
    if raw_pay is None or not raw_pay.strip():
        raise SafetyError(
            f"[BLOQUEADO POR SEGURANÇA] PAYMENT_PROVIDER ausente ({context}); ausência não assume simulated."
        )
    payment = raw_pay.strip().lower()
    if payment != "simulated":
        raise SafetyError(
            f"[BLOQUEADO POR SEGURANÇA] PAYMENT_PROVIDER={payment!r} proibido ({context}); use 'simulated'."
        )

    raw_email = env.get("EMAIL_PROVIDER")
    if raw_email is None or not raw_email.strip():
        raise SafetyError(
            f"[BLOQUEADO POR SEGURANÇA] EMAIL_PROVIDER ausente ({context}); ausência não assume dev."
        )
    email = raw_email.strip().lower()
    if email != "dev":
        raise SafetyError(
            f"[BLOQUEADO POR SEGURANÇA] EMAIL_PROVIDER={email!r} proibido ({context}); use 'dev'."
        )


def assert_no_real_credentials() -> None:
    """Verify no external provider credentials or remote DB/URL env vars are present."""
    for var in FORBIDDEN_CREDENTIAL_ENV_VARS:
        val = os.getenv(var)
        if val is not None and val.strip() != "":
            raise SafetyError(
                f"[BLOQUEADO POR SEGURANÇA] Credencial real/externa detectada em {var}; "
                "remova antes de rodar QA."
            )
    for var in SECRET_KEY_ENV_VARS:
        val = (os.getenv(var) or "").strip()
        if val and any(val.lower().startswith(pref) for pref in LIVE_SECRET_PREFIXES):
            raise SafetyError(
                f"[BLOQUEADO POR SEGURANÇA] Segredo com formato de chave externa/produção em {var}."
            )


def assert_safe_env_flags() -> None:
    """Verify required QA env flags are explicitly set to safe local/simulated values."""
    _assert_safe_env_mapping(os.environ, context="processo QA")


def _validate_target_process(proc: psutil.Process) -> dict[str, Any]:
    """Fail-closed inspection of target process (cwd, cmdline, environ)."""
    try:
        cwd = proc.cwd()
    except (psutil.AccessDenied, psutil.NoSuchProcess) as exc:
        raise SafetyError(
            f"[BLOQUEADO POR SEGURANÇA] Não foi possível inspecionar cwd do processo alvo PID={proc.pid} "
            f"({type(exc).__name__})."
        ) from exc
    if _is_production_directory(cwd):
        raise SafetyError(
            "[BLOQUEADO POR SEGURANÇA] Processo alvo está rodando no diretório de produção."
        )

    try:
        cmdline = proc.cmdline()
    except (psutil.AccessDenied, psutil.NoSuchProcess) as exc:
        raise SafetyError(
            f"[BLOQUEADO POR SEGURANÇA] Não foi possível inspecionar cmdline do processo alvo PID={proc.pid} "
            f"({type(exc).__name__})."
        ) from exc
    for arg in cmdline:
        if _is_production_directory(arg) or _contains_forbidden_domain(arg):
            raise SafetyError(
                "[BLOQUEADO POR SEGURANÇA] Linha de comando do processo alvo aponta para produção/domínio proibido."
            )

    try:
        proc_env = proc.environ()
    except (psutil.AccessDenied, psutil.NoSuchProcess) as exc:
        raise SafetyError(
            f"[BLOQUEADO POR SEGURANÇA] Não foi possível inspecionar variáveis de ambiente do processo alvo "
            f"PID={proc.pid} ({type(exc).__name__})."
        ) from exc

    _assert_safe_env_mapping(proc_env, context=f"processo alvo PID={proc.pid}")
    return {"pid": proc.pid, "cwd": cwd, "inspected_env": True}


def verify_qa_process_identity(
    base_url: str,
    target_pid: int | None = None,
    *,
    require_listener: bool = True,
) -> dict[str, Any]:
    """Verify current QA runner and local target process are NOT production instances (fail-closed)."""
    cwd = str(Path.cwd().resolve())
    if _is_production_directory(cwd) or _is_production_directory(str(Path(__file__).resolve())):
        raise SafetyError(
            "[BLOQUEADO POR SEGURANÇA] Executor QA está dentro da pasta de produção."
        )

    parsed = urlparse(base_url)
    target_port = parsed.port or (443 if parsed.scheme.lower() == "https" else 80)
    inspected: dict[str, Any] | None = None

    if target_pid is not None:
        try:
            proc = psutil.Process(target_pid)
        except psutil.NoSuchProcess as exc:
            raise SafetyError(
                f"[BLOQUEADO POR SEGURANÇA] target_pid={target_pid} não existe."
            ) from exc
        inspected = _validate_target_process(proc)
    if require_listener or target_pid is not None:
        try:
            conns = psutil.net_connections(kind="inet")
        except (psutil.AccessDenied, OSError) as exc:
            raise SafetyError(
                f"[BLOQUEADO POR SEGURANÇA] Falha ao listar listeners locais ({type(exc).__name__}); "
                "identidade do processo alvo não pode ser verificada."
            ) from exc
        seen_pids: set[int] = set()
        # Resolve only addresses for the requested host; a listener on another
        # loopback address at the same port cannot attest this destination.
        try:
            addresses = {info[4][0] for info in socket.getaddrinfo(
                parsed.hostname, target_port, type=socket.SOCK_STREAM
            )}
        except OSError as exc:
            raise SafetyError("[BLOQUEADO POR SEGURANÇA] Host do listener não resolvido.") from exc
        wildcard_addresses = {
            "::" if ":" in address else "0.0.0.0" for address in addresses
        }
        for c in conns:
            if c.status == psutil.CONN_LISTEN and c.laddr and c.laddr.port == target_port:
                if c.laddr.ip not in addresses | wildcard_addresses:
                    continue
                pid = c.pid
                if not pid:
                    raise SafetyError(
                        f"[BLOQUEADO POR SEGURANÇA] Listener na porta {target_port} sem PID inspecionável."
                    )
                if pid in seen_pids:
                    continue
                seen_pids.add(pid)
                try:
                    listener = psutil.Process(pid)
                    if target_pid is not None and pid != target_pid:
                        # Only a direct ancestry chain is evidence; siblings
                        # sharing a supervisor are not an association.
                        target = psutil.Process(target_pid)
                        if (target_pid not in {p.pid for p in listener.parents()}
                                and pid not in {p.pid for p in target.parents()}):
                            raise SafetyError("[BLOQUEADO POR SEGURANÇA] PID sem vínculo com listener do destino.")
                    inspected = _validate_target_process(listener)
                except psutil.NoSuchProcess as exc:
                    raise SafetyError(
                        f"[BLOQUEADO POR SEGURANÇA] Processo listener PID={pid} encerrou durante inspeção."
                    ) from exc
                except psutil.AccessDenied as exc:
                    raise SafetyError("[BLOQUEADO POR SEGURANÇA] Associação do listener não inspecionável.") from exc
        if not seen_pids:
            raise SafetyError(
                f"[BLOQUEADO POR SEGURANÇA] Nenhum listener local inspecionável encontrado na porta {target_port}."
            )

    return {
        "qa_run_id": uuid.uuid4().hex[:12],
        "runner_pid": os.getpid(),
        "worktree": cwd,
        "target_process": inspected,
    }


def _safe_request_hook_sync(request: httpx.Request, *, check_dns: bool = True) -> None:
    """Revalidate proxy, URL allowlist, DNS loopback (anti-rebinding), and Host header per request."""
    assert_no_external_proxy()
    assert_safe_target_url(str(request.url), label="requisição HTTP", check_dns=check_dns)
    host_hdr = request.headers.get("host")
    if host_hdr:
        hdr_host = _normalize_host(host_hdr.split(":", 1)[0])
        if _contains_forbidden_domain(hdr_host) or hdr_host not in ALLOWED_HOSTS:
            raise SafetyError(
                f"[BLOQUEADO POR SEGURANÇA] Cabeçalho Host proibido na requisição: {hdr_host!r}."
            )


def _safe_response_hook_sync(response: httpx.Response) -> None:
    if 300 <= response.status_code < 400:
        loc = response.headers.get("location", "")
        raise SafetyError(
            f"[BLOQUEADO POR SEGURANÇA] Redirect HTTP {response.status_code} bloqueado "
            f"(destino: {redact_url_secrets(loc) or '<vazio>'})."
        )


def _make_sync_request_hook(check_dns: bool):
    def _hook(request: httpx.Request) -> None:
        _safe_request_hook_sync(request, check_dns=check_dns)

    return _hook


def _make_async_request_hook(check_dns: bool):
    async def _hook(request: httpx.Request) -> None:
        _safe_request_hook_sync(request, check_dns=check_dns)

    return _hook


async def _safe_response_hook_async(response: httpx.Response) -> None:
    _safe_response_hook_sync(response)


def create_safe_sync_client(
    base_url: str,
    *,
    timeout: float = 10.0,
    transport: httpx.BaseTransport | None = None,
    **kwargs: Any,
) -> httpx.Client:
    """Create a sync httpx.Client locked to local URLs with redirects, proxies, and DNS rebinding blocked."""
    check_dns = transport is None
    safe_base = assert_safe_target_url(base_url, label="API", check_dns=check_dns)
    assert_no_external_proxy()
    return httpx.Client(
        base_url=safe_base,
        timeout=timeout,
        follow_redirects=False,
        trust_env=False,
        transport=transport,
        event_hooks={
            "request": [_make_sync_request_hook(check_dns)],
            "response": [_safe_response_hook_sync],
        },
        **kwargs,
    )


def create_safe_async_client(
    base_url: str,
    *,
    timeout: float = 15.0,
    transport: httpx.AsyncBaseTransport | None = None,
    **kwargs: Any,
) -> httpx.AsyncClient:
    """Create an async httpx.AsyncClient locked to local URLs with redirects, proxies, and DNS rebinding blocked."""
    check_dns = transport is None
    safe_base = assert_safe_target_url(base_url, label="API", check_dns=check_dns)
    assert_no_external_proxy()
    return httpx.AsyncClient(
        base_url=safe_base,
        timeout=timeout,
        follow_redirects=False,
        trust_env=False,
        transport=transport,
        event_hooks={
            "request": [_make_async_request_hook(check_dns)],
            "response": [_safe_response_hook_async],
        },
        **kwargs,
    )


def validate_health_payload(data: Any) -> dict[str, Any]:
    """Validate /health JSON response proves target is healthy, non-prod, and simulated."""
    if not isinstance(data, dict):
        raise SafetyError("[BLOQUEADO POR SEGURANÇA] Resposta de /health inválida (esperado JSON objeto).")

    if data.get("status") != "ok":
        raise SafetyError(
            f"[BLOQUEADO POR SEGURANÇA] /health não está saudável (status={data.get('status')!r})."
        )
    if data.get("database") is not True:
        raise SafetyError("[BLOQUEADO POR SEGURANÇA] /health indica banco indisponível.")

    raw_env = data.get("env")
    if not isinstance(raw_env, str) or not raw_env.strip():
        raise SafetyError("[BLOQUEADO POR SEGURANÇA] /health não informou 'env'.")
    env_val = raw_env.strip().lower()
    if env_val in FORBIDDEN_ENVS or env_val not in ALLOWED_LOCAL_ENVS:
        raise SafetyError(
            f"[BLOQUEADO POR SEGURANÇA] /health retornou env={env_val!r} proibido."
        )

    raw_pay = data.get("payment_provider")
    if not isinstance(raw_pay, str) or raw_pay.strip().lower() != "simulated":
        raise SafetyError(
            f"[BLOQUEADO POR SEGURANÇA] /health retornou payment_provider={raw_pay!r}; exigido 'simulated'."
        )
    if "payments_simulated" in data and data.get("payments_simulated") is not True:
        raise SafetyError("[BLOQUEADO POR SEGURANÇA] /health retornou payments_simulated != true.")

    raw_email = data.get("email_provider")
    if not isinstance(raw_email, str) or raw_email.strip().lower() != "dev":
        raise SafetyError(
            f"[BLOQUEADO POR SEGURANÇA] /health retornou email_provider={raw_email!r}; exigido 'dev'."
        )

    if data.get("real_consoles_validated") is True:
        raise SafetyError(
            "[BLOQUEADO POR SEGURANÇA] /health indica consoles físicos reais ativos."
        )
    return data


def verify_target_health(
    base_url: str,
    *,
    timeout_s: float = 5.0,
    transport: httpx.BaseTransport | None = None,
) -> dict[str, Any]:
    """Probe GET /health on target without redirects/proxies and validate QA safety flags."""
    with create_safe_sync_client(base_url, timeout=timeout_s, transport=transport) as client:
        try:
            resp = client.get("/health")
        except SafetyError:
            raise
        except httpx.HTTPError as exc:
            raise SafetyError(
                f"[BLOQUEADO POR SEGURANÇA] Falha ao consultar /health do alvo: {type(exc).__name__}."
            ) from exc

    if resp.status_code != 200:
        raise SafetyError(
            f"[BLOQUEADO POR SEGURANÇA] /health retornou HTTP {resp.status_code}; esperado 200."
        )
    try:
        payload = resp.json()
    except ValueError as exc:
        raise SafetyError("[BLOQUEADO POR SEGURANÇA] /health não retornou JSON válido.") from exc
    return validate_health_payload(payload)


def verify_live_database_identity(conn: Any) -> dict[str, str]:
    """Confirm active PostgreSQL connection is local loopback and uses a test/perf DB."""
    row = conn.execute("SELECT current_database(), inet_server_addr()::text").fetchone()
    if isinstance(row, dict):
        dbname = str(row.get("current_database") or "").lower()
        server_addr = row.get("inet_server_addr")
    else:
        dbname = str(row[0] or "").lower()
        server_addr = row[1]

    _assert_disposable_db_name(dbname)
    if server_addr:
        raw_ip = str(server_addr).split("/")[0].strip()
        try:
            ip = ipaddress.ip_address(raw_ip)
        except ValueError as exc:
            raise SafetyError("[BLOQUEADO POR SEGURANÇA] Endereço do servidor PostgreSQL inválido.") from exc
        if not ip.is_loopback:
            raise SafetyError(
                f"[BLOQUEADO POR SEGURANÇA] Conexão PostgreSQL ativa aponta para IP remoto ({raw_ip})."
            )
    return {"database": dbname, "server_addr": str(server_addr or "local-socket")}


def _assert_positive_finite(name: str, val: float | int, *, allow_zero: bool = False) -> None:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        raise SafetyError(f"[BLOQUEADO POR SEGURANÇA] Limite {name} inválido.")
    if not math.isfinite(float(val)):
        raise SafetyError(f"[BLOQUEADO POR SEGURANÇA] Limite {name} deve ser finito.")
    if allow_zero:
        if val < 0:
            raise SafetyError(f"[BLOQUEADO POR SEGURANÇA] Limite {name} não pode ser negativo.")
    elif val <= 0:
        raise SafetyError(f"[BLOQUEADO POR SEGURANÇA] Limite {name} deve ser maior que zero.")


def assert_valid_cli_params(
    *,
    vus: int | None = None,
    duration_s: int | None = None,
    scale: float | None = None,
    think_ms: int | None = None,
    max_rps: float | None = None,
    cfg: Any = None,
) -> None:
    """Validate CLI parameters before stage generation without expanding configured ceilings."""
    if vus is not None:
        _assert_positive_finite("VUs (CLI)", vus)
        if not isinstance(vus, int):
            raise SafetyError("[BLOQUEADO POR SEGURANÇA] VUs (CLI) deve ser inteiro positivo.")
    if duration_s is not None:
        _assert_positive_finite("duração (CLI)", duration_s)
        if not isinstance(duration_s, int):
            raise SafetyError("[BLOQUEADO POR SEGURANÇA] Duração (CLI) deve ser inteiro positivo.")
        if cfg is not None and duration_s > cfg.max_duration_s_limit:
            raise SafetyError(
                f"[BLOQUEADO POR SEGURANÇA] Duração solicitada ({duration_s}s) excede o teto ({cfg.max_duration_s_limit}s)."
            )
    if scale is not None:
        _assert_positive_finite("scale (CLI)", scale)
    if think_ms is not None:
        _assert_positive_finite("think_ms (CLI)", think_ms, allow_zero=True)
    if max_rps is not None:
        _assert_positive_finite("max_rps (CLI)", max_rps)
        if cfg is not None and float(max_rps) > float(cfg.max_rps_limit):
            raise SafetyError(
                f"[BLOQUEADO POR SEGURANÇA] RPS máximo solicitado ({max_rps}) excede o teto ({cfg.max_rps_limit})."
            )


def _assert_configured_ceilings(cfg: Any) -> None:
    """Validate configured ceilings are finite, positive, and within independent absolute caps."""
    checks = (
        ("max_vus_limit", cfg.max_vus_limit, ABSOLUTE_MAX_VUS, False),
        ("max_rps_limit", cfg.max_rps_limit, ABSOLUTE_MAX_RPS, False),
        ("max_duration_s_limit", cfg.max_duration_s_limit, ABSOLUTE_MAX_DURATION_S, False),
        ("max_requests_limit", cfg.max_requests_limit, ABSOLUTE_MAX_REQUESTS, False),
        ("max_vu_seconds_limit", cfg.max_vu_seconds_limit, ABSOLUTE_MAX_VU_SECONDS, False),
        ("max_cost_brl_limit", cfg.max_cost_brl_limit, ABSOLUTE_MAX_COST_BRL, True),
    )
    for name, val, abs_cap, allow_zero in checks:
        _assert_positive_finite(name, val, allow_zero=allow_zero)
        if float(val) > float(abs_cap):
            raise SafetyError(
                f"[BLOQUEADO POR SEGURANÇA] Limite {name}={val} excede o teto absoluto ({abs_cap})."
            )


def assert_safe_load_limits(stages: list[dict[str, Any]], cfg: Any) -> dict[str, Any]:
    """Enforce VUs, RPS, duration, requests, VU-seconds, and cost ceilings before any load runs."""
    if not stages:
        raise SafetyError("[BLOQUEADO POR SEGURANÇA] Nenhum estágio de carga informado.")

    _assert_configured_ceilings(cfg)

    total_duration_s = 0
    total_vu_seconds = 0
    peak_vus = 0
    total_estimated_cost_brl = 0.0
    estimated_requests = 0.0

    for st in stages:
        name = st.get("name", "<stage>")
        vus = st.get("vus", 0)
        duration_s = st.get("duration_s", 0)
        target_rps = st.get("target_rps")
        est_cost = st.get("estimated_cost_brl", 0.0)

        if isinstance(vus, bool) or not isinstance(vus, int) or vus <= 0:
            raise SafetyError(f"[BLOQUEADO POR SEGURANÇA] VUs inválido no estágio {name!r}: {vus!r}.")
        if isinstance(duration_s, bool) or not isinstance(duration_s, (int, float)) or duration_s <= 0:
            raise SafetyError(
                f"[BLOQUEADO POR SEGURANÇA] Duração inválida no estágio {name!r}: {duration_s!r}."
            )
        if vus > cfg.max_vus_limit:
            raise SafetyError(
                f"[BLOQUEADO POR SEGURANÇA] VUs ({vus}) no estágio {name!r} excede o teto ({cfg.max_vus_limit})."
            )
        if duration_s > cfg.max_duration_s_limit:
            raise SafetyError(
                f"[BLOQUEADO POR SEGURANÇA] Duração ({duration_s}s) no estágio {name!r} "
                f"excede o teto ({cfg.max_duration_s_limit}s)."
            )
        if target_rps is not None:
            _assert_positive_finite(f"target_rps({name})", target_rps)
            if float(target_rps) > float(cfg.max_rps_limit):
                raise SafetyError(
                    f"[BLOQUEADO POR SEGURANÇA] RPS alvo ({target_rps}) no estágio {name!r} "
                    f"excede o teto ({cfg.max_rps_limit})."
                )
            estimated_requests += float(target_rps) * float(duration_s)

        _assert_positive_finite(f"estimated_cost_brl({name})", est_cost, allow_zero=True)
        if float(est_cost) > float(cfg.max_cost_brl_limit):
            raise SafetyError(
                f"[BLOQUEADO POR SEGURANÇA] Custo estimado (R${est_cost}) excede teto (R${cfg.max_cost_brl_limit})."
            )

        peak_vus = max(peak_vus, vus)
        total_duration_s += int(duration_s)
        total_vu_seconds += int(vus * duration_s)
        total_estimated_cost_brl += float(est_cost)

    if total_duration_s > cfg.max_duration_s_limit:
        raise SafetyError(
            f"[BLOQUEADO POR SEGURANÇA] Duração total ({total_duration_s}s) excede o teto ({cfg.max_duration_s_limit}s)."
        )
    if total_vu_seconds > cfg.max_vu_seconds_limit:
        raise SafetyError(
            f"[BLOQUEADO POR SEGURANÇA] Orçamento VU*s ({total_vu_seconds}) excede o teto ({cfg.max_vu_seconds_limit})."
        )
    if total_estimated_cost_brl > float(cfg.max_cost_brl_limit):
        raise SafetyError(
            f"[BLOQUEADO POR SEGURANÇA] Custo total estimado (R${total_estimated_cost_brl:.2f}) "
            f"excede o teto (R${cfg.max_cost_brl_limit:.2f})."
        )
    if estimated_requests > float(cfg.max_requests_limit):
        raise SafetyError(
            f"[BLOQUEADO POR SEGURANÇA] Volume estimado de requisições ({int(estimated_requests)}) "
            f"excede o teto ({cfg.max_requests_limit})."
        )

    return {
        "peak_vus": peak_vus,
        "total_duration_s": total_duration_s,
        "total_vu_seconds": total_vu_seconds,
        "total_estimated_cost_brl": total_estimated_cost_brl,
    }


def _enforce_low_default_ceilings(cfg: Any) -> dict[str, Any]:
    """Enforce low default ceilings when no explicit stages are passed."""
    _assert_positive_finite("max_vus_limit", cfg.max_vus_limit)
    _assert_positive_finite("max_rps_limit", cfg.max_rps_limit)
    _assert_positive_finite("max_duration_s_limit", cfg.max_duration_s_limit)
    _assert_positive_finite("max_requests_limit", cfg.max_requests_limit)
    _assert_positive_finite("max_vu_seconds_limit", cfg.max_vu_seconds_limit)
    _assert_positive_finite("max_cost_brl_limit", cfg.max_cost_brl_limit, allow_zero=True)

    checks = (
        ("max_vus_limit", cfg.max_vus_limit, DEFAULT_MAX_VUS),
        ("max_rps_limit", cfg.max_rps_limit, DEFAULT_MAX_RPS),
        ("max_duration_s_limit", cfg.max_duration_s_limit, DEFAULT_MAX_DURATION_S),
        ("max_requests_limit", cfg.max_requests_limit, DEFAULT_MAX_REQUESTS),
        ("max_vu_seconds_limit", cfg.max_vu_seconds_limit, DEFAULT_MAX_VU_SECONDS),
        ("max_cost_brl_limit", cfg.max_cost_brl_limit, DEFAULT_MAX_COST_BRL),
    )
    for name, val, default_cap in checks:
        if float(val) > float(default_cap):
            raise SafetyError(
                f"[BLOQUEADO POR SEGURANÇA] {name}={val} excede teto padrão baixo ({default_cap}) "
                "com stages=None."
            )
    vus = min(int(cfg.max_vus_limit), DEFAULT_MAX_VUS)
    rps = min(float(cfg.max_rps_limit), DEFAULT_MAX_RPS)
    dur = min(
        int(cfg.max_duration_s_limit),
        max(1, int(cfg.max_vu_seconds_limit) // max(vus, 1)),
        max(1, int(float(cfg.max_requests_limit) // max(rps, 1.0))),
        30,
    )
    default_stages = [
        {
            "name": "default_low_guard",
            "vus": vus,
            "duration_s": dur,
            "target_rps": rps,
            "estimated_cost_brl": min(float(cfg.max_cost_brl_limit), DEFAULT_MAX_COST_BRL),
        }
    ]
    return assert_safe_load_limits(default_stages, cfg)


def assert_full_qa_safety(
    cfg: Any,
    stages: list[dict[str, Any]] | None = None,
    *,
    target_pid: int | None = None,
    health_transport: httpx.BaseTransport | None = None,
) -> dict[str, Any]:
    """Run the complete fail-closed QA isolation gate before generating any load."""
    assert_perf_opt_in()
    assert_no_external_proxy()
    assert_no_real_credentials()
    assert_safe_env_flags()

    safe_api = assert_safe_target_url(cfg.base_url, label="API", check_dns=health_transport is None)
    safe_frontend = assert_safe_target_url(
        cfg.frontend_url, label="frontend", check_dns=health_transport is None
    )
    safe_db = assert_safe_database_url(cfg.database_url, check_dns=health_transport is None)

    limits_summary = (
        assert_safe_load_limits(stages, cfg)
        if stages is not None
        else _enforce_low_default_ceilings(cfg)
    )
    qa_identity = verify_qa_process_identity(
        safe_api,
        target_pid=target_pid,
        require_listener=(health_transport is None),
    )
    health_data = verify_target_health(safe_api, transport=health_transport)

    return {
        "base_url": redact_url_secrets(safe_api),
        "frontend_url": redact_url_secrets(safe_frontend),
        "database_safe": bool(safe_db),
        "limits": limits_summary,
        "qa_identity": qa_identity,
        "health": health_data,
    }
