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
from ..core.errors import AppError, conflict, not_found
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
    root_id = _root(conn, r)['id']
    conn.execute('select id from reservations where id=%s for update', (root_id,)).fetchone()
    reservation_ids = [r['id'], root_id]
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
    amount = (paid - refunded if r.get('multiplayer_resolution_required') else
              math.ceil(paid * minutes / root_minutes) - refunded if root_minutes else 0)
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
    blocked = preparation_cleanup_pending(conn, r)
    slots = scheduling.recovery_queue_slots(conn, minutes) if minutes and not blocked and r.get('player_count', 1) != 2 else []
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
    retry = conn.execute("""select ob.id, ob.amount_due_cents - coalesce((select sum(done.amount_cents)
        from refunds done where done.obligation_id=ob.id and done.status='completed'),0) remaining
        from refund_obligations ob where ob.payment_id=%s and ob.reservation_id=%s and ob.incident_id is null
        and exists (select 1 from refunds rf where rf.obligation_id=ob.id and rf.status='failed')
        and not exists (select 1 from refunds rf where rf.obligation_id=ob.id and rf.status in ('requested','processing'))
        and not exists (select 1 from refund_obligation_resolutions rs where rs.obligation_id=ob.id)
        and ob.amount_due_cents > coalesce((select sum(done.amount_cents) from refunds done
            where done.obligation_id=ob.id and done.status='completed'), 0)
        order by ob.id limit 2""", (el['payment_id'], r['id'])).fetchall() if el['payment_id'] else []
    retry = [x for x in retry if x['remaining'] > 0]
    if retry:
        same, other, suggestions = None, [], []
    amount = min(el['refund_cents'], retry[0]['remaining']) if len(retry) == 1 else el['refund_cents']
    return {'minutes': minutes, 'refund_cents': amount,
            'retry_obligation_id': str(retry[0]['id']) if len(retry) == 1 else None,
            'same_game': same, 'other_games': other, 'suggestions': suggestions,
            'preparation_cleanup_pending': blocked}


def preparation_cleanup_pending(conn, r: dict) -> bool:
    # A reserva permanece bloqueada quando falta prova de qualquer tentativa.
    # A trava da reserva também serializa esta decisão com a admissão de preparo.
    pending_cleanup = conn.execute('''select 1 from console_preparations p
        left join preparation_cleanup_cutovers cut on cut.preparation_id=p.id
        where p.reservation_id=%s and p.attempts>0
          and not (p.status='ready' and exists (
              select 1 from game_sessions s where s.reservation_id=p.reservation_id)) and (
          (cut.is_legacy is true and %s not in ('completed','cancelled','expired','refunded','no_show')
           and not exists (select 1 from preparation_legacy_resolutions lr
              where lr.preparation_id=p.id and lr.reservation_id=p.reservation_id and lr.console_id=p.console_id))
          or (select count(*) from preparation_cleanup_receipts c
             where c.preparation_id=p.id and c.reservation_id=p.reservation_id
               and c.console_id=p.console_id and c.attempt between coalesce(cut.required_from,1) and p.attempts
               and (c.confirmed_at is not null or c.not_dispatched_at is not null or c.unleased_confirmed_at is not null
                    or exists (select 1 from preparation_unleased_resolutions ur
                        where ur.preparation_id=c.preparation_id and ur.attempt=c.attempt
                          and ur.reservation_id=c.reservation_id and ur.console_id=c.console_id)))
                 <> greatest(0, p.attempts-coalesce(cut.required_from,1)+1))
        limit 1''', (r['id'], r['status'])).fetchone()
    return bool(pending_cleanup)


def require_preparation_cleanup(conn, r: dict) -> None:
    if preparation_cleanup_pending(conn, r):
        raise conflict('preparation_cleanup_pending',
            'A limpeza do preparo ainda não foi confirmada. Aguarde ou procure o suporte.')


def resolve_legacy_preparation(conn, r: dict, reason: str, actor_user_id: str) -> None:
    """Registra decisão humana para legado; nunca libera concessão ou prova nova."""
    p = conn.execute('''select p.*,coalesce(cut.required_from,1) cleanup_required_from,
        coalesce(cut.is_legacy,false) cleanup_is_legacy
        from console_preparations p left join preparation_cleanup_cutovers cut on cut.preparation_id=p.id
        where p.reservation_id=%s for update of p''',
                     (r['id'],)).fetchone()
    if not p or not p['cleanup_is_legacy']:
        raise conflict('legacy_resolution_unavailable', 'Não há preparo legado pendente para resolver.')
    conn.execute('select pg_advisory_xact_lock(680205)')
    outstanding = conn.execute('''select 1 where
        (select count(*) from preparation_cleanup_receipts c
         where c.preparation_id=%s and c.reservation_id=%s and c.console_id=%s
           and c.attempt between %s and %s
           and (c.confirmed_at is not null or c.not_dispatched_at is not null or c.unleased_confirmed_at is not null
                or exists (select 1 from preparation_unleased_resolutions ur
                    where ur.preparation_id=c.preparation_id and ur.attempt=c.attempt
                      and ur.reservation_id=c.reservation_id and ur.console_id=c.console_id))) <> %s''',
        (p['id'], r['id'], p['console_id'], p['cleanup_required_from'], p['attempts'],
         max(0, p['attempts'] - p['cleanup_required_from'] + 1))).fetchone()
    occupied = conn.execute('''select 1 from operational_leases where released_at is null
        and console_id in (select public.physical_console_ids(%s))
        union all select 1 from game_sessions where status in ('ready','active')
          and console_id in (select public.physical_console_ids(%s))
        union all select 1 from console_preparations where id=%s and attempt_until>clock_timestamp() limit 1''',
        (p['console_id'], p['console_id'], p['id'])).fetchone()
    if outstanding or occupied:
        raise conflict('preparation_cleanup_pending', 'Ainda há limpeza ou concessão pendente. Procure o suporte técnico.')
    conn.execute('''insert into preparation_legacy_resolutions
        (preparation_id,reservation_id,console_id,reason,actor_user_id) values (%s,%s,%s,%s,%s)
        on conflict (preparation_id) do nothing''', (p['id'], r['id'], p['console_id'], reason, actor_user_id))
    audit_event(conn, 'admin.preparation_legacy_cleanup_resolved', 'console_preparations', p['id'],
                reason=reason, details={'reservation_id': str(r['id']), 'console_id': str(p['console_id'])})


def resolve_unleased_preparation(conn, r: dict, reason: str, actor_user_id: str) -> None:
    """Decisão explícita do suporte, sem transformar a decisão em recibo do agente."""
    p = conn.execute('select * from console_preparations where reservation_id=%s for update',
                     (r['id'],)).fetchone()
    if not p:
        raise conflict('manual_resolution_unavailable', 'Não há preparo pendente para resolver.')
    conn.execute('select pg_advisory_xact_lock(680205)')
    busy = conn.execute('''select 1 from console_preparations where id=%s and attempt_until>clock_timestamp()
        union all select 1 from operational_leases where released_at is null
          and console_id in (select public.physical_console_ids(%s))
        union all select 1 from game_sessions where status in ('ready','active')
          and console_id in (select public.physical_console_ids(%s)) limit 1''',
        (p['id'], p['console_id'], p['console_id'])).fetchone()
    if busy:
        raise conflict('preparation_cleanup_pending', 'Ainda há operação ativa; aguarde o encerramento.')
    pending = conn.execute('''select c.attempt from preparation_cleanup_receipts c
        where c.preparation_id=%s and c.reservation_id=%s and c.console_id=%s and c.generation is null
          and c.not_dispatched_at is null and c.unleased_confirmed_at is null
          and not exists (select 1 from preparation_unleased_resolutions ur
              where ur.preparation_id=c.preparation_id and ur.attempt=c.attempt) for update''',
        (p['id'], r['id'], p['console_id'])).fetchall()
    if not pending:
        raise conflict('manual_resolution_unavailable', 'Não há tentativa sem concessão pendente.')
    for item in pending:
        conn.execute('''insert into preparation_unleased_resolutions
            (preparation_id,reservation_id,console_id,attempt,reason,actor_user_id)
            values (%s,%s,%s,%s,%s,%s)''',
            (p['id'], r['id'], p['console_id'], item['attempt'], reason, actor_user_id))
        audit_event(conn, 'admin.preparation_unleased_cleanup_resolved', 'console_preparations', p['id'],
                    reason=reason, details={'reservation_id': str(r['id']), 'console_id': str(p['console_id']),
                                            'attempt': item['attempt']})


def reschedule(conn, user, r: dict, game_id=None, console_id=None, expected_starts_at=None, stripe_tokens=None) -> dict:
    from . import maintenance
    from . import owner_terms

    owner_terms.lock(conn)
    maintenance.require_booking_open(conn)
    from . import refund_obligations
    if refund_obligations.chain_blocked(conn, r['id'], include_original=True):
        raise conflict('replacement_under_review', 'Sua reserva está em análise. Fale com o suporte.')
    r = lock_reservation(conn, r)
    if r.get('player_count', 1) == 2:
        raise conflict('multiplayer_reschedule_unavailable', 'Remarcação multiplayer ainda não está disponível. Solicite o estorno integral.')
    require_preparation_cleanup(conn, r)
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
    from . import stripe_readiness
    tokens = stripe_tokens or {}
    slots = [slot for slot in slots if stripe_readiness.booking_ready(conn,
             (owner := conn.execute('select owner_user_id from consoles where id=%s', (slot.console_id,)).fetchone())['owner_user_id'],
             tokens.get(str(owner['owner_user_id'])))]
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


def refund(conn, user, r: dict, *, obligation_id=None) -> dict:
    r = lock_reservation(conn, r)
    el = eligibility(conn, r)
    if not el or not el['payment_id'] or el['refund_cents'] <= 0:
        raise conflict('not_refundable', 'Não há valor a estornar para esta reserva.')
    amount = el['refund_cents']
    if obligation_id:
        choices = options(conn, r)
        if str(choices['retry_obligation_id']) != str(obligation_id):
            raise conflict('refund_obligation_invalid', 'Não foi possível vincular o reembolso.')
        amount = choices['refund_cents']
    rf = payments.create_refund(conn, el['payment_id'], amount,
        'Falha da plataforma: estorno escolhido pelo cliente.', user.user_id,
        claimant_id=r['id'] if r.get('rescheduled_from') else None, obligation_id=obligation_id)
    conn.execute("update reservations set resolution_notes=%s where id=%s",
                 (f"Estorno de {timeutil.money(amount)} solicitado.", r['id']))
    return rf


def refund_multiplayer_failure(conn, r: dict) -> dict | None:
    """Solicita uma vez o saldo de recuperação após falha da plataforma no segundo assento."""
    original = r
    try:
        with conn.transaction():
            r = lock_reservation(conn, r)
            if not r or r.get('player_count', 1) != 2:
                return None
            if (r.get('status') == 'needs_resolution' and r.get('total_cents') == 0
                    and r.get('coupon_id') is not None and not r.get('rescheduled_from')
                    and not conn.execute('select 1 from payments where reservation_id=%s and amount_cents>0 limit 1',
                                         (r['id'],)).fetchone()
                    and not conn.execute('select 1 from game_sessions where reservation_id=%s limit 1',
                                         (r['id'],)).fetchone()):
                from . import preparation
                reason = 'O segundo controle não pôde ser preparado; nada foi cobrado. Atendimento manual necessário.'
                scheduling.release_reservation(conn, r, 'cancelled', reason)
                notifications.notify(conn, str(r['user_id']), 'multiplayer_free_cancelled', {'codigo': r['code']},
                                     dedupe=f"multiplayer-free-cancelled:{r['id']}", link='/sessoes')
                preparation.notify_staff(conn, 'staff_incident', {
                    'incidente': 'Reserva multiplayer gratuita não atendida',
                    'detalhe': f"Reserva {r['code']}: nada cobrado; tratamento manual pendente."},
                    dedupe=f"multiplayer-free-resolution:{r['id']}", link='/admin/reservas')
                audit_event(conn, 'reservation.multiplayer_resolution', 'reservations', r['id'],
                            details={'outcome': 'free_cancelled_manual'})
                return {'status': 'free_cancelled'}
            if r.get('multiplayer_resolution_required'):
                return None
            el = eligibility(conn, r)
            if not el or not el['payment_id'] or el['refund_cents'] <= 0:
                return None
            conn.execute('update reservations set resolution_notes=%s where id=%s',
                         (f"Estorno de {timeutil.money(el['refund_cents'])} solicitado automaticamente.", r['id']))
            return payments.create_refund(conn, el['payment_id'], el['refund_cents'],
                                          'Falha da plataforma no multiplayer: estorno automático.', None)
    except AppError as error:
        if error.status >= 500:
            raise
        import logging
        from . import preparation
        logging.getLogger(__name__).exception('Falha ao pedir estorno multiplayer automático.')
        preparation.notify_staff(conn, 'staff_incident', {
            'incidente': 'Estorno automático não saiu',
            'detalhe': f"Reserva {original.get('code', original['id'])}: verificar estorno multiplayer manual."},
            dedupe=f"multiplayer-refund:{original['id']}", link='/admin/reservas')
        return None
