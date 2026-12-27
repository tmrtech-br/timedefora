"""Recuperação de reservas afetadas por falha da PLATAFORMA (console não ficou pronto, queda durante a sessão).

O cliente escolhe: remarcar (próximo horário livre do mesmo jogo) ou estorno.
- Remarcar não cobra nada: a nova reserva já nasce confirmada com o valor pago como crédito (total 0) e aponta para a
  original (rescheduled_from), que guarda o pagamento.
- Falha no meio da sessão: o crédito são os minutos NÃO usados (arredondado para cima a favor do cliente).
- Estorno: Pix integral (ou proporcional aos minutos não usados), pelo provedor.
"""
from __future__ import annotations

import math
from datetime import timedelta
import psycopg

from ..core import timeutil
from ..core.db import audit_event, insert
from ..core.errors import conflict, not_found
from . import notifications, payments, scheduling, streamer_commissions
from .settings_store import get_settings

MAX_RECOVERY_OPTIONS = 12
MAX_OPTIONS_PER_GAME = 2


def _root(conn, r: dict) -> dict:
    """Reserva original (a que tem o pagamento) seguindo remarcações anteriores."""
    seen = set()
    while r.get('rescheduled_from') and r['id'] not in seen:
        seen.add(r['id'])
        r = conn.execute('select * from reservations where id=%s', (r['rescheduled_from'],)).fetchone()
    return r


def _paid(conn, r: dict) -> dict | None:
    root = _root(conn, r)
    return conn.execute("select * from payments where reservation_id=%s and status='approved' and not is_duplicate order by approved_at desc limit 1",
                        (root['id'],)).fetchone()


def lock_reservation(conn, r: dict) -> dict:
    """Trava reserva e raiz antes dos pagamentos, na ordem financeira canônica."""
    reservation_ids = [r['id'], _root(conn, r)['id']]
    reservations = conn.execute(
        'select * from reservations where id=any(%s) order by id for update', (reservation_ids,),
    ).fetchall()
    current = next((row for row in reservations if row['id'] == r['id']), None)
    if current is not None:
        conn.execute(
            'select id from payments where reservation_id=any(%s) order by id for update', (reservation_ids,),
        ).fetchall()
    return current


def eligibility(conn, r: dict) -> dict | None:
    """Minutos e valor a recuperar, ou None se a reserva não foi afetada por falha da plataforma."""
    if (r.get('resolution_notes') or '').startswith('Remarcada'):
        return None                                      # recuperação já escolhida (uma vez por reserva)
    if r['status'] == 'needs_resolution':
        used = 0
    else:
        s = conn.execute("select * from game_sessions where reservation_id=%s and status in ('ended','expired') and (end_reason='failure' or uncredited_seconds>0)",
                         (r['id'],)).fetchone()
        if not s or r['status'] not in ('completed',):
            return None
        used = int(s['seconds_used'] or 0)
    minutes = (min(r['minutes'], math.ceil(s['uncredited_seconds'] / 60))
               if r['status'] != 'needs_resolution' and s['end_reason'] != 'failure'
               else max(0, r['minutes'] - math.floor(used / 60)))   # minuto começado e interrompido volta para o cliente
    if r['status'] != 'needs_resolution':
        # O bônus contratual pode fazer seconds_used alcançar os minutos pagos,
        # mas não apaga o direito de quedas que já ficaram sem compensação.
        minutes = min(r['minutes'], max(minutes, math.ceil(s['uncredited_seconds'] / 60)))
    if minutes < 1:
        return None
    pay = _paid(conn, r)
    if not pay and conn.execute("select 1 from payments where reservation_id=%s and status in ('refunded','charged_back') "
                                "and not is_duplicate limit 1", (_root(conn, r)['id'],)).fetchone():
        return None                                      # valor já devolvido: nada a remarcar nem estornar
    paid = pay['amount_cents'] if pay else 0
    refunded = conn.execute("select coalesce(sum(amount_cents),0) s from refunds where payment_id=%s and status in "
                            "('requested','processing','completed')", (pay['id'],)).fetchone()['s'] if pay else 0
    root_minutes = _root(conn, r)['minutes']
    amount = math.ceil(paid * minutes / root_minutes) - refunded if root_minutes else 0
    # Estornos comprometidos abatem o direito pelos minutos não usados, inclusive os administrativos.
    if refunded:
        minutes = 0
        if amount <= 0:
            return None
    return {'minutes': minutes, 'refund_cents': max(0, amount), 'payment_id': str(pay['id']) if pay else None}


def options(conn, r: dict) -> dict:
    el = eligibility(conn, r)
    if not el:
        raise conflict('not_recoverable', 'Esta reserva não tem remarcação ou estorno disponível.')
    minutes = el['minutes']
    slots = scheduling.recovery_queue_slots(conn, minutes) if minutes else []
    slots = [(game, slot) for game, slot in slots if str(game['game_id']) == str(r['game_id'])]
    slots.sort(key=lambda pair: (pair[1].start, pair[1].console_code, pair[0]['title']))
    selected, counts = [], {}
    for game, slot in slots:
        key = str(game['game_id'])
        if counts.get(key, 0) >= MAX_OPTIONS_PER_GAME:
            continue
        selected.append((game, slot))
        counts[key] = counts.get(key, 0) + 1
        if len(selected) == MAX_RECOVERY_OPTIONS:
            break
    suggestions = [{'game_id': str(g['game_id']), 'title': g['title'], 'slug': g['slug'], 'cover_url': g['cover_url'],
                    'starts_at': slot.start.isoformat(), 'console': slot.console_name, 'console_id': slot.console_id}
                   for g, slot in selected]
    same = next((o for o in suggestions if o['game_id'] == str(r['game_id'])), None)
    other = [o for o in suggestions if o['game_id'] != str(r['game_id'])]
    return {'minutes': minutes, 'refund_cents': el['refund_cents'],
            'same_game': same, 'other_games': other, 'suggestions': suggestions}


def reschedule(conn, user, r: dict, game_id=None, console_id=None, expected_starts_at=None) -> dict:
    from . import maintenance
    from . import owner_terms

    owner_terms.lock(conn)
    maintenance.require_booking_open(conn)
    r = lock_reservation(conn, r)
    # A reserva permanece bloqueada quando falta prova de qualquer tentativa.
    # A trava da reserva também serializa esta decisão com a admissão de preparo.
    pending_cleanup = conn.execute('''select 1 from console_preparations p
        where p.reservation_id=%s and p.attempts>0
          and not (p.status='ready' and exists (
              select 1 from game_sessions s where s.reservation_id=p.reservation_id)) and (
          (select count(*) from preparation_cleanup_receipts c
             where c.preparation_id=p.id and c.reservation_id=p.reservation_id
               and c.console_id=p.console_id and c.attempt between 1 and p.attempts
               and c.confirmed_at is not null) <> p.attempts)
        limit 1''', (r['id'],)).fetchone()
    if pending_cleanup:
        raise conflict('preparation_cleanup_pending',
            'A limpeza do preparo ainda não foi confirmada. Aguarde ou procure o suporte.')
    el = eligibility(conn, r)
    if not el or el['minutes'] <= 0:
        raise conflict('not_recoverable', 'Esta reserva não tem remarcação disponível.')
    if game_id is not None and str(game_id) != str(r['game_id']):
        raise conflict('recovery_game_mismatch', 'A remarcação deve manter o jogo da reserva original.')
    game_id = r['game_id']
    game = conn.execute("select * from games where id=%s and status='published' and deleted_at is null", (game_id,)).fetchone()
    if not game:
        if console_id is not None or expected_starts_at is not None:
            raise conflict('recovery_slot_changed', 'Esta vaga mudou. Confira as sugestões atualizadas e escolha novamente.')
        raise not_found('Jogo indisponível.')
    payments.require_real_credit(conn, _paid(conn, r))
    st = get_settings(conn)
    scheduling.expire_stale_holds(conn)
    slots = scheduling.find_slots(conn, game['id'], el['minutes'], 'queue', console_id=console_id, lock=True)
    if expected_starts_at is not None:
        slots = [slot for slot in slots if slot.start <= expected_starts_at]
    s = next((slot for slot in slots if scheduling.runtime_slot_available(
        conn, slot.console_id, slot.start, slot.blocked_until)), None)
    if s is None:
        if console_id is not None or expected_starts_at is not None:
            raise conflict('recovery_slot_changed', 'Esta vaga mudou. Confira as sugestões atualizadas e escolha novamente.')
        raise conflict('no_availability', 'Não há horário livre agora para esta duração. Escolha o estorno.')
    inventory = conn.execute('select owner_user_id from consoles where id=%s', (s.console_id,)).fetchone()
    n = timeutil.now()
    owner_terms.require_sale_acceptance(conn, inventory['owner_user_id'])
    try:
        with conn.transaction():
            new = insert(conn, 'reservations', {
                'code': scheduling._code(), 'user_id': r['user_id'], 'game_id': game['id'], 'console_id': s.console_id,
                'assignment_id': s.assignment_id, 'owner_user_id': inventory['owner_user_id'],
                'owner_share_bps': st['owner_share_bps'] if inventory['owner_user_id'] else None,
                'mode': 'queue', 'minutes': el['minutes'], 'setup_minutes': int(st['setup_minutes']),
                'starts_at': s.start, 'ends_at': s.end, 'blocked_until': s.blocked_until,
                'status': 'confirmed', 'confirmed_at': n, 'price_cents': el['refund_cents'], 'discount_cents': el['refund_cents'],
                'total_cents': 0, 'rescheduled_from': r['id']})
    except psycopg.errors.CheckViolation as error:
        if error.diag.constraint_name == 'owner_terms_v21_acceptance':
            raise conflict('owner_terms_required', 'Proprietário com aceite pendente. Escolha outro console.')
        raise
    conn.execute("""update reservations set status=case when status='needs_resolution' then 'cancelled' else status end,
                    resolution_notes=%s where id=%s""", (f"Remarcada para {new['code']} (sem custo).", r['id']))
    streamer_commissions.refresh(conn, new['id'])          # card 499: a comissão espera a sessão remarcada
    scheduling.recompute_queue(conn, s.console_id)
    audit_event(conn, 'reservation.rescheduled', 'reservations', r['id'], details={'new': str(new['id']), 'minutes': el['minutes']})
    notifications.notify(conn, str(r['user_id']), 'queue_changed',
                         {'jogo': game['title'], 'inicio_previsto': timeutil.fmt_time(s.start),
                          'mensagem': f"Reserva remarcada sem custo: {new['code']} ({el['minutes']} min)."},
                         dedupe=f"rescheduled:{new['id']}", link=f"/sessoes/{new['id']}")
    return new


def refund(conn, user, r: dict) -> dict:
    r = lock_reservation(conn, r)
    el = eligibility(conn, r)
    if not el or not el['payment_id'] or el['refund_cents'] <= 0:
        raise conflict('not_refundable', 'Não há valor a estornar para esta reserva.')
    rf = payments.create_refund(conn, el['payment_id'], el['refund_cents'],
                                'Falha da plataforma: estorno escolhido pelo cliente.', user.user_id)
    conn.execute("update reservations set resolution_notes=%s where id=%s",
                 (f"Estorno de {timeutil.money(el['refund_cents'])} solicitado.", r['id']))
    return rf
