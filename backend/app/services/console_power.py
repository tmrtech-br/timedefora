"""Energia do console: ligar antes da sessão e hibernar quando ninguém vai usar. Tudo parametrizável.

Parâmetros globais (menu Parâmetros) e do cadastro de cada console:
- console_standby_enabled (global) + standby_after_session (console): hibernar ao fim da sessão / quando ocioso.
- keep_awake_for_next_enabled (global) + keep_awake_minutes (console): não hibernar se houver reserva começando
  dentro desse intervalo (o próximo jogador não espera o console acordar).
- prewake_enabled + prep_lead_minutes (global): a preparação (acordar + abrir o jogo) começa N minutos antes do
  início (ver preparation.lead).

Nunca mexe num console com sessão de outro jogador em andamento.
"""
from __future__ import annotations

import logging
from datetime import timedelta

from ..core import timeutil
from ..core.db import tx
from ..gamebridge import AdapterError, get_adapter
from . import agent_audit
from .consoles import console_ref
from .settings_store import get_settings

log = logging.getLogger('locaplay.console_power')
OCCUPYING = ('pending_payment', 'confirmed', 'active')


def keep_awake_minutes(ref) -> int:
    try:
        return max(0, int((ref.settings or {}).get('keep_awake_minutes', 15)))
    except (TypeError, ValueError):
        return 15


def _busy(conn, console_id, exclude_session=None) -> bool:
    """Outro jogador com sessão liberada/em andamento no console."""
    q = "select 1 from game_sessions where console_id in (select public.physical_console_ids(%s)) and status in ('ready','active')"
    args: list = [console_id]
    if exclude_session:
        q += ' and id<>%s'
        args.append(exclude_session)
    return bool(conn.execute(q + ' limit 1', args).fetchone())


def _upcoming(conn, console_id, within: timedelta, exclude_reservation=None) -> bool:
    q = '''select 1 from reservations r where r.console_id in (select public.physical_console_ids(%s)) and r.status = any(%s) and r.starts_at <= %s
           and r.ends_at > %s
           and not (r.status='pending_payment' and r.hold_expires_at <= %s)'''
    n = timeutil.now()
    args: list = [console_id, list(OCCUPYING), n + within, n, n]
    if exclude_reservation:
        q += ' and r.id<>%s'
        args.append(exclude_reservation)
    return bool(conn.execute(q + ' limit 1', args).fetchone())


def keep_connected_for_next(conn, ref, console_id, exclude_reservation=None) -> bool:
    """Decide apenas se evita repouso; reserva futura não retém a conexão de Uso remoto."""
    st = get_settings(conn)
    if not st.get('keep_awake_for_next_enabled', True):
        return False
    minutes = keep_awake_minutes(ref)
    if st.get('prewake_enabled', True):
        minutes = max(minutes, int(st.get('prep_lead_minutes', 5) or 0))
    return _upcoming(conn, console_id, timedelta(minutes=minutes), exclude_reservation)


def should_standby(conn, ref, console_id, exclude_session=None, exclude_reservation=None) -> bool:
    """Hibernar só se os parâmetros pedirem, o console estiver livre e não houver reserva começando em breve."""
    st = get_settings(conn)
    if not st.get('console_standby_enabled', True) or not (ref.settings or {}).get('standby_after_session', True):
        return False
    if conn.execute("select 1 from console_diagnostic_runs where console_id in (select public.physical_console_ids(%s)) and status in ('running','cancelling') limit 1", (console_id,)).fetchone():
        return False
    if _busy(conn, console_id, exclude_session):
        return False
    if conn.execute("""select 1 from console_preparations p join reservations r on r.id=p.reservation_id
                       where p.console_id in (select public.physical_console_ids(%s)) and ((p.attempt_until > clock_timestamp()
                         and (r.id is distinct from %s::uuid or r.status in ('confirmed','active'))) or
                         ((p.status='pending' or (p.status='ready' and p.console_id<>%s))
                          and r.status='confirmed' and r.id is distinct from %s::uuid))
                       limit 1""", (console_id, exclude_reservation, console_id, exclude_reservation)).fetchone():
        return False                                    # alguém está sendo preparado neste console
    return not keep_connected_for_next(conn, ref, console_id, exclude_reservation)


def wake_for_reservation(reservation_id) -> None:
    """Compatibilidade com tarefas antigas: só o fluxo oficial prepara reservas confirmadas."""
    from . import preparation
    preparation.refresh_due(reservation_id)


def standby_if_idle(console_id, reservation_id=None) -> bool:
    """Reserva expirou/cancelada (console pode ter sido acordado à toa): hiberna se ninguém for usar."""
    with tx() as conn:
        ref = console_ref(conn, console_id)
        if ref.method in ('unconfigured', 'simulated'):
            return False
        # Não envia nem stop sem standby quando outro cadastro usa o hardware.
        if conn.execute("""select 1 from game_sessions where console_id in (select public.physical_console_ids(%s))
                           and console_id<>%s and status in ('ready','active')
                           union all select 1 from console_preparations p join reservations r on r.id=p.reservation_id
                           where p.console_id in (select public.physical_console_ids(%s)) and p.console_id<>%s
                           and (p.attempt_until>clock_timestamp() or (p.status in ('pending','ready')
                                and r.status in ('confirmed','active'))) limit 1""",
                        (console_id, console_id, console_id, console_id)).fetchone():
            return False
        standby = should_standby(conn, ref, console_id, None, reservation_id)
        if not standby and not reservation_id:
            return False  # sem escopo, não encerrar o trabalho de outra operação
        scoped_generation = None
        unleased_attempt = None
        if reservation_id and ref.settings.get('central_exclusion_enabled') is True:
            from . import operational_leases
            if operational_leases._ledger_exists(conn):
                candidates = operational_leases._preparation_candidates(
                    conn, console_id=console_id, reservation_id=reservation_id)
                if candidates:
                    scoped_generation = candidates[0]['generation']
        if reservation_id and scoped_generation is None:
            from . import operational_leases
            unleased_attempt = conn.execute('''select preparation_id,attempt from preparation_cleanup_receipts
                where reservation_id=%s and console_id=%s and generation is null and dispatch_agent_id is not null
                  and not_dispatched_at is null and unleased_confirmed_at is null order by attempt desc limit 1''',
                (reservation_id, console_id)).fetchone()
        table, record_id = ('reservations', reservation_id) if reservation_id else ('consoles', console_id)
        agent_audit.record(conn, 'agent.stop.requested', table, record_id,
                           console_id=console_id, reservation_id=reservation_id, once=bool(reservation_id))
    try:
        if scoped_generation is not None:
            return bool(operational_leases.cleanup_preparation(scoped_generation, str(reservation_id), standby=standby)
                        and standby)
        if unleased_attempt:
            return bool(operational_leases.cleanup_unleased_preparation(
                unleased_attempt['preparation_id'], unleased_attempt['attempt'], standby=standby) and standby)
        res = get_adapter(ref.method).stop_preparation(ref, str(reservation_id or ''), standby=standby)
        log.info('console %s ocioso: %s', console_id, res.message[:120])
        with tx() as conn:
            agent_audit.record(conn, 'agent.stop.finished' if res.ok else 'agent.stop.failed', table, record_id,
                               console_id=console_id, reservation_id=reservation_id, once=bool(reservation_id))
        return bool(standby and res.ok and (res.data is None or res.data.get('standby', True)))
    except AdapterError as e:
        with tx() as conn:
            agent_audit.record(conn, 'agent.stop.failed', table, record_id,
                               console_id=console_id, reservation_id=reservation_id, once=bool(reservation_id))
        log.warning('console %s: falha ao hibernar ocioso: %s', console_id, e.message)
        return False


def standby_after_cancel(console_id, reservation_id=None) -> None:
    try:
        if reservation_id is None:
            standby_if_idle(console_id)
        else:
            standby_if_idle(console_id, reservation_id)
    except Exception:
        log.exception('Falha ao verificar repouso após cancelamento no console %s', console_id)
