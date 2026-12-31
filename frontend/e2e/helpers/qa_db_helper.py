"""Isolated QA database helper for Playwright E2E integration tests.

Fail-closed: only connects to local loopback disposable databases matching test/perf/e2e naming.
"""
from __future__ import annotations

import ipaddress
import json
import os
import re
import shlex
import sys
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

REPO_ROOT = Path(__file__).resolve().parents[3]
BACKEND_DIR = REPO_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

ALLOWED_HOSTS = {"127.0.0.1", "localhost", "::1"}
RESERVED_FORBIDDEN_DB_NAMES = {"postgres", "template0", "template1", "production", "prod", "main", "locaplay"}
FORBIDDEN_DB_SUBSTRINGS = ("prod", "production", "staging", "stage", "stg", "live", "release")
DISPOSABLE_DB_NAME_RE = re.compile(
    r"^(?:(?:perf|test|e2e)(?:_[a-z0-9]+)*|[a-z0-9]+(?:_[a-z0-9]+)*_(?:perf|test|e2e))$"
)
FORBIDDEN_DOMAINS = ("timedefora.com.br", "supabase.co", "supabase.com", "pooler.supabase.com")


def _normalize_host(value: str) -> str:
    h = (value or "").strip().lower()
    if h.startswith("[") and h.endswith("]"):
        h = h[1:-1]
    return h


def assert_disposable_db(db_url: str) -> str:
    if not db_url or not db_url.strip():
        raise RuntimeError("[BLOQUEADO] E2E_DATABASE_URL ausente.")
    for env_key in ("PGSERVICE", "PGSERVICEFILE"):
        if (os.getenv(env_key) or "").strip():
            raise RuntimeError(f"[BLOQUEADO] Variável {env_key} proibida no banco de QA.")
    for env_key in ("PGHOST", "PGHOSTADDR"):
        val = (os.getenv(env_key) or "").strip()
        if val:
            for part in val.split(","):
                if _normalize_host(part) not in ALLOWED_HOSTS:
                    raise RuntimeError(f"[BLOQUEADO] {env_key} não local: {part!r}")

    candidate = db_url.strip()
    lower = candidate.lower()
    if any(dom in lower for dom in FORBIDDEN_DOMAINS):
        raise RuntimeError("[BLOQUEADO] Domínio proibido no banco de QA.")

    hosts: list[str] = []
    services: list[str] = []
    dbname = ""

    if "://" in candidate:
        parsed = urlparse(candidate)
        if parsed.scheme.lower() not in ("postgresql", "postgres", "postgresql+psycopg"):
            raise RuntimeError(f"[BLOQUEADO] Esquema inválido de banco: {parsed.scheme!r}")
        if parsed.hostname:
            hosts.append(_normalize_host(parsed.hostname))
        dbname = (parsed.path or "").lstrip("/").strip().lower()
        qs = parse_qs(parsed.query, keep_blank_values=True)
        for key in ("host", "hostaddr"):
            for raw_val in qs.get(key, []):
                for part in raw_val.split(","):
                    if part.strip():
                        hosts.append(_normalize_host(part))
        for raw_svc in qs.get("service", []):
            if raw_svc.strip():
                services.append(raw_svc.strip())
    else:
        for tok in shlex.split(candidate):
            if "=" not in tok:
                continue
            k, v = tok.split("=", 1)
            k = k.strip().lower()
            v = v.strip()
            if k in ("host", "hostaddr"):
                for part in v.split(","):
                    if part.strip():
                        hosts.append(_normalize_host(part))
            elif k == "dbname":
                dbname = v.lower()
            elif k == "service" and v:
                services.append(v)

    if services:
        raise RuntimeError("[BLOQUEADO] Parâmetro service/PGSERVICE é proibido no banco de QA.")
    if not hosts:
        raise RuntimeError("[BLOQUEADO] Host de banco ausente; exija 127.0.0.1, localhost ou ::1.")
    for h in hosts:
        if any(dom in h for dom in FORBIDDEN_DOMAINS) or h not in ALLOWED_HOSTS:
            raise RuntimeError(f"[BLOQUEADO] Host de banco não local: {h!r}")
    if not dbname or dbname in RESERVED_FORBIDDEN_DB_NAMES:
        raise RuntimeError(f"[BLOQUEADO] Nome de banco reservado/ausente: {dbname!r}")
    if any(sub in dbname for sub in FORBIDDEN_DB_SUBSTRINGS):
        raise RuntimeError(f"[BLOQUEADO] Nome de banco com substring proibida: {dbname!r}")
    if not DISPOSABLE_DB_NAME_RE.fullmatch(dbname):
        raise RuntimeError(f"[BLOQUEADO] Nome de banco não descartável: {dbname!r}")
    return candidate


def verify_live_db(conn: Any) -> dict[str, str]:
    row = conn.execute("SELECT current_database() AS db, inet_server_addr()::text AS addr").fetchone()
    dbname = str(row["db"] if isinstance(row, dict) else row[0]).lower()
    addr = row["addr"] if isinstance(row, dict) else row[1]
    if dbname in RESERVED_FORBIDDEN_DB_NAMES or not DISPOSABLE_DB_NAME_RE.fullmatch(dbname):
        raise RuntimeError(f"[BLOQUEADO] Banco ativo não é descartável: {dbname!r}")
    if addr:
        ip = ipaddress.ip_address(str(addr).split("/")[0].strip())
        if not ip.is_loopback:
            raise RuntimeError(f"[BLOQUEADO] Servidor PostgreSQL não é loopback: {addr!r}")
    return {"database": dbname, "server_addr": str(addr or "local-socket")}


def _bootstrap_env(db_url: str) -> str:
    safe_db = assert_disposable_db(db_url)
    os.environ["DATABASE_URL"] = safe_db
    os.environ["APP_ENV"] = "test"
    os.environ["PAYMENT_PROVIDER"] = "simulated"
    os.environ["EMAIL_PROVIDER"] = "dev"
    os.environ["RUN_WORKER"] = "false"
    os.environ.setdefault("APP_SECRET_KEY", "e2e-qa-secret-key-isolated-local-000000")
    os.environ.setdefault("DELETION_EMAIL_HMAC_KEYS", '{"v1":"e2e-qa-deletion-key-isolated-000001"}')
    return safe_db


def cmd_verify(db_url: str) -> dict[str, Any]:
    safe_db = _bootstrap_env(db_url)
    import psycopg
    from psycopg.rows import dict_row

    with psycopg.connect(safe_db, row_factory=dict_row) as conn:
        return verify_live_db(conn)


def cmd_probe_binding(db_url: str, action: str, slug: str = "") -> dict[str, Any]:
    safe_db = _bootstrap_env(db_url)
    _ensure_migrated_and_base_seed(safe_db)
    from app.core.db import close_pool, insert, tx

    if action == "create":
        nonce = uuid.uuid4().hex[:12]
        probe_slug = f"qa-probe-{nonce}"
        with tx() as conn:
            live = verify_live_db(conn)
            insert(
                conn,
                "games",
                {
                    "slug": probe_slug,
                    "title": f"QA Probe {nonce}",
                    "status": "published",
                    "is_demo": True,
                    "min_minutes": 10,
                    "max_minutes": 60,
                },
            )
        close_pool()
        return {"slug": probe_slug, "nonce": nonce, **live}

    if action == "delete":
        if not slug.startswith("qa-probe-"):
            raise RuntimeError("[BLOQUEADO] Slug de sonda inválido.")
        with tx() as conn:
            verify_live_db(conn)
            conn.execute("DELETE FROM games WHERE slug=%s", (slug,))
        close_pool()
        return {"deleted": slug}

    raise SystemExit(f"Unknown probe-binding action: {action}")


def _ensure_migrated_and_base_seed(safe_db: str) -> None:
    import psycopg
    from psycopg.rows import dict_row
    from app import migrate, seed
    from app.core.db import tx

    with psycopg.connect(safe_db, autocommit=True, row_factory=dict_row) as conn:
        verify_live_db(conn)
        has_users = conn.execute("SELECT to_regclass('public.users') AS tbl").fetchone()["tbl"] is not None
    if not has_users:
        migrate.migrate(safe_db, verbose=False)
        with tx() as conn:
            seed.base(conn)


def _ensure_user(
    conn: Any,
    *,
    email: str,
    username: str,
    password: str,
    roles: tuple[str, ...],
) -> dict[str, Any]:
    from app.core import security, timeutil
    from app.core.db import insert, one

    existing = one(conn, "SELECT * FROM users WHERE email=%s", (email,))
    pw_hash = security.hash_password(password)
    if existing:
        conn.execute(
            "UPDATE users SET password_hash=%s, status='active', email_verified_at=COALESCE(email_verified_at, %s), deleted_at=NULL WHERE id=%s",
            (pw_hash, timeutil.now(), existing["id"]),
        )
        u = one(conn, "SELECT * FROM users WHERE id=%s", (existing["id"],))
    else:
        u = insert(
            conn,
            "users",
            {
                "full_name": f"QA {username}",
                "username": username,
                "email": email,
                "password_hash": pw_hash,
                "status": "active",
                "email_verified_at": timeutil.now(),
            },
        )
        insert(conn, "notification_preferences", {"user_id": u["id"]})

    for role in roles:
        role_row = one(conn, "SELECT id FROM roles WHERE code=%s", (role,))
        if role_row:
            conn.execute(
                "INSERT INTO role_assignments(user_id, role_id) VALUES (%s, %s) ON CONFLICT DO NOTHING",
                (u["id"], role_row["id"]),
            )
    # Card 655: conta de QA já aceitou os termos vigentes; sem isso o site redireciona para o aceite.
    conn.execute("UPDATE users SET adult_confirmed_at=COALESCE(adult_confirmed_at, %s) WHERE id=%s", (timeutil.now(), u["id"]))
    conn.execute(
        "INSERT INTO policy_acceptances(user_id, policy_id, context, ip) "
        "SELECT %s, d.id, 'signup', '127.0.0.1' FROM policy_documents d WHERE d.kind IN ('terms','privacy') AND d.is_current "
        "AND NOT EXISTS (SELECT 1 FROM policy_acceptances a WHERE a.user_id=%s AND a.policy_id=d.id)",
        (u["id"], u["id"]),
    )
    return u


def _enroll_owner(conn: Any, user_id: Any) -> None:
    from app.core.db import one

    row = one(conn, "SELECT id FROM policy_documents WHERE kind='owner_terms' AND is_current")
    if row:
        exists = one(
            conn,
            "SELECT id FROM policy_acceptances WHERE user_id=%s AND policy_id=%s AND context='owner_enrollment'",
            (user_id, row["id"]),
        )
        if not exists:
            conn.execute(
                "INSERT INTO policy_acceptances(user_id, policy_id, context, ip) VALUES (%s, %s, 'owner_enrollment', '127.0.0.1')",
                (user_id, row["id"]),
            )


def cmd_reset(db_url: str) -> dict[str, Any]:
    safe_db = _bootstrap_env(db_url)
    import psycopg
    from psycopg.rows import dict_row
    from app import migrate, seed
    from app.core.db import close_pool, tx

    with psycopg.connect(safe_db, autocommit=True, row_factory=dict_row) as conn:
        verify_live_db(conn)
        conn.execute("DROP SCHEMA IF EXISTS public CASCADE")
        conn.execute("DROP SCHEMA IF EXISTS extensions CASCADE")
        conn.execute("CREATE SCHEMA public")
    migrate.migrate(safe_db, verbose=False)
    with tx() as conn:
        seed.base(conn)
    close_pool()
    return {"reset": True}


def cmd_seed_aud0017(db_url: str) -> dict[str, Any]:
    safe_db = _bootstrap_env(db_url)
    _ensure_migrated_and_base_seed(safe_db)
    from app.core import timeutil
    from app.core.db import close_pool, insert, one, tx

    email = "aud0017_owner@qa.local"
    password = "QaOwner!2026"
    code = "QA-AUD0017"

    with tx() as conn:
        owner = _ensure_user(conn, email=email, username="aud0017_owner", password=password, roles=("client", "owner"))
        _enroll_owner(conn, owner["id"])
        plat = one(conn, "SELECT id FROM platforms WHERE code='PS5'")
        agent = one(conn, "SELECT id FROM console_agents WHERE name='qa-sim-agent'")
        if not agent:
            agent = insert(
                conn,
                "console_agents",
                {"name": "qa-sim-agent", "host_name": "qa-local", "is_simulated": True, "status": "online", "last_heartbeat_at": timeutil.now()},
            )
        console = one(conn, "SELECT * FROM consoles WHERE code=%s", (code,))
        if not console:
            console = insert(
                conn,
                "consoles",
                {
                    "code": code,
                    "name": "PS5 QA AUD0017",
                    "platform_id": plat["id"],
                    "status": "online",
                    "agent_id": agent["id"],
                    "owner_user_id": owner["id"],
                    "owner_review_status": "draft",
                    "owner_approved_at": None,
                },
            )
            insert(
                conn,
                "console_connection_configs",
                {"console_id": console["id"], "method": "simulated", "agent_id": agent["id"], "connection_status": "online"},
            )
        else:
            conn.execute(
                "UPDATE consoles SET owner_user_id=%s, owner_review_status='draft', owner_approved_at=NULL, owner_pending='{}'::jsonb, deleted_at=NULL WHERE id=%s",
                (owner["id"], console["id"]),
            )
        conn.execute("DELETE FROM console_operating_hours WHERE console_id=%s", (console["id"],))
        cid = str(console["id"])

    close_pool()
    return {"email": email, "password": password, "console_id": cid}


def cmd_get_aud0017_hours(db_url: str, console_id: str) -> dict[str, Any]:
    safe_db = _bootstrap_env(db_url)
    from app.core.db import all_, close_pool, one, tx

    with tx() as conn:
        rows = all_(
            conn,
            "SELECT weekday, to_char(opens_at, 'HH24:MI') AS opens_at, to_char(closes_at, 'HH24:MI') AS closes_at "
            "FROM console_operating_hours WHERE console_id=%s ORDER BY weekday, opens_at",
            (console_id,),
        )
        c = one(conn, "SELECT owner_pending, owner_review_status FROM consoles WHERE id=%s", (console_id,))
    close_pool()
    return {
        "hours": rows,
        "owner_pending": c["owner_pending"] if c else None,
        "owner_review_status": c["owner_review_status"] if c else None,
    }


CLEAN_BUSINESS_TABLES = [
    "owner_payouts",
    "owner_settlements",
    "owner_console_rates",
    "owner_payout_destinations",
    "service_incidents",
    "refunds",
    "payment_events",
    "payments",
    "webhook_events",
    "queue_entries",
    "reservation_holds",
    "session_console_outages",
    "session_events",
    "session_input_tokens",
    "session_connections",
    "game_sessions",
    "console_preparations",
    "reservations",
    "console_game_assignments",
    "price_packages",
    "game_platforms",
    "games",
    "console_operating_hours",
    "console_connection_configs",
    "console_profiles",
    "consoles",
    "psn_accounts",
    "console_agents",
    "mfa_factors",
    "auth_sessions",
    "role_assignments",
    "notification_deliveries",
    "notifications",
    "notification_preferences",
    "dev_mailbox",
    "policy_acceptances",
    "rate_limit_buckets",
    "global_settings",
    "users",
    "audit_logs",
]


def _truncate_business_tables(safe_db: str) -> None:
    import psycopg
    from psycopg.rows import dict_row

    with psycopg.connect(safe_db, autocommit=True, row_factory=dict_row) as conn:
        verify_live_db(conn)
        conn.execute("ALTER TABLE audit_logs DISABLE TRIGGER audit_logs_no_update")
        conn.execute("TRUNCATE " + ", ".join(CLEAN_BUSINESS_TABLES) + " RESTART IDENTITY CASCADE")
        conn.execute("ALTER TABLE audit_logs ENABLE TRIGGER audit_logs_no_update")


def cmd_seed_aud0003(db_url: str) -> dict[str, Any]:
    safe_db = _bootstrap_env(db_url)
    _ensure_migrated_and_base_seed(safe_db)
    from app import seed
    from app.core import timeutil
    from app.core.db import close_pool, insert, one, tx

    _truncate_business_tables(safe_db)

    owner_pw = "QaOwner!2026"
    player_pw = "QaPlayer!2026"
    admin_pw = "QaAdmin!2026"

    with tx() as conn:
        seed.base(conn)
        conn.execute("INSERT INTO global_settings(key, value) VALUES ('setup_minutes', '0') ON CONFLICT (key) DO UPDATE SET value='0'")
        conn.execute("INSERT INTO global_settings(key, value) VALUES ('join_bonus_seconds', '0') ON CONFLICT (key) DO UPDATE SET value='0'")
        conn.execute("INSERT INTO global_settings(key, value) VALUES ('ps5_psn_enabled', 'true') ON CONFLICT (key) DO UPDATE SET value='true'")
        conn.execute("INSERT INTO global_settings(key, value) VALUES ('owner_share_bps', '10000') ON CONFLICT (key) DO UPDATE SET value='10000'")
        conn.execute("INSERT INTO global_settings(key, value) VALUES ('payout_delay_minutes', '10') ON CONFLICT (key) DO UPDATE SET value='10'")

        owner = _ensure_user(conn, email="aud0003_owner@qa.local", username="aud0003_owner", password=owner_pw, roles=("client", "owner"))
        _enroll_owner(conn, owner["id"])

        player = _ensure_user(conn, email="aud0003_player@qa.local", username="aud0003_player", password=player_pw, roles=("client",))
        admin = _ensure_user(conn, email="aud0003_admin@qa.local", username="aud0003_admin", password=admin_pw, roles=("client", "superadmin"))

        plat = one(conn, "SELECT id FROM platforms WHERE code='PS5'")
        agent = insert(
            conn,
            "console_agents",
            {"name": "qa-payout-agent", "host_name": "qa-local", "is_simulated": True, "status": "online", "last_heartbeat_at": timeutil.now()},
        )
        console = insert(
            conn,
            "consoles",
            {
                "code": "QA-PAYOUT-01",
                "name": "PS5 Payout QA",
                "platform_id": plat["id"],
                "status": "online",
                "agent_id": agent["id"],
                "owner_user_id": owner["id"],
                "owner_review_status": "approved",
                "owner_approved_at": timeutil.now(),
            },
        )
        n = timeutil.now()
        insert(
            conn,
            "console_connection_configs",
            {
                "console_id": console["id"],
                "method": "simulated",
                "agent_id": agent["id"],
                "connection_status": "online",
                "video_validated_at": n,
                "audio_validated_at": n,
                "control_validated_at": n,
                "heartbeat_validated_at": n,
                "validated_at": n,
            },
        )
        conn.execute("UPDATE consoles SET is_published=true WHERE id=%s", (console["id"],))
        insert(
            conn,
            "owner_console_rates",
            {"console_id": console["id"], "min_minutes": 10, "max_minutes": 60, "rate_unit": "minute", "rate_cents": 100},
        )

        game = insert(
            conn,
            "games",
            {"slug": "qa-payout-game", "title": "QA Payout Game", "status": "published", "is_demo": True, "min_minutes": 10, "max_minutes": 60},
        )
        insert(conn, "game_platforms", {"game_id": game["id"], "platform_id": plat["id"]})
        insert(conn, "price_packages", {"name": "20 min", "minutes": 20, "price_cents": 2000})

        start = (n - timedelta(minutes=10)).replace(second=0, microsecond=0)
        end = start + timedelta(hours=6)
        insert(
            conn,
            "console_game_assignments",
            {"console_id": console["id"], "game_id": game["id"], "starts_at": start, "ends_at": end},
        )

        # Accept policies for player
        for kind, ctx in (("terms", "signup"), ("privacy", "signup"), ("cancellation", "checkout"), ("connection", "checkout")):
            pv = one(conn, "SELECT id FROM policy_documents WHERE kind=%s AND is_current", (kind,))
            if pv:
                conn.execute(
                    "INSERT INTO policy_acceptances(user_id, policy_id, context, ip) VALUES (%s, %s, %s, '127.0.0.1') ON CONFLICT DO NOTHING",
                    (player["id"], pv["id"], ctx),
                )

        out = {
            "owner": {"id": str(owner["id"]), "email": owner["email"], "password": owner_pw},
            "player": {"id": str(player["id"]), "email": player["email"], "password": player_pw},
            "admin": {"id": str(admin["id"]), "email": admin["email"], "password": admin_pw},
            "console_id": str(console["id"]),
            "game_id": str(game["id"]),
            "slot_start_iso": (start + timedelta(minutes=5)).isoformat(),
        }
    close_pool()
    return out


def cmd_worker_tick(db_url: str, *, advance_minutes: int = 0) -> dict[str, Any]:
    safe_db = _bootstrap_env(db_url)
    from app import worker
    from app.core import timeutil
    from app.core.db import close_pool, tx

    if advance_minutes > 0:
        # Backdate game_sessions.ended_at safely in disposable DB to trigger 10-min payout scheduling without waiting 11 real minutes
        with tx() as conn:
            conn.execute(
                "UPDATE game_sessions SET ended_at = ended_at - (%s || ' minutes')::interval WHERE ended_at IS NOT NULL",
                (advance_minutes,),
            )
    worker.tick()
    close_pool()
    return {"tick": True, "now": timeutil.now().isoformat()}


def cmd_seed_mel0012(db_url: str) -> dict[str, Any]:
    safe_db = _bootstrap_env(db_url)
    _ensure_migrated_and_base_seed(safe_db)
    from app import seed
    from app.core import security, timeutil
    from app.core.db import close_pool, insert, one, tx
    from app.services import console_profiles as profiles, preparation, sessions

    _truncate_business_tables(safe_db)
    owner_pw = "QaOwner!2026"
    player_pw = "QaPlayer!2026"
    agent_token = "qa-agent-token-mel0012"
    input_token = "qa-input-token-mel0012"

    with tx() as conn:
        seed.base(conn)
        conn.execute("INSERT INTO global_settings(key, value) VALUES ('setup_minutes', '0') ON CONFLICT (key) DO UPDATE SET value='0'")
        conn.execute("INSERT INTO global_settings(key, value) VALUES ('join_bonus_seconds', '0') ON CONFLICT (key) DO UPDATE SET value='0'")
        conn.execute("INSERT INTO global_settings(key, value) VALUES ('ps5_psn_enabled', 'true') ON CONFLICT (key) DO UPDATE SET value='true'")
        conn.execute("INSERT INTO global_settings(key, value) VALUES ('screen_guard_enabled', 'true') ON CONFLICT (key) DO UPDATE SET value='true'")

        owner = _ensure_user(conn, email="mel0012_owner@qa.local", username="mel0012_owner", password=owner_pw, roles=("client", "owner"))
        _enroll_owner(conn, owner["id"])
        player = _ensure_user(conn, email="mel0012_player@qa.local", username="mel0012_player", password=player_pw, roles=("client",))
        admin = _ensure_user(conn, email="mel0012_admin@qa.local", username="mel0012_admin", password=owner_pw, roles=("client", "superadmin"))

        plat = one(conn, "SELECT id FROM platforms WHERE code='PS5'")
        n = timeutil.now()
        agent = insert(
            conn,
            "console_agents",
            {
                "name": "qa-mel0012-agent",
                "host_name": "qa-local",
                "is_simulated": True,
                "credential_hash": security.sha256(agent_token),
                "status": "online",
                "last_heartbeat_at": n,
            },
        )
        console = insert(
            conn,
            "consoles",
            {
                "code": "QA-MEL0012",
                "name": "PS5 Guard QA",
                "platform_id": plat["id"],
                "status": "online",
                "agent_id": agent["id"],
                "owner_user_id": owner["id"],
                "owner_review_status": "approved",
                "owner_approved_at": n,
                "network_tested_at": n,
                "network_download_mbps": 50,
                "network_upload_mbps": 15,
            },
        )
        insert(
            conn,
            "console_connection_configs",
            {
                "console_id": console["id"],
                "method": "simulated",
                "agent_id": agent["id"],
                "connection_status": "online",
                "video_validated_at": n,
                "audio_validated_at": n,
                "control_validated_at": n,
                "heartbeat_validated_at": n,
                "validated_at": n,
            },
        )
        conn.execute("UPDATE consoles SET is_published=true WHERE id=%s", (console["id"],))
        psn_acc = insert(
            conn,
            "psn_accounts",
            {
                "agent_id": agent["id"],
                "owner_user_id": owner["id"],
                "label": "QA PSN",
                "account_id": "KgAAAAAAAAA=",
                "status": "linked",
            },
        )
        game = insert(
            conn,
            "games",
            {"slug": "qa-guard-game", "title": "QA Guard Game", "status": "published", "is_demo": True, "min_minutes": 10, "max_minutes": 60},
        )
        insert(conn, "game_platforms", {"game_id": game["id"], "platform_id": plat["id"]})
        insert(conn, "price_packages", {"name": "20 min", "minutes": 20, "price_cents": 2000})

        start = (n - timedelta(minutes=1)).replace(second=0, microsecond=0)
        end = start + timedelta(hours=6)
        assign = insert(
            conn,
            "console_game_assignments",
            {"console_id": console["id"], "game_id": game["id"], "starts_at": start, "ends_at": end},
        )

    with tx(owner["id"]) as conn:
        prof = profiles.propose(conn, console["id"], str(owner["id"]), "Perfil QA Unico", psn_acc["id"], 0, "QA_PSN_UNICO")
        prof = profiles.review(conn, console["id"], prof["id"], prof["version"], str(admin["id"]), "aprovar", name_unique_attested=True)

    with tx() as conn:
        res = insert(
            conn,
            "reservations",
            {
                "code": "RES-MEL12",
                "user_id": player["id"],
                "game_id": game["id"],
                "console_id": console["id"],
                "assignment_id": assign["id"],
                "mode": "scheduled",
                "minutes": 20,
                "starts_at": n - timedelta(minutes=1),
                "ends_at": n + timedelta(minutes=19),
                "blocked_until": n + timedelta(minutes=19),
                "price_cents": 2000,
                "total_cents": 2000,
                "status": "confirmed",
            },
        )
        proof = {"status": "confirmado", "generation": 7, "profile_version": prof["version"], "at": n.isoformat()}
        insert(
            conn,
            "console_preparations",
            {
                "reservation_id": res["id"],
                "console_id": console["id"],
                "status": "ready",
                "ready_at": n,
                "profile_check": json.dumps(proof),
            },
        )
        sess = sessions.prepare_session(conn, res)
        conn.execute(
            "UPDATE game_sessions SET status='active', first_connected_at=%s WHERE id=%s",
            (n, sess["id"]),
        )
        insert(
            conn,
            "session_input_tokens",
            {
                "session_id": sess["id"],
                "user_id": player["id"],
                "reservation_id": res["id"],
                "console_id": console["id"],
                "token_hash": security.sha256(input_token),
                "expires_at": sess["contract_ends_at"],
            },
        )

    close_pool()
    return {
        "player": {"email": player["email"], "password": player_pw},
        "owner": {"email": owner["email"], "password": owner_pw},
        "console_id": str(console["id"]),
        "profile_id": str(prof["id"]),
        "profile_version": prof["version"],
        "reservation_id": str(res["id"]),
        "session_id": str(sess["id"]),
        "agent_token": agent_token,
        "input_token": input_token,
    }


def cmd_mel0012_action(db_url: str, action: str, session_id: str, extra: str = "") -> dict[str, Any]:
    safe_db = _bootstrap_env(db_url)
    from app.core import security, timeutil
    from app.core.db import all_, close_pool, one, tx
    from app.services import console_profiles as profiles, profile_guard

    if action == "inspect":
        with tx() as conn:
            s = one(conn, "SELECT * FROM game_sessions WHERE id=%s", (session_id,))
            tokens = all_(conn, "SELECT revoked_at, revoke_reason FROM session_input_tokens WHERE session_id=%s ORDER BY created_at ASC", (session_id,))
            audits = all_(conn, "SELECT action, record_id FROM audit_logs WHERE record_id=%s ORDER BY id ASC", (session_id,))
            prof = one(
                conn,
                "SELECT *, version AS profile_version FROM console_profiles "
                "WHERE physical_device_id=(SELECT physical_device_id FROM consoles WHERE id=%s) AND is_current",
                (s["console_id"],),
            ) if s else None
        close_pool()
        return {
            "session": {
                "status": s["status"],
                "profile_guard_enabled": s["profile_guard_enabled"],
                "profile_generation": s["profile_generation"],
                "profile_interrupted_at": str(s["profile_interrupted_at"]) if s["profile_interrupted_at"] else None,
                "uncredited_seconds": s["uncredited_seconds"],
            }
            if s
            else None,
            "tokens": [{"revoked": t["revoked_at"] is not None, "reason": t["revoke_reason"]} for t in tokens],
            "audits": [dict(a) for a in audits],
            "profile_target": profile_guard.profile_target(prof) if prof else None,
        }

    if action == "reconfirm":
        with tx() as conn:
            s = one(conn, "SELECT * FROM game_sessions WHERE id=%s", (session_id,))
            prof = one(
                conn,
                "SELECT * FROM console_profiles WHERE physical_device_id=(SELECT physical_device_id FROM consoles WHERE id=%s) AND is_current",
                (s["console_id"],),
            )
            n = timeutil.now()
            new_gen = int(extra or (int(s["profile_generation"] or 7) + 1))
            proof = {"status": "confirmado", "generation": new_gen, "profile_version": prof["version"], "at": n.isoformat()}
            conn.execute(
                "UPDATE console_preparations SET profile_check=%s::jsonb, ready_at=%s WHERE reservation_id=%s",
                (json.dumps(proof), n, s["reservation_id"]),
            )
            conn.execute(
                "UPDATE game_sessions SET profile_interrupted_at=NULL, profile_unavailable_since=NULL, "
                "profile_generation=%s, profile_proof_at=%s WHERE id=%s",
                (new_gen, n, session_id),
            )
            new_tok = f"qa-input-token-recovered-{new_gen}"
            conn.execute(
                "INSERT INTO session_input_tokens(session_id, user_id, reservation_id, console_id, token_hash, expires_at) "
                "VALUES (%s, %s, %s, %s, %s, %s)",
                (s["id"], s["user_id"], s["reservation_id"], s["console_id"], security.sha256(new_tok), s["contract_ends_at"]),
            )
        close_pool()
        return {"new_generation": new_gen, "new_input_token": new_tok}

    if action == "propose_duplicate_name":
        with tx() as conn:
            s = one(conn, "SELECT * FROM game_sessions WHERE id=%s", (session_id,))
            c = one(conn, "SELECT * FROM consoles WHERE id=%s", (s["console_id"],))
            prof = one(
                conn,
                "SELECT * FROM console_profiles WHERE physical_device_id=(SELECT physical_device_id FROM consoles WHERE id=%s) AND is_current",
                (s["console_id"],),
            )
            acc = one(conn, "SELECT * FROM psn_accounts WHERE owner_user_id=%s LIMIT 1", (c["owner_user_id"],))
            new_prof = profiles.propose(conn, c["id"], str(c["owner_user_id"]), "Nome Duplicado", acc["id"], prof["version"], "QA_PSN_DUP")
            target = profile_guard.profile_target({**new_prof, "profile_version": new_prof["version"]})
        close_pool()
        return {"new_version": new_prof["version"], "profile_target": target}

    raise SystemExit(f"Unknown mel0012 action: {action}")


def cmd_seed_bug0056(db_url: str, mode: str = "connecting") -> dict[str, Any]:
    safe_db = _bootstrap_env(db_url)
    _ensure_migrated_and_base_seed(safe_db)
    from app import seed
    from app.core import security, timeutil
    from app.core.db import close_pool, insert, one, tx

    _truncate_business_tables(safe_db)
    owner_pw = "QaOwner!2026"
    player_pw = "QaPlayer!2026"
    input_token = "qa-input-token-bug0056"

    with tx() as conn:
        seed.base(conn)
        conn.execute("INSERT INTO global_settings(key, value) VALUES ('setup_minutes', '0') ON CONFLICT (key) DO UPDATE SET value='0'")
        conn.execute("INSERT INTO global_settings(key, value) VALUES ('join_bonus_seconds', '0') ON CONFLICT (key) DO UPDATE SET value='0'")
        conn.execute("INSERT INTO global_settings(key, value) VALUES ('ps5_psn_enabled', 'true') ON CONFLICT (key) DO UPDATE SET value='true'")

        owner = _ensure_user(conn, email="bug0056_owner@qa.local", username="bug0056_owner", password=owner_pw, roles=("client", "owner"))
        _enroll_owner(conn, owner["id"])
        player = _ensure_user(conn, email="bug0056_player@qa.local", username="bug0056_player", password=player_pw, roles=("client",))

        plat = one(conn, "SELECT id FROM platforms WHERE code='PS5'")
        n = timeutil.now()
        agent = insert(
            conn,
            "console_agents",
            {"name": "qa-bug0056-agent", "host_name": "qa-local", "is_simulated": True, "status": "online", "last_heartbeat_at": n},
        )
        console = insert(
            conn,
            "consoles",
            {
                "code": "QA-BUG0056",
                "name": "PS5 Video QA",
                "platform_id": plat["id"],
                "status": "online",
                "agent_id": agent["id"],
                "owner_user_id": owner["id"],
                "owner_review_status": "draft",
                "owner_approved_at": None,
            },
        )
        insert(
            conn,
            "console_connection_configs",
            {
                "console_id": console["id"],
                "method": "simulated",
                "agent_id": agent["id"],
                "connection_status": "online",
                "video_validated_at": n,
                "audio_validated_at": n,
                "control_validated_at": n,
                "heartbeat_validated_at": n,
                "validated_at": n,
            },
        )
        game = insert(
            conn,
            "games",
            {"slug": "qa-video-game", "title": "QA Video Game", "status": "published", "is_demo": True, "min_minutes": 10, "max_minutes": 60},
        )
        insert(conn, "game_platforms", {"game_id": game["id"], "platform_id": plat["id"]})
        insert(conn, "price_packages", {"name": "30 min", "minutes": 30, "price_cents": 3000})

        assign = insert(
            conn,
            "console_game_assignments",
            {"console_id": console["id"], "game_id": game["id"], "starts_at": n - timedelta(minutes=10), "ends_at": n + timedelta(hours=6)},
        )
        res = insert(
            conn,
            "reservations",
            {
                "code": "RES-BUG56",
                "user_id": player["id"],
                "game_id": game["id"],
                "console_id": console["id"],
                "assignment_id": assign["id"],
                "mode": "scheduled",
                "minutes": 30,
                "starts_at": n,
                "ends_at": n + timedelta(minutes=30),
                "blocked_until": n + timedelta(minutes=30),
                "price_cents": 3000,
                "total_cents": 3000,
                "status": "confirmed",
            },
        )
        insert(
            conn,
            "payments",
            {
                "reservation_id": res["id"],
                "user_id": player["id"],
                "provider": "simulated",
                "method": "pix",
                "amount_cents": 3000,
                "status": "approved",
                "approved_at": n,
                "idempotency_key": f"qa-bug0056-{uuid.uuid4()}",
            },
        )
        down_since = n - timedelta(seconds=10) if mode == "connecting" else None
        agent_video_at = down_since if mode == "connecting" else None
        first_conn = None if mode == "connecting" else n - timedelta(minutes=5)
        sess = insert(
            conn,
            "game_sessions",
            {
                "reservation_id": res["id"],
                "user_id": player["id"],
                "console_id": console["id"],
                "adapter_method": "simulated",
                "status": "active",
                "input_device": "gamepad",
                "contract_starts_at": n,
                "contract_ends_at": n + timedelta(minutes=30),
                "first_connected_at": first_conn,
                "console_down_since": down_since,
                "console_agent_video_at": agent_video_at,
                "console_reconnect_deadline": (down_since + timedelta(seconds=120)) if down_since else None,
                "console_video_generation": 1,
            },
        )
        if down_since:
            insert(
                conn,
                "session_console_outages",
                {"session_id": sess["id"], "started_at": down_since},
            )
        insert(
            conn,
            "session_input_tokens",
            {
                "session_id": sess["id"],
                "user_id": player["id"],
                "reservation_id": res["id"],
                "console_id": console["id"],
                "token_hash": security.sha256(input_token),
                "expires_at": n + timedelta(minutes=30),
            },
        )

    close_pool()
    return {
        "owner": {"email": owner["email"], "password": owner_pw},
        "player": {"email": player["email"], "password": player_pw},
        "console_id": str(console["id"]),
        "agent_id": str(agent["id"]),
        "reservation_id": str(res["id"]),
        "session_id": str(sess["id"]),
        "input_token": input_token,
        "video_generation": 1,
    }


def cmd_bug0056_action(db_url: str, action: str, session_id: str, extra: str = "") -> dict[str, Any]:
    safe_db = _bootstrap_env(db_url)
    from app.core import timeutil
    from app.core.db import close_pool, one, tx
    from app.services import console_reconnect, recovery, sessions

    if action == "inspect":
        with tx() as conn:
            s = one(conn, "SELECT * FROM game_sessions WHERE id=%s", (session_id,))
            r = one(conn, "SELECT * FROM reservations WHERE id=%s", (s["reservation_id"],)) if s else None
            elig = recovery.eligibility(conn, r) if r else None
        close_pool()
        return {
            "status": s["status"],
            "end_reason": s["end_reason"],
            "seconds_used": s["seconds_used"],
            "uncredited_seconds": s["uncredited_seconds"],
            "console_down_since": str(s["console_down_since"]) if s["console_down_since"] else None,
            "console_video_generation": s["console_video_generation"],
            "contract_ends_at": s["contract_ends_at"].isoformat(),
            "recovery_eligible": bool(elig),
            "recovery_minutes": elig["minutes"] if elig else 0,
        }

    if action == "drop_and_reconnect":
        with tx() as conn:
            s = one(conn, "SELECT * FROM game_sessions WHERE id=%s", (session_id,))
            n = timeutil.now()
            outage_start = n - timedelta(seconds=15)
            new_gen = int(s["console_video_generation"] or 1) + 1
            conn.execute(
                "INSERT INTO session_console_outages(session_id, started_at) VALUES (%s, %s)",
                (session_id, outage_start),
            )
            conn.execute(
                "UPDATE game_sessions SET console_down_since=%s, console_agent_video_at=%s, "
                "console_reconnect_deadline=%s, console_video_generation=%s WHERE id=%s",
                (outage_start, n, outage_start + timedelta(seconds=120), new_gen, session_id),
            )
        close_pool()
        return {"video_generation": new_gen}

    if action == "expire_no_media":
        seconds_past = int(extra or "125")
        n = timeutil.now()
        with tx() as conn:
            conn.execute(
                "UPDATE game_sessions SET console_reconnect_deadline = %s, console_agent_video_at = NULL WHERE id=%s",
                (n - timedelta(seconds=5), session_id),
            )
        sessions.resolve_console_outages(n + timedelta(seconds=seconds_past))
        close_pool()
        return cmd_bug0056_action(db_url, "inspect", session_id)

    if action == "set_agent_restart_guard":
        with tx() as conn:
            s = one(conn, "SELECT * FROM game_sessions WHERE id=%s", (session_id,))
            n = timeutil.now()
            conn.execute(
                "UPDATE game_sessions SET profile_guard_enabled=true, profile_generation=9, profile_version=1, profile_proof_at=%s WHERE id=%s",
                (n, session_id),
            )
        close_pool()
        return {"ok": True}

    raise SystemExit(f"Unknown bug0056 action: {action}")


def cmd_seed_qa_core(db_url: str) -> dict[str, Any]:
    safe_db = _bootstrap_env(db_url)
    _ensure_migrated_and_base_seed(safe_db)
    from app import seed
    from app.core import timeutil
    from app.core.db import close_pool, insert, one, tx
    from app.services import console_profiles as profiles

    _truncate_business_tables(safe_db)
    pw = "QaPass!2026"

    with tx() as conn:
        seed.base(conn)
        conn.execute("INSERT INTO global_settings(key, value) VALUES ('setup_minutes', '0') ON CONFLICT (key) DO UPDATE SET value='0'")
        conn.execute("INSERT INTO global_settings(key, value) VALUES ('join_bonus_seconds', '0') ON CONFLICT (key) DO UPDATE SET value='0'")
        conn.execute("INSERT INTO global_settings(key, value) VALUES ('card_payments_enabled', 'false') ON CONFLICT (key) DO UPDATE SET value='false'")

        player_a = _ensure_user(conn, email="qa_player_a@qa.local", username="qa_player_a", password=pw, roles=("client",))
        player_b = _ensure_user(conn, email="qa_player_b@qa.local", username="qa_player_b", password=pw, roles=("client",))
        owner = _ensure_user(conn, email="qa_owner@qa.local", username="qa_owner", password=pw, roles=("client", "owner"))
        _enroll_owner(conn, owner["id"])
        admin_only = _ensure_user(conn, email="qa_admin_only@qa.local", username="qa_admin_only", password=pw, roles=("client", "admin"))
        superadmin = _ensure_user(conn, email="qa_super@qa.local", username="qa_super", password=pw, roles=("client", "superadmin"))

        n = timeutil.now()
        for u in (player_a, player_b):
            for kind, ctx in (("terms", "signup"), ("privacy", "signup"), ("cancellation", "checkout"), ("connection", "checkout")):
                pv = one(conn, "SELECT id FROM policy_documents WHERE kind=%s AND is_current", (kind,))
                if pv:
                    conn.execute(
                        "INSERT INTO policy_acceptances(user_id, policy_id, context, ip) VALUES (%s, %s, %s, '127.0.0.1') ON CONFLICT DO NOTHING",
                        (u["id"], pv["id"], ctx),
                    )

        plat = one(conn, "SELECT id FROM platforms WHERE code='PS5'")
        agent = insert(conn, "console_agents", {"name": "qa-core-agent", "host_name": "qa-local", "is_simulated": True, "status": "online", "last_heartbeat_at": n})
        console = insert(
            conn,
            "consoles",
            {
                "code": "QA-CORE-01",
                "name": "PS5 Core QA",
                "platform_id": plat["id"],
                "status": "online",
                "agent_id": agent["id"],
                "owner_user_id": owner["id"],
                "owner_review_status": "approved",
                "owner_approved_at": n,
                "network_tested_at": n,
                "network_download_mbps": 50,
                "network_upload_mbps": 15,
            },
        )
        insert(
            conn,
            "console_connection_configs",
            {
                "console_id": console["id"],
                "method": "simulated",
                "agent_id": agent["id"],
                "connection_status": "online",
                "video_validated_at": n,
                "audio_validated_at": n,
                "control_validated_at": n,
                "heartbeat_validated_at": n,
                "validated_at": n,
            },
        )
        conn.execute("UPDATE consoles SET is_published=true WHERE id=%s", (console["id"],))
        insert(
            conn,
            "owner_console_rates",
            {"console_id": console["id"], "min_minutes": 10, "max_minutes": 60, "rate_unit": "minute", "rate_cents": 100},
        )
        psn_acc = insert(conn, "psn_accounts", {"agent_id": agent["id"], "owner_user_id": owner["id"], "label": "QA", "account_id": "KgAAAAAAAAA=", "status": "linked"})
        game = insert(conn, "games", {"slug": "qa-core-game", "title": "QA Core Game", "status": "published", "is_demo": True, "min_minutes": 10, "max_minutes": 60})
        insert(conn, "game_platforms", {"game_id": game["id"], "platform_id": plat["id"]})
        insert(conn, "price_packages", {"name": "10 min", "minutes": 10, "price_cents": 1000})
        insert(conn, "console_game_assignments", {"console_id": console["id"], "game_id": game["id"], "starts_at": n - timedelta(minutes=10), "ends_at": n + timedelta(hours=6)})

    with tx(owner["id"]) as conn:
        prof = profiles.propose(conn, console["id"], str(owner["id"]), "Perfil Core QA", psn_acc["id"], 0, "QA_CORE_PSN")

    close_pool()
    return {
        "password": pw,
        "player_a": {"id": str(player_a["id"]), "email": player_a["email"]},
        "player_b": {"id": str(player_b["id"]), "email": player_b["email"]},
        "owner": {"id": str(owner["id"]), "email": owner["email"]},
        "admin_only": {"id": str(admin_only["id"]), "email": admin_only["email"]},
        "superadmin": {"id": str(superadmin["id"]), "email": superadmin["email"]},
        "console_id": str(console["id"]),
        "game_id": str(game["id"]),
        "profile_id": str(prof["id"]),
        "profile_version": prof["version"],
    }


def cmd_aud0003_action(db_url: str, action: str, reservation_id: str, new_owner_cents: int | None = None) -> dict[str, Any]:
    safe_db = _bootstrap_env(db_url)
    from app import worker
    from app.core.db import all_, close_pool, one, tx

    with tx() as conn:
        if action == "start_ready":
            conn.execute(
                "UPDATE reservations SET starts_at = now() - interval '1 minute', "
                "ends_at = now() + (minutes || ' minutes')::interval - interval '1 minute' WHERE id=%s",
                (reservation_id,),
            )
        st = one(conn, "SELECT * FROM owner_settlements WHERE reservation_id=%s", (reservation_id,))
        if not st:
            if action == "start_ready":
                pass
            else:
                close_pool()
                return {"settlement": None, "payout": None, "payout_count": 0, "payment": None, "refunds": [], "audits": []}
        if action == "adjust_cents" and new_owner_cents is not None:
            conn.execute("UPDATE owner_settlements SET owner_cents=%s WHERE id=%s", (new_owner_cents, st["id"]))
        elif action in ("hold", "hold_only"):
            conn.execute("UPDATE owner_settlements SET status='held' WHERE id=%s", (st["id"],))
        elif action in ("cancel_settlement", "cancel_only"):
            conn.execute("UPDATE owner_settlements SET status='cancelled', owner_cents=0 WHERE id=%s", (st["id"],))
        elif action == "eligible":
            conn.execute("UPDATE owner_settlements SET status='eligible' WHERE id=%s", (st["id"],))

    if action in ("hold", "cancel_settlement", "eligible", "reconcile", "start_ready"):
        worker.tick()
    elif action == "concurrent_ticks":
        import concurrent.futures

        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            futs = [pool.submit(worker.tick), pool.submit(worker.tick)]
            for f in futs:
                f.result()

    with tx() as conn:
        st = one(conn, "SELECT * FROM owner_settlements WHERE reservation_id=%s", (reservation_id,))
        po = one(conn, "SELECT * FROM owner_payouts WHERE settlement_id=%s", (st["id"],)) if st else None
        payout_count = (
            one(conn, "SELECT count(*)::int AS cnt FROM owner_payouts WHERE settlement_id=%s", (st["id"],))["cnt"]
            if st
            else 0
        )
        pay = one(conn, "SELECT id, status, amount_cents, provider FROM payments WHERE reservation_id=%s ORDER BY created_at DESC LIMIT 1", (reservation_id,))
        refunds = all_(conn, "SELECT id, status, amount_cents FROM refunds WHERE reservation_id=%s ORDER BY created_at ASC", (reservation_id,))
        record_ids = [rid for rid in ([str(po["id"])] if po else []) + ([str(st["id"])] if st else []) + [str(r["id"]) for r in refunds]]
        audits = (
            all_(
                conn,
                "SELECT action, table_name, record_id, reason, details, (actor_user_id IS NOT NULL) AS has_actor "
                "FROM audit_logs WHERE record_id = ANY(%s) ORDER BY id ASC",
                (record_ids,),
            )
            if record_ids
            else []
        )

    close_pool()
    return {
        "settlement": {
            "id": str(st["id"]),
            "status": st["status"],
            "owner_cents": st["owner_cents"],
            "base_cents": st["base_cents"],
        }
        if st
        else None,
        "payout": {
            "id": str(po["id"]),
            "status": po["status"],
            "amount_cents": po["amount_cents"],
            "provider": po["provider"],
        }
        if po
        else None,
        "payout_count": payout_count,
        "payment": {
            "id": str(pay["id"]),
            "status": pay["status"],
            "amount_cents": pay["amount_cents"],
            "provider": pay["provider"],
        }
        if pay
        else None,
        "refunds": [{"id": str(r["id"]), "status": r["status"], "amount_cents": r["amount_cents"]} for r in refunds],
        "audits": [dict(a) for a in audits],
    }


def cmd_aud0003_lock_reduce(db_url: str, reservation_id: str, new_owner_cents: int, hold_ms: int = 800) -> dict[str, Any]:
    """Acquire FOR UPDATE on owner_settlements, update owner_cents, signal LOCKED, hold, and commit."""
    import time
    import psycopg
    from psycopg.rows import dict_row

    safe_db = _bootstrap_env(db_url)
    with psycopg.connect(safe_db, autocommit=True, row_factory=dict_row) as check_conn:
        verify_live_db(check_conn)
    with psycopg.connect(safe_db, row_factory=dict_row) as conn:
        with conn.transaction():
            st = conn.execute(
                "SELECT id, status, owner_cents FROM owner_settlements WHERE reservation_id=%s FOR UPDATE",
                (reservation_id,),
            ).fetchone()
            if not st:
                raise RuntimeError("owner_settlements not found for reservation")
            conn.execute(
                "UPDATE owner_settlements SET owner_cents=%s, updated_at=now() WHERE id=%s",
                (new_owner_cents, st["id"]),
            )
            print("LOCKED", flush=True)
            time.sleep(max(0.1, hold_ms / 1000.0))
    return {"locked_and_committed": True, "settlement_id": str(st["id"]), "new_owner_cents": new_owner_cents}


def main() -> None:
    if len(sys.argv) < 2:
        raise SystemExit("Usage: qa_db_helper.py <command> [args...]")
    cmd = sys.argv[1]
    db_url = os.getenv("E2E_DATABASE_URL") or os.getenv("TEST_DATABASE_URL") or os.getenv("DATABASE_URL") or ""

    if cmd == "verify":
        res = cmd_verify(db_url)
    elif cmd == "probe-binding":
        res = cmd_probe_binding(db_url, sys.argv[2], sys.argv[3] if len(sys.argv) > 3 else "")
    elif cmd == "reset":
        res = cmd_reset(db_url)
    elif cmd == "seed-aud0017":
        res = cmd_seed_aud0017(db_url)
    elif cmd == "get-aud0017-hours":
        res = cmd_get_aud0017_hours(db_url, sys.argv[2])
    elif cmd == "seed-aud0003":
        res = cmd_seed_aud0003(db_url)
    elif cmd == "worker-tick":
        adv = int(sys.argv[2]) if len(sys.argv) > 2 else 0
        res = cmd_worker_tick(db_url, advance_minutes=adv)
    elif cmd == "aud0003-action":
        action = sys.argv[2]
        rid = sys.argv[3]
        cents = int(sys.argv[4]) if len(sys.argv) > 4 else None
        res = cmd_aud0003_action(db_url, action, rid, cents)
    elif cmd == "aud0003-lock-reduce":
        rid = sys.argv[2]
        cents = int(sys.argv[3])
        hold_ms = int(sys.argv[4]) if len(sys.argv) > 4 else 800
        res = cmd_aud0003_lock_reduce(db_url, rid, cents, hold_ms)
    elif cmd == "totp":
        import pyotp
        from app.core import timeutil
        res = {"code": pyotp.TOTP(sys.argv[2]).at(timeutil.now())}
    elif cmd == "seed-mel0012":
        res = cmd_seed_mel0012(db_url)
    elif cmd == "mel0012-action":
        res = cmd_mel0012_action(db_url, sys.argv[2], sys.argv[3], sys.argv[4] if len(sys.argv) > 4 else "")
    elif cmd == "seed-bug0056":
        res = cmd_seed_bug0056(db_url, sys.argv[2] if len(sys.argv) > 2 else "connecting")
    elif cmd == "bug0056-action":
        res = cmd_bug0056_action(db_url, sys.argv[2], sys.argv[3], sys.argv[4] if len(sys.argv) > 4 else "")
    elif cmd == "seed-qa-core":
        res = cmd_seed_qa_core(db_url)
    else:
        raise SystemExit(f"Unknown command: {cmd}")

    print(json.dumps(res, default=str))


if __name__ == "__main__":
    main()
