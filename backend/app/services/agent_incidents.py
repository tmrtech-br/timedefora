"""Card 551: fechamento automático e saneamento idempotente de incidentes `agent_offline`.

Regras de segurança:
- Nunca apaga histórico: sempre atualiza `resolved_at`, `compensation` e `compensation_notes` e registra `incident.resolved` em `audit_logs`.
- Nunca fecha automaticamente incidentes vinculados a uma reserva (`reservation_id IS NOT NULL`), pois exigem decisão humana de compensação/repasse/comissão.
- Nunca fecha automaticamente incidentes abertos manualmente pela equipe (`created_by IS NOT NULL`).
- Nunca fecha incidentes de outros tipos (`console_failure`, `stream_failure`, `platform_delay`, `other`).
- Usa `ORDER BY i.id FOR UPDATE OF i SKIP LOCKED` para ser idempotente e seguro sob concorrência sem bloquear o heartbeat nem disputas manuais.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, Iterable

from ..core import timeutil
from ..core.db import all_, audit_event, one
from .settings_store import DEFAULTS, get_settings

AUTO_CLOSE_HEARTBEAT_NOTE = 'Encerrado automaticamente: agente voltou a responder (heartbeat recebido).'
AUTO_CLOSE_HEALTH_NOTE = 'Encerrado automaticamente: comunicação com o agente restabelecida.'
STALE_CLEANUP_ONLINE_NOTE = (
    'Encerrado automaticamente (rotina de saneamento): agente voltou a ficar online após a abertura do incidente.'
)
STALE_CLEANUP_CONSOLE_ONLINE_NOTE = (
    'Encerrado automaticamente (rotina de saneamento): console voltou a ficar online após a abertura do incidente.'
)
STALE_CLEANUP_RETIRED_NOTE = (
    'Encerrado automaticamente (rotina de saneamento): console arquivado ou desativado.'
)


def close_for_agent(
    conn,
    agent_id,
    now: datetime | None = None,
    *,
    trigger: str = 'agent_heartbeat',
    note: str | None = None,
) -> list[dict[str, Any]]:
    """Fecha incidentes abertos de `agent_offline` sem reserva para consoles ativos do agente."""
    resolved_at = now or timeutil.now()
    resolved_note = note or AUTO_CLOSE_HEARTBEAT_NOTE
    closed = all_(
        conn,
        """
        with candidates as (
            select i.id
            from service_incidents i
            join consoles c on c.id = i.console_id
            join console_connection_configs cfg on cfg.console_id = c.id
            where i.kind = 'agent_offline'
              and i.resolved_at is null
              and i.reservation_id is null
              and i.created_by is null
              and c.deleted_at is null
              and c.status <> 'disabled'
              and cfg.agent_id = %s
            order by i.id
            for update of i skip locked
        )
        update service_incidents i
        set resolved_at = %s,
            compensation = coalesce(i.compensation, 'none'),
            compensation_notes = case
                when nullif(btrim(i.compensation_notes), '') is null then %s
                else i.compensation_notes || E'\n' || %s
            end
        from candidates
        where i.id = candidates.id
          and i.resolved_at is null
        returning i.id, i.console_id, i.started_at, i.resolved_at, i.compensation, i.compensation_notes
        """,
        (agent_id, resolved_at, resolved_note, resolved_note),
    )
    for row in closed:
        audit_event(
            conn,
            'incident.resolved',
            'service_incidents',
            row['id'],
            reason=resolved_note,
            details={
                'compensation': row['compensation'],
                'auto_resolved': True,
                'trigger': trigger,
                'agent_id': str(agent_id),
                'console_id': str(row['console_id']) if row.get('console_id') else None,
            },
        )
    return closed


def close_for_consoles(
    conn,
    console_ids: Iterable[Any],
    now: datetime | None = None,
    *,
    trigger: str = 'console_health',
    note: str | None = None,
) -> list[dict[str, Any]]:
    """Fecha em lote incidentes abertos de `agent_offline` sem reserva para os consoles saudáveis informados."""
    ids = list(dict.fromkeys(cid for cid in console_ids if cid is not None))
    if not ids:
        return []
    resolved_at = now or timeutil.now()
    resolved_note = note or AUTO_CLOSE_HEALTH_NOTE
    closed = all_(
        conn,
        """
        with candidates as (
            select i.id
            from service_incidents i
            where i.kind = 'agent_offline'
              and i.resolved_at is null
              and i.reservation_id is null
              and i.created_by is null
              and i.console_id = any(%s)
            order by i.id
            for update of i skip locked
        )
        update service_incidents i
        set resolved_at = %s,
            compensation = coalesce(i.compensation, 'none'),
            compensation_notes = case
                when nullif(btrim(i.compensation_notes), '') is null then %s
                else i.compensation_notes || E'\n' || %s
            end
        from candidates
        where i.id = candidates.id
          and i.resolved_at is null
        returning i.id, i.console_id, i.started_at, i.resolved_at, i.compensation, i.compensation_notes
        """,
        (ids, resolved_at, resolved_note, resolved_note),
    )
    for row in closed:
        audit_event(
            conn,
            'incident.resolved',
            'service_incidents',
            row['id'],
            reason=resolved_note,
            details={
                'compensation': row['compensation'],
                'auto_resolved': True,
                'trigger': trigger,
                'console_id': str(row['console_id']) if row.get('console_id') else None,
            },
        )
    return closed


def classify_open_agent_offline_incident(
    row: dict[str, Any],
    *,
    now: datetime,
    timeout_seconds: int,
    include_retired: bool = False,
    older_than: timedelta | None = None,
) -> tuple[bool, str, str]:
    """Avalia se um incidente aberto de `agent_offline` é elegível para saneamento automático.

    Retorna `(elegivel, codigo_motivo, nota_ou_explicacao)`.
    """
    if row.get('kind') != 'agent_offline':
        return False, 'not_agent_offline', 'Tipo de incidente não é agent_offline.'
    if row.get('resolved_at') is not None:
        return False, 'already_resolved', 'Incidente já está resolvido.'
    if row.get('reservation_id') is not None:
        return False, 'reservation_linked', 'Incidente vinculado a reserva exige decisão manual.'
    if row.get('created_by') is not None:
        return False, 'manual_incident', 'Incidente aberto manualmente pela equipe exige encerramento manual.'
    if row.get('console_id') is None or row.get('console_exists') is False:
        return False, 'no_console', 'Incidente sem console associado.'

    started_at = row.get('started_at')
    if older_than is not None and started_at is not None and (now - started_at) < older_than:
        return False, 'too_recent', 'Incidente mais recente que o filtro de idade mínima.'

    if row.get('console_deleted_at') is not None or row.get('console_status') == 'disabled':
        if include_retired:
            return True, 'console_retired', STALE_CLEANUP_RETIRED_NOTE
        return False, 'console_retired', 'Console arquivado ou desativado (use --include-retired para encerrar).'

    last_hb = row.get('agent_last_heartbeat_at')
    if row.get('connection_method') == 'simulated':
        if row.get('console_status') == 'online' and (last_hb is None or started_at is None or last_hb >= started_at):
            return True, 'console_online', STALE_CLEANUP_CONSOLE_ONLINE_NOTE
        return False, 'console_still_offline', 'Console simulado ainda não está online após a abertura do incidente.'

    if row.get('agent_id') is None:
        return False, 'no_agent', 'Console sem agente associado.'

    timeout = timedelta(seconds=max(1, int(timeout_seconds)))
    hb_fresh = last_hb is not None and (now - last_hb) <= timeout
    if row.get('agent_status') == 'online' and hb_fresh:
        if started_at is not None and last_hb < started_at:
            return False, 'heartbeat_predates_incident', 'Último heartbeat é anterior à abertura do incidente.'
        return True, 'agent_online', STALE_CLEANUP_ONLINE_NOTE

    return False, 'agent_still_offline', 'Agente ainda está offline ou sem heartbeat recente.'


def _heartbeat_timeout_seconds(conn, override: int | None) -> int:
    if override is not None:
        return max(1, int(override))
    try:
        st = get_settings(conn)
        return max(1, int(st.get('agent_heartbeat_timeout_seconds', DEFAULTS['agent_heartbeat_timeout_seconds'])))
    except Exception:
        return int(DEFAULTS['agent_heartbeat_timeout_seconds'])


def close_stale_agent_offline_incidents(
    conn,
    now: datetime | None = None,
    *,
    apply: bool = False,
    include_retired: bool = False,
    older_than: timedelta | None = None,
    timeout_seconds: int | None = None,
) -> dict[str, Any]:
    """Analisa (`apply=False`) ou encerra (`apply=True`) incidentes antigos abertos de `agent_offline`."""
    resolved_at = now or timeutil.now()
    timeout_sec = _heartbeat_timeout_seconds(conn, timeout_seconds)
    total_open = None
    if apply:
        total_open = one(
            conn,
            "select count(*) as n from service_incidents where kind = 'agent_offline' and resolved_at is null",
        )['n']
    lock_clause = ' for update of i skip locked' if apply else ''
    rows = all_(
        conn,
        f"""
        select i.id, i.console_id, i.reservation_id, i.created_by, i.kind, i.description, i.started_at, i.resolved_at,
               i.compensation, i.compensation_notes,
               (c.id is not null) as console_exists,
               c.code as console_code,
               c.name as console_name,
               c.status as console_status,
               c.deleted_at as console_deleted_at,
               cfg.method as connection_method,
               ag.id as agent_id,
               ag.name as agent_name,
               ag.status as agent_status,
               ag.is_simulated as agent_is_simulated,
               ag.last_heartbeat_at as agent_last_heartbeat_at
        from service_incidents i
        left join consoles c on c.id = i.console_id
        left join console_connection_configs cfg on cfg.console_id = c.id
        left join console_agents ag on ag.id = cfg.agent_id
        where i.kind = 'agent_offline'
          and i.resolved_at is null
        order by i.id{lock_clause}
        """,
    )

    eligible_items: list[dict[str, Any]] = []
    skipped_items: list[dict[str, Any]] = []
    closed_count = 0

    for row in rows:
        eligible, reason_code, note = classify_open_agent_offline_incident(
            row,
            now=resolved_at,
            timeout_seconds=timeout_sec,
            include_retired=include_retired,
            older_than=older_than,
        )
        summary_row = {
            'id': str(row['id']),
            'console_id': str(row['console_id']) if row.get('console_id') else None,
            'console_code': row.get('console_code'),
            'console_status': row.get('console_status'),
            'agent_id': str(row['agent_id']) if row.get('agent_id') else None,
            'agent_status': row.get('agent_status'),
            'started_at': row['started_at'].isoformat() if row.get('started_at') else None,
            'last_heartbeat_at': (
                row['agent_last_heartbeat_at'].isoformat() if row.get('agent_last_heartbeat_at') else None
            ),
            'reason_code': reason_code,
        }
        if not eligible:
            skipped_items.append({**summary_row, 'reason': note})
            continue

        item = {**summary_row, 'note': note}
        if apply:
            updated = one(
                conn,
                """
                update service_incidents
                set resolved_at = %s,
                    compensation = coalesce(compensation, 'none'),
                    compensation_notes = case
                        when nullif(btrim(compensation_notes), '') is null then %s
                        else compensation_notes || E'\n' || %s
                    end
                where id = %s
                  and resolved_at is null
                  and created_by is null
                  and reservation_id is null
                returning id, compensation, resolved_at, compensation_notes
                """,
                (resolved_at, note, note, row['id']),
            )
            if updated:
                closed_count += 1
                item['resolved_at'] = updated['resolved_at'].isoformat()
                audit_event(
                    conn,
                    'incident.resolved',
                    'service_incidents',
                    updated['id'],
                    reason=note,
                    details={
                        'compensation': updated['compensation'],
                        'auto_resolved': True,
                        'trigger': 'stale_cleanup',
                        'reason_code': reason_code,
                        'console_id': str(row['console_id']) if row.get('console_id') else None,
                        'agent_id': str(row['agent_id']) if row.get('agent_id') else None,
                    },
                )
        eligible_items.append(item)

    locked_skipped = max(0, total_open - len(rows)) if total_open is not None else 0

    return {
        'dry_run': not apply,
        'checked': len(rows),
        'eligible': len(eligible_items),
        'closed': closed_count,
        'skipped': len(skipped_items),
        'locked_skipped': locked_skipped,
        'timeout_seconds': timeout_sec,
        'include_retired': include_retired,
        'items': eligible_items,
        'skipped_items': skipped_items,
    }
