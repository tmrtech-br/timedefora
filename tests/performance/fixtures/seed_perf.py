"""Isolated QA performance database seeder.

Drops/recreates schema ONLY on local test/perf databases (enforced by safety.py).
"""
from __future__ import annotations

import json
import os
import sys
from datetime import timedelta
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[3]
BACKEND_DIR = REPO_ROOT / "backend"
PERF_DIR = REPO_ROOT / "tests" / "performance"
sys.path.insert(0, str(BACKEND_DIR))
sys.path.insert(0, str(PERF_DIR))

from helpers.safety import (  # noqa: E402
    assert_no_external_proxy,
    assert_no_real_credentials,
    assert_perf_opt_in,
    assert_safe_database_url,
    assert_safe_env_flags,
    verify_live_database_identity,
)


def seed_performance_db(db_url: str | None, user_count: int = 50) -> dict:
    assert_perf_opt_in()
    assert_no_external_proxy()
    assert_no_real_credentials()
    assert_safe_env_flags()
    safe_db_url = assert_safe_database_url(db_url)

    os.environ["DATABASE_URL"] = safe_db_url
    os.environ.setdefault("APP_SECRET_KEY", "perf-test-secret-key-isolated-local-000000")
    os.environ.setdefault("DELETION_EMAIL_HMAC_KEYS", '{"v1":"perf-deletion-key-isolated-000001"}')
    os.environ.setdefault("RUN_WORKER", "false")

    import psycopg  # noqa: E402
    from app import migrate, seed  # noqa: E402
    from app.core import security, timeutil  # noqa: E402
    from app.core.db import close_pool, insert, one, tx  # noqa: E402

    with psycopg.connect(safe_db_url, autocommit=True) as c:
        verify_live_database_identity(c)
        c.execute("drop schema if exists public cascade")
        c.execute("drop schema if exists extensions cascade")
        c.execute("create schema public")

    migrate.migrate(safe_db_url, verbose=False)

    manifest: dict = {"users": [], "games": [], "consoles": []}
    agent_token = "perf-agent-token-isolated-001"
    test_password = "PerfTest!2026"

    with tx() as conn:
        seed.base(conn)
        seed.demo(conn)

        # Create superadmin without MFA requirement for perf or with known TOTP
        pw_hash = security.hash_password(test_password)
        admin = insert(
            conn,
            "users",
            {
                "email": "perf_admin@locaplay.local",
                "username": "perf_admin",
                "full_name": "Perf Admin",
                "password_hash": pw_hash,
                "email_verified_at": timeutil.now(),
            },
        )
        role_row = one(conn, "select id from roles where code='superadmin'")
        insert(conn, "role_assignments", {"user_id": admin["id"], "role_id": role_row["id"]})
        manifest["admin_email"] = admin["email"]

        # Create simulated agent with known token
        agent = insert(
            conn,
            "console_agents",
            {
                "name": "Perf-Agent-Sim-01",
                "host_name": "perf-local-sim",
                "is_simulated": True,
                "credential_hash": security.sha256(agent_token),
                "max_simultaneous_consoles": 6,
                "status": "online",
                "last_heartbeat_at": timeutil.now(),
            },
        )
        manifest["agent_id"] = str(agent["id"])
        manifest["agent_token"] = agent_token

        # Create player pool
        client_role = one(conn, "select id from roles where code='client'")
        for i in range(1, user_count + 1):
            email = f"perf_user_{i:03d}@locaplay.local"
            u = insert(
                conn,
                "users",
                {
                    "email": email,
                    "username": f"perf_user_{i:03d}",
                    "full_name": f"Perf User {i:03d}",
                    "password_hash": pw_hash,
                    "email_verified_at": timeutil.now(),
                },
            )
            insert(conn, "role_assignments", {"user_id": u["id"], "role_id": client_role["id"]})
            manifest["users"].append({"id": str(u["id"]), "email": email})

        # Discover seeded games and consoles
        games = conn.execute("select id, slug, title from games where status='published'").fetchall()
        consoles = conn.execute("select id, code, name from consoles").fetchall()
        manifest["games"] = [{"id": str(g["id"]), "slug": g["slug"], "title": g["title"]} for g in games]
        manifest["consoles"] = [{"id": str(c["id"]), "code": c["code"], "name": c["name"]} for c in consoles]

        # Ensure console_game_assignments cover a wide future window for perf bookings
        now = timeutil.now()
        if games and consoles:
            for c in consoles:
                conn.execute("update consoles set agent_id=%s where id=%s and agent_id is null", (agent["id"], c["id"]))
                for g in games[:2]:
                    existing = one(
                        conn,
                        "select id from console_game_assignments where console_id=%s and game_id=%s",
                        (c["id"], g["id"]),
                    )
                    if not existing:
                        insert(
                            conn,
                            "console_game_assignments",
                            {
                                "console_id": c["id"],
                                "game_id": g["id"],
                                "starts_at": now - timedelta(hours=1),
                                "ends_at": now + timedelta(days=7),
                            },
                        )

    close_pool()
    manifest["password"] = test_password
    out_file = PERF_DIR / "reports" / "seed_manifest.json"
    out_file.parent.mkdir(parents=True, exist_ok=True)
    out_file.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return manifest


if __name__ == "__main__":
    db_url = os.getenv("PERF_DATABASE_URL", "")
    m = seed_performance_db(db_url)
    print(f"Seeded OK: {len(m['users'])} users, {len(m['games'])} games, {len(m['consoles'])} consoles.")
