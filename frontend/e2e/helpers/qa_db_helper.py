"""Isolated QA database helper for Playwright E2E integration tests.

Fail-closed: only connects to local loopback disposable databases matching test/perf/e2e naming.
"""
from __future__ import annotations

import ipaddress
import json
import os
import re
import sys
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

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


def assert_disposable_db(db_url: str) -> str:
    if not db_url or not db_url.strip():
        raise RuntimeError("[BLOQUEADO] E2E_DATABASE_URL ausente.")
    candidate = db_url.strip()
    lower = candidate.lower()
    if any(dom in lower for dom in FORBIDDEN_DOMAINS):
        raise RuntimeError("[BLOQUEADO] Domínio proibido no banco de QA.")
    parsed = urlparse(candidate)
    if parsed.scheme.lower() not in ("postgresql", "postgres", "postgresql+psycopg"):
        raise RuntimeError(f"[BLOQUEADO] Esquema inválido de banco: {parsed.scheme!r}")
    host = (parsed.hostname or "").strip().lower()
    if host not in ALLOWED_HOSTS:
        raise RuntimeError(f"[BLOQUEADO] Host de banco não local: {host!r}")
    dbname = (parsed.path or "").lstrip("/").strip().lower()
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


def cmd_seed_aud0003(db_url: str) -> dict[str, Any]:
    safe_db = _bootstrap_env(db_url)
    _ensure_migrated_and_base_seed(safe_db)
    from app import seed
    from app.core import security, timeutil
    from app.core.db import close_pool, insert, one, tx
    import psycopg
    from psycopg.rows import dict_row

    # Clean business tables without dropping public schema so running QA uvicorn pool stays valid
    clean_tables = [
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
        "consoles",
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
    with psycopg.connect(safe_db, autocommit=True, row_factory=dict_row) as conn:
        verify_live_db(conn)
        conn.execute("ALTER TABLE audit_logs DISABLE TRIGGER audit_logs_no_update")
        conn.execute("TRUNCATE " + ", ".join(clean_tables) + " RESTART IDENTITY CASCADE")
        conn.execute("ALTER TABLE audit_logs ENABLE TRIGGER audit_logs_no_update")

    owner_pw = "QaOwner!2026"
    player_pw = "QaPlayer!2026"
    admin_pw = "QaAdmin!2026"

    with tx() as conn:
        seed.base(conn)
        conn.execute("INSERT INTO global_settings(key, value) VALUES ('setup_minutes', '0') ON CONFLICT (key) DO UPDATE SET value='0'")
        conn.execute("INSERT INTO global_settings(key, value) VALUES ('join_bonus_seconds', '0') ON CONFLICT (key) DO UPDATE SET value='0'")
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
                return {"settlement": None, "payout": None, "audits": []}
        if action == "adjust_cents" and new_owner_cents is not None:
            conn.execute("UPDATE owner_settlements SET owner_cents=%s WHERE id=%s", (new_owner_cents, st["id"]))
        elif action == "hold":
            conn.execute("UPDATE owner_settlements SET status='held' WHERE id=%s", (st["id"],))
        elif action == "eligible":
            conn.execute("UPDATE owner_settlements SET status='eligible' WHERE id=%s", (st["id"],))

    if action in ("hold", "eligible", "reconcile", "start_ready"):
        worker.tick()

    with tx() as conn:
        st = one(conn, "SELECT * FROM owner_settlements WHERE reservation_id=%s", (reservation_id,))
        po = one(conn, "SELECT * FROM owner_payouts WHERE settlement_id=%s", (st["id"],)) if st else None
        audits = (
            all_(
                conn,
                "SELECT action, table_name, record_id, details FROM audit_logs WHERE record_id=%s ORDER BY id ASC",
                (str(po["id"]),),
            )
            if po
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
        "audits": [dict(a) for a in audits],
    }


def main() -> None:
    if len(sys.argv) < 2:
        raise SystemExit("Usage: qa_db_helper.py <command> [args...]")
    cmd = sys.argv[1]
    db_url = os.getenv("E2E_DATABASE_URL") or os.getenv("TEST_DATABASE_URL") or os.getenv("DATABASE_URL") or ""

    if cmd == "verify":
        res = cmd_verify(db_url)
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
    elif cmd == "totp":
        import pyotp
        from app.core import timeutil
        res = {"code": pyotp.TOTP(sys.argv[2]).at(timeutil.now())}
    else:
        raise SystemExit(f"Unknown command: {cmd}")

    print(json.dumps(res, default=str))


if __name__ == "__main__":
    main()
