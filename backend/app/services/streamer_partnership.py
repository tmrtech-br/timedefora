"""Card 666: pausa, saída e encerramento da parceria do streamer.

Regras: só o superadministrador pausa e encerra; a pausa vale na hora e acaba sozinha em 30 dias; a saída comum leva
7 dias úteis, contados do que ocorrer por último entre o aviso no portal e o envio do e-mail. Comissões de vendas
anteriores não são tocadas. O histórico é somente-inserção.

`streamers.status` continua mandando no cupom: pausado recusa, encerrado vira `archived`.

Gancho do próximo pacote: o e-mail do aviso é criado fora daqui e ligado à saída por `attach_notice_email`. Sem ele a
saída fica aguardando e a parceria não se encerra sozinha.
"""
from __future__ import annotations

import logging
from datetime import date, datetime, timedelta

from ..core import timeutil
from ..core.db import all_, audit_event, insert, one, tx, update
from ..core.errors import conflict, forbidden, not_found, unprocessable
from ..core.permissions import is_allowed
from . import refund_receipts, streamer_link, streamers
from .streamer_review_deadline import BRASILIA

log = logging.getLogger(__name__)

NOTICE_BUSINESS_DAYS = 7
PAUSE_DAYS = 30
EXITING = ('exit_requested', 'exit_scheduled')
# Usado quando o painel antigo pausa ou reativa sem informar motivo.
PANEL_REASON = {'paused': 'Parceria pausada pela equipe. Fale com o suporte para saber o motivo.',
                'active': 'Parceria reativada pela equipe.'}


def require_owner_level(principal) -> None:
    """Pausar, encerrar, excluir com histórico e reter por fraude: superadministrador com MFA confirmado."""
    if (not principal.has('superadmin') or not is_allowed(principal.permissions, 'level:superadmin')
            or not principal.mfa_enabled or not principal.mfa_verified):
        raise forbidden('Somente superadministrador com MFA confirmado pode fazer esta ação.')


def business_deadline(start: datetime, days: int) -> date:
    """N-ésimo dia útil depois de `start` (data de Brasília), no calendário de dias úteis já usado nos estornos."""
    day = start.astimezone(BRASILIA).date()
    while days:
        day += timedelta(days=1)
        days -= refund_receipts._business_day(day)
    return day


def notice_date(portal_at: datetime | None, email_sent_at: datetime | None) -> date | None:
    """Último dia da parceria; sem os dois avisos ainda não há data."""
    if not portal_at or not email_sent_at:
        return None
    return business_deadline(max(portal_at, email_sent_at), NOTICE_BUSINESS_DAYS)


def exit_due(effective_date: date | None, now: datetime) -> bool:
    return effective_date is not None and now.astimezone(BRASILIA).date() > effective_date


def pause_limit(paused_at: datetime) -> datetime:
    return paused_at + timedelta(days=PAUSE_DAYS)


def _text(value: str | None, *, low: int, high: int, code: str, message: str) -> str:
    value = (value or '').strip()
    if not low <= len(value) <= high:
        raise unprocessable(code, message)
    return value


def _reason(value) -> str:
    return _text(value, low=5, high=300, code='reason_required',
                 message='Informe o motivo que o streamer vai ler, com 5 a 300 caracteres.')


def _key(value) -> str:
    return _text(value, low=8, high=128, code='idempotency_key_required',
                 message='Informe uma chave de idempotência válida.')


def _row(conn, streamer: dict) -> dict:
    """Linha de estado, criada na primeira transição. Chame com o cadastro já travado."""
    row = one(conn, 'select * from streamer_partnerships where streamer_id=%s for update', (streamer['id'],))
    if row:
        return row
    # Pausa antiga (sem linha) não ganha prazo: pode ter vindo de exclusão de conta e não volta sozinha.
    state = 'ended' if streamer['status'] == 'archived' else 'active'
    return one(conn, '''insert into streamer_partnerships(streamer_id, state, ended_at, updated_at)
        values (%s,%s,%s,%s) returning *''',
        (streamer['id'], state, timeutil.now() if state == 'ended' else None, timeutil.now()))


def _save(conn, row: dict, **changed) -> dict:
    changed['updated_at'] = timeutil.now()
    columns = ', '.join(f'{name}=%s' for name in changed)
    return one(conn, f'update streamer_partnerships set {columns} where streamer_id=%s returning *',
               (*changed.values(), row['streamer_id']))


_NO_EXIT = {'exit_origin': None, 'exit_requested_at': None, 'portal_notice_at': None,
            'email_delivery_id': None, 'email_sent_at': None, 'effective_date': None}
_NO_PAUSE = {'paused_at': None, 'pause_until': None}


def _event(conn, streamer_id, event: str, reason: str, *, role: str, actor=None, key: str | None = None,
           note: str | None = None, effective_date: date | None = None) -> None:
    row = insert(conn, 'streamer_partnership_events', {
        'streamer_id': streamer_id, 'event': event, 'actor_role': role, 'actor_user_id': actor,
        'public_reason': reason, 'effective_date': effective_date, 'idempotency_key': key,
        'occurred_at': timeutil.now()})
    if note and note.strip():
        conn.execute('insert into streamer_partnership_notes(event_id, note) values (%s,%s)',
                     (row['id'], note.strip()))
    audit_event(conn, f'streamer.partnership_{event}', 'streamers', streamer_id,
                details={'event_id': str(row['id']), 'by': role})


def _replayed(conn, streamer_id, key: str, events: tuple, actor) -> bool:
    previous = one(conn, '''select event, actor_user_id from streamer_partnership_events
        where streamer_id=%s and idempotency_key=%s''', (streamer_id, key))
    if not previous:
        return False
    if previous['event'] not in events or str(previous['actor_user_id']) != str(actor):
        raise conflict('idempotency_conflict', 'Esta chave de idempotência já foi utilizada com outros parâmetros.')
    return True


def state(conn, streamer_id, *, staff: bool = False) -> dict:
    """Estado e histórico. Sem `staff`, nada de anotação interna nem de quem da equipe agiu."""
    streamer = one(conn, 'select status from streamers where id=%s', (streamer_id,))
    if not streamer:
        raise not_found('Streamer não encontrado.')
    row = one(conn, 'select * from streamer_partnerships where streamer_id=%s', (streamer_id,))
    fallback = 'ended' if streamer['status'] == 'archived' else streamer['status']
    extra = ', e.actor_user_id, n.note' if staff else ''
    join = 'left join streamer_partnership_notes n on n.event_id=e.id' if staff else ''
    history = all_(conn, f'''select e.event, e.actor_role, e.public_reason reason, e.effective_date, e.occurred_at{extra}
        from streamer_partnership_events e {join} where e.streamer_id=%s order by e.occurred_at desc, e.id''',
                   (streamer_id,))
    current = row['state'] if row else fallback
    if current == 'active' and streamer['status'] == 'paused':
        current = 'paused'      # pausa sem prazo (anterior a este card ou por exclusão de conta)
    return {'state': current,
            'paused_at': row['paused_at'] if row else None,
            'pause_until': row['pause_until'] if row else None,
            'exit_origin': row['exit_origin'] if row else None,
            'exit_requested_at': row['exit_requested_at'] if row else None,
            'effective_date': row['effective_date'] if row else None,
            'can_cancel_exit': bool(row and row['state'] in EXITING and row['exit_origin'] == 'streamer'
                                    and not exit_due(row['effective_date'], timeutil.now())),
            'history': history}


def request_exit(conn, streamer_id, *, actor, reason: str | None, key: str) -> dict:
    """Pedido de saída do próprio streamer; vale também durante a pausa."""
    key = _key(key)
    reason = _reason(reason) if (reason or '').strip() else 'Saída pedida pelo streamer.'
    streamer = streamers._lock(conn, streamer_id)
    if _replayed(conn, streamer_id, key, ('exit_requested',), actor):
        return state(conn, streamer_id)
    row = _row(conn, streamer)
    if row['state'] == 'ended' or streamer['status'] == 'archived':
        raise conflict('partnership_ended', 'Esta parceria já foi encerrada.')
    if row['state'] in EXITING:
        raise conflict('exit_already_requested', 'Já existe uma saída em andamento.')
    now = timeutil.now()
    _save(conn, row, state='exit_requested', exit_origin='streamer', exit_requested_at=now, portal_notice_at=now)
    _event(conn, streamer_id, 'exit_requested', reason, role='streamer', actor=actor, key=key)
    return state(conn, streamer_id)


def cancel_exit(conn, streamer_id, *, actor, key: str) -> dict:
    """O streamer desiste do próprio pedido até o último dia, inclusive."""
    key = _key(key)
    streamer = streamers._lock(conn, streamer_id)
    if _replayed(conn, streamer_id, key, ('exit_cancelled',), actor):
        return state(conn, streamer_id)
    row = _row(conn, streamer)
    if row['state'] not in EXITING:
        raise conflict('no_exit_pending', 'Não há saída em andamento.')
    if row['exit_origin'] != 'streamer':
        raise conflict('exit_not_yours', 'O encerramento foi decidido pela plataforma. Fale com o suporte.')
    if exit_due(row['effective_date'], timeutil.now()):
        raise conflict('exit_already_due', 'O prazo para cancelar a saída já terminou.')
    _save(conn, row, state='paused' if row['paused_at'] else 'active', **_NO_EXIT)
    _event(conn, streamer_id, 'exit_cancelled', 'Pedido de saída cancelado pelo streamer.', role='streamer',
           actor=actor, key=key)
    return state(conn, streamer_id)


def pause(conn, streamer_id, *, actor, reason: str, note: str | None, key: str) -> dict:
    key, reason = _key(key), _reason(reason)
    streamer = streamers._lock(conn, streamer_id)
    if _replayed(conn, streamer_id, key, ('paused',), actor):
        return state(conn, streamer_id, staff=True)
    row = _row(conn, streamer)
    if row['state'] != 'active' or streamer['status'] != 'active':
        raise conflict('partnership_not_active', 'Somente uma parceria ativa, sem saída em andamento, pode ser pausada.')
    _record_pause(conn, row, reason, actor=actor, key=key, note=note)
    update(conn, 'streamers', streamer['id'], {'status': 'paused'})
    return state(conn, streamer_id, staff=True)


def _record_pause(conn, row: dict, reason: str, *, actor, key=None, note=None) -> None:
    now = timeutil.now()
    _save(conn, row, state='paused', paused_at=now, pause_until=pause_limit(now), ended_at=None)
    _event(conn, row['streamer_id'], 'paused', reason, role='superadmin', actor=actor, key=key, note=note)


def resume(conn, streamer_id, *, actor, reason: str, note: str | None, key: str) -> dict:
    key, reason = _key(key), _reason(reason)
    streamer = streamers._lock(conn, streamer_id)
    if _replayed(conn, streamer_id, key, ('resumed',), actor):
        return state(conn, streamer_id, staff=True)
    row = _row(conn, streamer)
    if row['state'] in EXITING or streamer['status'] != 'paused':
        raise conflict('partnership_not_paused', 'Somente uma parceria pausada, sem saída em andamento, pode voltar.')
    # Mesmas conferências de recebimento e de cupom da reativação pelo painel.
    streamers.edit(conn, streamer_id, {'status': 'active'}, None, False, include_owner_match=False,
                   record_status=False)
    _save(conn, row, state='active', **_NO_PAUSE)
    _event(conn, streamer_id, 'resumed', reason, role='superadmin', actor=actor, key=key, note=note)
    return state(conn, streamer_id, staff=True)


def sync_panel(conn, streamer: dict, status: str, actor) -> None:
    """Pausa ou reativação feita pelo cadastro do painel, que chama isto antes de gravar o novo status."""
    row = _row(conn, streamer)
    if row['state'] in EXITING:
        raise conflict('exit_pending', 'Há uma saída em andamento: o status não pode ser alterado pelo cadastro.')
    if status == 'paused':
        _record_pause(conn, row, PANEL_REASON['paused'], actor=actor)
        return
    event = 'reactivated' if row['state'] == 'ended' else 'resumed'
    _save(conn, row, state='active', ended_at=None, **_NO_PAUSE)
    _event(conn, streamer['id'], event, PANEL_REASON['active'], role='superadmin', actor=actor)


def terminate(conn, streamer_id, *, actor, reason: str, note: str | None, immediate: bool, key: str) -> dict:
    """Encerramento pela plataforma: com aviso de 7 dias úteis ou, caso a caso, na hora."""
    key, reason = _key(key), _reason(reason)
    streamer = streamers._lock(conn, streamer_id)
    if _replayed(conn, streamer_id, key, ('ended',) if immediate else ('termination_requested',), actor):
        return state(conn, streamer_id, staff=True)
    row = _row(conn, streamer)
    if row['state'] == 'ended' or streamer['status'] == 'archived':
        raise conflict('partnership_ended', 'Esta parceria já foi encerrada.')
    if immediate:
        _end(conn, row, reason, role='superadmin', actor=actor, key=key, note=note)
    else:
        if row['state'] in EXITING:
            raise conflict('exit_already_requested', 'Já existe uma saída em andamento.')
        now = timeutil.now()
        _save(conn, row, state='exit_requested', exit_origin='platform', exit_requested_at=now, portal_notice_at=now)
        _event(conn, streamer_id, 'termination_requested', reason, role='superadmin', actor=actor, key=key, note=note)
    return state(conn, streamer_id, staff=True)


def record_archive(conn, streamer: dict, reason: str, actor) -> None:
    """Arquivamento pela exclusão do cadastro no painel: encerramento imediato."""
    row = _row(conn, streamer)
    if row['state'] == 'ended':
        return
    reason = reason.strip()[:300]
    _save(conn, row, state='ended', ended_at=timeutil.now(), **_NO_EXIT, **_NO_PAUSE)
    _event(conn, streamer['id'], 'ended', reason if len(reason) >= 5 else 'Parceria encerrada pela equipe.',
           role='superadmin', actor=actor)


def _end(conn, row: dict, reason: str, *, role: str, actor=None, key=None, note=None) -> None:
    sid = row['streamer_id']
    conn.execute('update coupons set active=false where streamer_id=%s', (sid,))
    update(conn, 'streamers', sid, {'status': 'archived'})
    streamer_link.invalidate_invites(conn, sid)
    _save(conn, row, state='ended', ended_at=timeutil.now(), **_NO_EXIT, **_NO_PAUSE)
    _event(conn, sid, 'ended', reason, role=role, actor=actor, key=key, note=note,
           effective_date=row['effective_date'])


def attach_notice_email(conn, streamer_id, delivery_id) -> None:
    """Liga o e-mail do aviso à saída pendente. Chamar de novo com o reenvio recalcula a data."""
    streamers._lock(conn, streamer_id)
    row = one(conn, 'select * from streamer_partnerships where streamer_id=%s for update', (streamer_id,))
    if not row or row['state'] not in EXITING:
        raise conflict('no_exit_pending', 'Não há saída em andamento.')
    if str(row['email_delivery_id']) == str(delivery_id):
        return
    if row['email_sent_at']:
        raise conflict('notice_already_sent', 'O e-mail deste aviso já foi enviado.')
    _save(conn, row, email_delivery_id=delivery_id)


def _count_notice(conn, streamer: dict, row: dict) -> dict:
    """E-mail enviado: fixa a data. No encerramento decidido a partir da pausa, o cupom volta a valer no aviso."""
    if row['state'] != 'exit_requested' or not row['email_delivery_id']:
        return row
    sent = one(conn, "select sent_at from notification_deliveries where id=%s and status='sent'",
               (row['email_delivery_id'],))
    due = notice_date(row['portal_notice_at'], sent['sent_at'] if sent else None)
    if not due:
        return row
    changed = {'state': 'exit_scheduled', 'email_sent_at': sent['sent_at'], 'effective_date': due}
    if row['exit_origin'] == 'platform' and row['paused_at']:
        update(conn, 'streamers', streamer['id'], {'status': 'active'})
        changed.update(_NO_PAUSE)
    row = _save(conn, row, **changed)
    _event(conn, streamer['id'], 'notice_scheduled', 'Aviso entregue: a data de encerramento foi definida.',
           role='system', effective_date=due)
    return row


def _expire_pause(conn, streamer: dict, row: dict) -> dict:
    if not row['pause_until'] or timeutil.now() < row['pause_until']:
        return row
    # Conta excluída durante a pausa: o cadastro continua pausado (LGPD), só a pausa com prazo acaba.
    released = one(conn, """select 1 from audit_logs where action='streamer.account_released' and record_id=%s
        and created_at>=%s limit 1""", (str(streamer['id']), row['paused_at']))
    row = _save(conn, row, state='active' if row['state'] == 'paused' else row['state'], **_NO_PAUSE)
    if not released and streamer['status'] == 'paused':
        update(conn, 'streamers', streamer['id'], {'status': 'active'})
        _event(conn, streamer['id'], 'pause_expired', 'A pausa chegou ao limite de 30 dias e a parceria voltou.',
               role='system')
    return row


def process(conn, streamer_id) -> None:
    """Passos automáticos de um cadastro. Idempotente: relê tudo depois de travar."""
    streamer = streamers._lock(conn, streamer_id)
    row = one(conn, 'select * from streamer_partnerships where streamer_id=%s for update', (streamer_id,))
    if not row or row['state'] == 'ended':
        return
    if streamer['status'] == 'archived':
        _save(conn, row, state='ended', ended_at=timeutil.now(), **_NO_EXIT, **_NO_PAUSE)
        return
    row = _count_notice(conn, streamer, row)
    streamer = one(conn, 'select * from streamers where id=%s', (streamer_id,))
    row = _expire_pause(conn, streamer, row)
    if row['state'] == 'exit_scheduled' and exit_due(row['effective_date'], timeutil.now()):
        _end(conn, row, 'Fim do prazo de aviso: parceria encerrada.', role='system')


def run(limit: int = 100) -> int:
    with tx() as conn:
        ids = [r['streamer_id'] for r in all_(conn, '''select p.streamer_id from streamer_partnerships p
            where p.state<>'ended' and (p.pause_until<=%(now)s
                or (p.state='exit_scheduled' and p.effective_date<%(today)s)
                or (p.state='exit_requested' and exists (select 1 from notification_deliveries d
                    where d.id=p.email_delivery_id and d.status='sent')))
            order by p.updated_at, p.streamer_id limit %(limit)s''',
            {'now': timeutil.now(), 'today': timeutil.now().astimezone(BRASILIA).date(), 'limit': limit})]
    done = 0
    for streamer_id in ids:
        try:
            with tx() as conn:
                process(conn, streamer_id)
            done += 1
        except Exception as exc:
            log.warning('Falha ao processar a parceria %s (%s)', streamer_id, type(exc).__name__)
    return done
