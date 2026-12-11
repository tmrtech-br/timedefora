"""PostgreSQL telemetry sampler for isolated QA database."""
from __future__ import annotations

import statistics
import time
from typing import Any

from .safety import assert_safe_database_url, verify_live_database_identity


class DbMonitor:
    def __init__(self, database_url: str) -> None:
        self.database_url = assert_safe_database_url(database_url)
        self.samples: list[dict[str, Any]] = []
        self._baseline_stats: dict[str, Any] | None = None
        self._identity_verified = False

    def sample_once(self) -> dict[str, Any]:
        import psycopg
        from psycopg.rows import dict_row

        with psycopg.connect(
            self.database_url,
            row_factory=dict_row,
            autocommit=True,
            connect_timeout=2,
        ) as conn:
            if not self._identity_verified:
                verify_live_database_identity(conn)
                self._identity_verified = True
            max_conn_row = conn.execute("SHOW max_connections").fetchone()
            max_conn = int(max_conn_row["max_connections"]) if max_conn_row else 0

            act = conn.execute(
                """
                SELECT
                  count(*) AS total_connections,
                  count(*) FILTER (WHERE state = 'active') AS active,
                  count(*) FILTER (WHERE state = 'idle') AS idle,
                  count(*) FILTER (WHERE state = 'idle in transaction') AS idle_in_tx,
                  count(*) FILTER (WHERE wait_event_type = 'Lock') AS waiting_lock,
                  coalesce(max(extract(epoch from (now() - query_start)) * 1000) FILTER (WHERE state = 'active'), 0) AS max_active_query_ms
                FROM pg_stat_activity
                WHERE datname = current_database()
                  AND pid <> pg_backend_pid()
                """
            ).fetchone()

            locks = conn.execute(
                """
                SELECT
                  count(*) AS total_locks,
                  count(*) FILTER (WHERE NOT granted) AS ungranted_locks
                FROM pg_locks l
                JOIN pg_database d ON d.oid = l.database
                WHERE d.datname = current_database()
                """
            ).fetchone()

            db_stat = conn.execute(
                """
                SELECT xact_commit, xact_rollback, deadlocks, blk_read_time, blk_write_time, temp_files, temp_bytes
                FROM pg_stat_database
                WHERE datname = current_database()
                """
            ).fetchone()

        if self._baseline_stats is None and db_stat:
            self._baseline_stats = dict(db_stat)

        delta = {}
        if db_stat and self._baseline_stats:
            for k in ("xact_commit", "xact_rollback", "deadlocks", "temp_files", "temp_bytes"):
                delta[f"delta_{k}"] = int(db_stat[k]) - int(self._baseline_stats[k])

        entry = {
            "ts": round(time.time(), 3),
            "max_connections": max_conn,
            "total_connections": int(act["total_connections"]) if act else 0,
            "active": int(act["active"]) if act else 0,
            "idle": int(act["idle"]) if act else 0,
            "idle_in_tx": int(act["idle_in_tx"]) if act else 0,
            "waiting_lock": int(act["waiting_lock"]) if act else 0,
            "max_active_query_ms": round(float(act["max_active_query_ms"] or 0.0), 2) if act else 0.0,
            "total_locks": int(locks["total_locks"]) if locks else 0,
            "ungranted_locks": int(locks["ungranted_locks"]) if locks else 0,
            **delta,
        }
        self.samples.append(entry)
        return entry

    def summary(self) -> dict[str, Any]:
        if not self.samples:
            return {}
        last = self.samples[-1]
        return {
            "samples_count": len(self.samples),
            "max_connections": last.get("max_connections", 0),
            "peak_total_connections": max(s["total_connections"] for s in self.samples),
            "peak_active_connections": max(s["active"] for s in self.samples),
            "avg_active_connections": round(statistics.mean(s["active"] for s in self.samples), 2),
            "peak_idle_in_tx": max(s["idle_in_tx"] for s in self.samples),
            "peak_waiting_lock": max(s["waiting_lock"] for s in self.samples),
            "peak_ungranted_locks": max(s["ungranted_locks"] for s in self.samples),
            "max_active_query_ms": max(s["max_active_query_ms"] for s in self.samples),
            "delta_xact_commit": last.get("delta_xact_commit", 0),
            "delta_xact_rollback": last.get("delta_xact_rollback", 0),
            "delta_deadlocks": last.get("delta_deadlocks", 0),
        }
