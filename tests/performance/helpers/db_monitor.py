"""PostgreSQL telemetry sampler for isolated QA database."""
from __future__ import annotations

import statistics
import time
from typing import Any

from .safety import assert_safe_database_url, verify_live_database_identity


class DbMonitor:
    def __init__(self, database_url: str, app_pool_size: int | None = None) -> None:
        self.database_url = assert_safe_database_url(database_url)
        self.app_pool_size = app_pool_size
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
                  count(*) FILTER (
                    WHERE state = 'idle in transaction'
                      AND (clock_timestamp() - state_change) > interval '5 seconds'
                  ) AS stuck_idle_in_tx,
                  coalesce(
                    max(greatest(0, extract(epoch from (clock_timestamp() - state_change)) * 1000))
                    FILTER (WHERE state = 'idle in transaction'),
                    0
                  ) AS max_idle_in_tx_ms,
                  count(*) FILTER (WHERE wait_event_type = 'Lock') AS waiting_lock,
                  coalesce(
                    max(greatest(0, extract(epoch from (clock_timestamp() - query_start)) * 1000))
                    FILTER (WHERE state = 'active'),
                    0
                  ) AS max_active_query_ms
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
                SELECT xact_commit, xact_rollback, deadlocks, blk_read_time, blk_write_time, temp_files, temp_bytes,
                       pg_database_size(current_database()) AS db_size_bytes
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

        total_conns = int(act["total_connections"]) if act else 0
        active_conns = int(act["active"]) if act else 0
        pool_denom = self.app_pool_size if self.app_pool_size and self.app_pool_size > 0 else max_conn
        pool_util_pct = round((total_conns / pool_denom * 100.0), 2) if pool_denom > 0 else 0.0
        active_pool_util_pct = round((active_conns / pool_denom * 100.0), 2) if pool_denom > 0 else 0.0
        server_util_pct = round((total_conns / max_conn * 100.0), 2) if max_conn > 0 else 0.0
        db_size_mb = round(float(db_stat["db_size_bytes"]) / (1024 * 1024), 2) if db_stat and db_stat.get("db_size_bytes") is not None else 0.0

        entry = {
            "ts": round(time.time(), 3),
            "max_connections": max_conn,
            "app_pool_size": self.app_pool_size,
            "total_connections": total_conns,
            "active": active_conns,
            "idle": int(act["idle"]) if act else 0,
            "idle_in_tx": int(act["idle_in_tx"]) if act else 0,
            "stuck_idle_in_tx": int(act["stuck_idle_in_tx"]) if act else 0,
            "max_idle_in_tx_ms": round(float(act["max_idle_in_tx_ms"] or 0.0), 2) if act else 0.0,
            "waiting_lock": int(act["waiting_lock"]) if act else 0,
            "max_active_query_ms": round(float(act["max_active_query_ms"] or 0.0), 2) if act else 0.0,
            "total_locks": int(locks["total_locks"]) if locks else 0,
            "ungranted_locks": int(locks["ungranted_locks"]) if locks else 0,
            "pool_utilization_pct": pool_util_pct,
            "active_pool_utilization_pct": active_pool_util_pct,
            "server_conn_utilization_pct": server_util_pct,
            "db_size_mb": db_size_mb,
            **delta,
        }
        self.samples.append(entry)
        return entry

    def summary(self) -> dict[str, Any]:
        if not self.samples:
            return {}
        first = self.samples[0]
        last = self.samples[-1]
        return {
            "samples_count": len(self.samples),
            "max_connections": last.get("max_connections", 0),
            "app_pool_size": self.app_pool_size,
            "start_total_connections": first["total_connections"],
            "end_total_connections": last["total_connections"],
            "avg_total_connections": round(statistics.mean(s["total_connections"] for s in self.samples), 2),
            "peak_total_connections": max(s["total_connections"] for s in self.samples),
            "peak_active_connections": max(s["active"] for s in self.samples),
            "avg_active_connections": round(statistics.mean(s["active"] for s in self.samples), 2),
            "peak_idle_connections": max(s["idle"] for s in self.samples),
            "peak_idle_in_tx": max(s["idle_in_tx"] for s in self.samples),
            "peak_stuck_idle_in_tx": max(s.get("stuck_idle_in_tx", 0) for s in self.samples),
            "max_idle_in_tx_ms": max(s.get("max_idle_in_tx_ms", 0.0) for s in self.samples),
            "peak_waiting_lock": max(s["waiting_lock"] for s in self.samples),
            "peak_ungranted_locks": max(s["ungranted_locks"] for s in self.samples),
            "max_active_query_ms": max(s["max_active_query_ms"] for s in self.samples),
            "pool_utilization_peak_pct": max(s.get("pool_utilization_pct", 0.0) for s in self.samples),
            "active_pool_utilization_peak_pct": max(s.get("active_pool_utilization_pct", 0.0) for s in self.samples),
            "server_conn_utilization_peak_pct": max(s.get("server_conn_utilization_pct", 0.0) for s in self.samples),
            "db_size_start_mb": first.get("db_size_mb", 0.0),
            "db_size_end_mb": last.get("db_size_mb", 0.0),
            "db_size_delta_mb": round(last.get("db_size_mb", 0.0) - first.get("db_size_mb", 0.0), 2),
            "delta_xact_commit": last.get("delta_xact_commit", 0),
            "delta_xact_rollback": last.get("delta_xact_rollback", 0),
            "delta_deadlocks": last.get("delta_deadlocks", 0),
            "delta_temp_files": last.get("delta_temp_files", 0),
            "delta_temp_bytes": last.get("delta_temp_bytes", 0),
        }
