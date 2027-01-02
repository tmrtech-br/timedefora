"""Card 499: cadastro de streamers, visão financeira e repasse manual por Pix."""
from __future__ import annotations

import json
import logging
from datetime import timedelta

import psycopg

from ..core import security, timeutil
from ..core.db import all_, audit_event, insert, one, update
from ..core.errors import AppError, conflict, forbidden, not_found, unprocessable
from . import notifications, owner_payouts, payout_deadline, payout_discounts, scheduling, streamer_link
from .settings_store import get_settings
from .streamer_commissions import PAYABLE

log = logging.getLogger(__name__)

# Página que o streamer abre para receber (qualquer usuário logado). Passa a /streamer quando o portal existir.
STREAMER_PAGE = '/recebimentos'

_REFUND_IN_FLIGHT = '''exists (select 1 from refunds rf join payments p on p.id=rf.payment_id
    where p.reservation_id=st.reservation_id and not p.is_duplicate and rf.status in ('requested','processing'))'''


# Prazo único do streamer, no Pix e no Stripe: 24 h desde o fim da sessão e prazo parametrizado desde a aprovação do pagamento.
_RECENT_PAYMENT = f"""exists (select 1 from payments p
    where p.reservation_id=st.reservation_id and not p.is_duplicate
    and p.status in ('approved','refunded','charged_back') and (
    p.approved_at is null or p.approved_at + {payout_deadline.DAYS_SQL} * interval '1 day' > %(approved)s))"""
_MISSING_APPROVAL = """exists (select 1 from payments p
    where p.reservation_id=st.reservation_id and not p.is_duplicate
      and p.status in ('approved','refunded','charged_back') and p.approved_at is null)"""
_PAID_AT = """(select max(p.approved_at) from payments p
    where p.reservation_id=st.reservation_id and not p.is_duplicate
    and p.status in ('approved','refunded','charged_back'))"""
_MATURE = f's.ended_at <= %(cutoff)s and not {_RECENT_PAYMENT}'


def _available_sql(payable: str) -> str:
    """Comissão que já pode ser paga. Parâmetros: os de `_deadlines`."""
    return f"""st.status='eligible' and st.amount_cents>0 and {_MATURE}
        and {payable} and not {_REFUND_IN_FLIGHT}"""


_AVAILABLE = _available_sql(PAYABLE)     # só dinheiro real


def _payable() -> str:
    return owner_payouts.with_test_payable(PAYABLE, 'st.streamer_id')


def _available() -> str:
    """O que `pay` quita: o real e, só no ambiente de teste, as comissões de teste do streamer liberado."""
    return _available_sql(_payable())


def _deadlines(conn) -> dict:
    now = timeutil.now()
    return {'cutoff': now - owner_payouts.PAYOUT_DELAY, 'approved': now}


def _check_commission(conn, bps: int) -> None:
    limit = 10000 - int(get_settings(conn)['owner_share_bps'])
    if bps > limit:
        raise unprocessable('invalid_commission', 'A comissão não pode passar da parte da plataforma '
                            f'(máximo de {limit / 100:g}%).')


def _name_free(conn, name: str, ignore=None) -> None:
    if one(conn, 'select 1 from streamers where lower(btrim(name))=lower(%s) and (%s::uuid is null or id<>%s)',
           (name, ignore, ignore)):
        raise conflict('name_taken', 'Já existe um streamer com este nome.')


def _check_owner(conn, user_id) -> None:
    if user_id and not one(conn, "select 1 from users where id=%s and deleted_at is null and status<>'deleted'",
                           (user_id,)):
        raise unprocessable('invalid_owner_account', 'Conta de proprietário não encontrada.')


def owner_accounts(conn) -> list[dict]:
    """Contas que têm console ou chave de repasse: as únicas que podem ser o "próprio" proprietário."""
    return all_(conn, """select u.id, u.username, u.email from users u
        where u.deleted_at is null and u.status<>'deleted'
          and (exists (select 1 from consoles c where c.owner_user_id=u.id)
               or exists (select 1 from owner_payout_destinations d where d.user_id=u.id))
        order by lower(u.username), u.id limit 1000""")


def _pix_of(token: str | None) -> str | None:
    return json.loads(security.decrypt(token)).get('pix_key') if token else None


def _pix_of_valid(token: str | None) -> bool:
    from ..routers.owner import _pix_key_ok
    return bool(_pix_key_ok(_safe_pix_of(token, context='retained')))


def _safe_pix_of(token: str | None, *, context: str) -> str | None:
    """Descriptografa destino Pix sem derrubar a requisição nem vazar dados/PII em caso de registro ilegível."""
    if not token:
        return None
    try:
        payload = json.loads(security.decrypt(token))
    except Exception:
        log.warning('Ignorando destino Pix ilegivel ao verificar coincidencia (%s).', context)
        return None
    key = payload.get('pix_key') if isinstance(payload, dict) else None
    return key if isinstance(key, str) and key else None


def same_as_owner_pix(conn, user_id, streamer_destination) -> bool | None:
    """Compara apenas os destinos da conta autenticada, sem retornar as chaves."""
    import hmac
    from ..routers.owner import _pix_key_ok

    row = conn.execute("select destination_enc from owner_payout_destinations where user_id=%s and kind='pix'",
                       (user_id,)).fetchone()
    if not row:
        return None
    streamer_key = _safe_pix_of(streamer_destination, context='self')
    owner_key = _safe_pix_of(row['destination_enc'], context='self')
    streamer_key = _pix_key_ok(streamer_key)
    owner_key = _pix_key_ok(owner_key)
    if not streamer_key or not owner_key:
        return None
    return hmac.compare_digest(streamer_key.encode('utf-8'), owner_key.encode('utf-8'))


OWN_CONSOLE_REASON_ORDER = ('linked_account', 'email', 'pix_key')
OWN_CONSOLE_REASON_LABELS = {
    'linked_account': 'Conta de proprietário vinculada',
    'email': 'E-mail em comum',
    'pix_key': 'Chave Pix em comum',
}
_CONSOLE_OWNER_SQL = """u.deleted_at is null and u.status<>'deleted'
    and exists (select 1 from consoles c where c.owner_user_id=u.id and c.deleted_at is null)"""


def _linked_ids(streamer: dict) -> set[str]:
    """Contas do próprio streamer: a vinculada (recebedor) e a de proprietário informada pela equipe."""
    return {str(v) for v in (streamer.get('user_id'), streamer.get('owner_user_id')) if v}


def _match_owner_reasons(streamer: dict, owner_user_id, owner: dict | None, *, pix_reader=_pix_of) -> list[str]:
    reasons: list[str] = []
    if str(owner_user_id) in _linked_ids(streamer):
        reasons.append('linked_account')
    s_email = streamer['email'].lower() if streamer.get('email') else None
    s_pix = (pix_reader(streamer.get('destination_enc')) or '').lower() or None
    if owner and (s_email or s_pix):
        o_email = owner['email'].lower() if owner.get('email') else None
        o_pix = (pix_reader(owner.get('destination_enc')) or '').lower() or None
        if s_email and o_email and s_email == o_email:
            reasons.append('email')
        if ((s_pix and o_pix and s_pix == o_pix)
                or (s_pix and o_email and s_pix == o_email)
                or (s_email and o_pix and s_email == o_pix)):
            reasons.append('pix_key')
    return reasons


def own_console_reasons(conn, streamer: dict, owner_user_id) -> list[str]:
    """Motivos pelos quais o dono do console coincide com o streamer (sem expor e-mail/Pix).
    Usa `_pix_of` (fail-closed) para preservar a regra antifraude sem silenciar erro de cifra."""
    if not owner_user_id:
        return []
    s_email = streamer['email'].lower() if streamer.get('email') else None
    s_pix = (_pix_of(streamer.get('destination_enc')) or '').lower() or None
    owner = None
    if s_email or s_pix:
        owner = one(conn, '''select u.email, d.destination_enc from users u
            left join owner_payout_destinations d on d.user_id=u.id and d.kind='pix' where u.id=%s''', (owner_user_id,))
    return _match_owner_reasons(streamer, owner_user_id, owner, pix_reader=_pix_of)


def owns_console(conn, streamer: dict, owner_user_id) -> bool:
    """O dono do console é o próprio streamer: conta vinculada, ou e-mail/chave Pix em comum."""
    if not owner_user_id:
        return False
    if str(owner_user_id) in _linked_ids(streamer):
        return True
    return bool(own_console_reasons(conn, streamer, owner_user_id))


def owner_match_reasons(conn, streamer: dict) -> list[str]:
    """Motivos de coincidência do streamer com algum proprietário (sem identificar qual nem expor dados)."""
    s_ids = sorted(_linked_ids(streamer))
    s_email = streamer['email'].lower() if streamer.get('email') else None
    s_pix = (_safe_pix_of(streamer.get('destination_enc'), context='streamer') or '').lower() or None
    if not (s_ids or s_email or s_pix):
        return []
    reasons: set[str] = set()
    if s_ids and one(conn, f'select 1 from users u where u.id = any(%s::uuid[]) and {_CONSOLE_OWNER_SQL} limit 1', (s_ids,)):
        reasons.add('linked_account')
    if s_email and one(conn, f'select 1 from users u where lower(u.email)=%s and {_CONSOLE_OWNER_SQL} limit 1', (s_email,)):
        reasons.add('email')
    if s_pix and one(conn, f'select 1 from users u where lower(u.email)=%s and {_CONSOLE_OWNER_SQL} limit 1', (s_pix,)):
        reasons.add('pix_key')
    # owner_payout_destinations cifra a chave Pix com AES-GCM sem coluna de hash:
    # consulta somente destinos Pix de proprietarios com console ativo e apenas quando ainda falta checar Pix.
    if 'pix_key' not in reasons and (s_pix or s_email):
        targets = {v for v in (s_pix, s_email) if v}
        dests = all_(conn, f"""select d.destination_enc from owner_payout_destinations d
            join users u on u.id=d.user_id
            where d.kind='pix' and {_CONSOLE_OWNER_SQL}""")
        for row in dests:
            o_pix = (_safe_pix_of(row.get('destination_enc'), context='owner_payout_destination') or '').lower() or None
            if o_pix and o_pix in targets:
                reasons.add('pix_key')
                break
    return [r for r in OWN_CONSOLE_REASON_ORDER if r in reasons]


def owner_match_info(conn, streamer: dict) -> dict:
    reasons = owner_match_reasons(conn, streamer)
    return {
        'owner_match_reasons': reasons,
        'owner_match_labels': [OWN_CONSOLE_REASON_LABELS[r] for r in reasons],
    }


def _console_check_result(console: dict, reasons: list[str], extra: dict, *, include_reasons: bool = True) -> dict:
    blocked = bool(reasons)
    labels = [OWN_CONSOLE_REASON_LABELS[r] for r in reasons]
    out = {
        **extra,
        'console_id': str(console['id']),
        'console_code': console['code'],
        'console_name': console['name'],
        'blocked': blocked,
        'subcode': 'own_console' if blocked else None,
        'detail': (
            (f"Cupom bloqueado neste console: {', '.join(labels)}."
             if include_reasons
             else 'Cupom bloqueado neste console por regra de parceria.')
            if blocked
            else 'Sem bloqueio por coincidência de proprietário.'
        ),
    }
    if include_reasons:
        out['reasons'] = reasons
        out['reason_labels'] = labels
    return out


def check_coupon_console(conn, coupon_id, console_id, *, include_reasons: bool = True) -> dict:
    """Diagnóstico para equipe autorizada: verifica se um cupom é recusado em um console e o motivo, sem PII.
    Sem acesso ao Financeiro (`include_reasons=False`), devolve apenas blocked/subcode sem expor o motivo."""
    coupon = one(conn, 'select id, code, streamer_id from coupons where id=%s', (coupon_id,))
    if not coupon:
        raise not_found('Cupom não encontrado.')
    console = one(conn, 'select id, code, name, owner_user_id from consoles where id=%s and deleted_at is null',
                  (console_id,))
    if not console:
        raise not_found('Console não encontrado.')
    reasons: list[str] = []
    if coupon['streamer_id'] and console['owner_user_id']:
        streamer = one(conn, 'select user_id, owner_user_id, email, destination_enc from streamers where id=%s',
                       (coupon['streamer_id'],))
        if streamer:
            reasons = own_console_reasons(conn, streamer, console['owner_user_id'])
    return _console_check_result(console, reasons, {
        'coupon_id': str(coupon['id']),
        'code': coupon['code'],
        'is_partnership': bool(coupon['streamer_id']),
    }, include_reasons=include_reasons)


def check_streamer_console(conn, streamer_id, console_id, *, include_reasons: bool = True) -> dict:
    """Diagnóstico para admin financeiro: verifica se o cupom do streamer é recusado em um console e o motivo, sem PII.
    Sem permissão de ver coincidências (`include_reasons=False`), devolve apenas blocked/subcode sem expor o motivo."""
    streamer = one(conn, 'select id, name, user_id, owner_user_id, email, destination_enc from streamers where id=%s',
                   (streamer_id,))
    if not streamer:
        raise not_found('Streamer não encontrado.')
    console = one(conn, 'select id, code, name, owner_user_id from consoles where id=%s and deleted_at is null',
                  (console_id,))
    if not console:
        raise not_found('Console não encontrado.')
    reasons = own_console_reasons(conn, streamer, console['owner_user_id']) if console['owner_user_id'] else []
    return _console_check_result(console, reasons, {
        'streamer_id': str(streamer['id']),
        'streamer_name': streamer['name'],
    }, include_reasons=include_reasons)


def _pix_columns(key_type: str | None, key: str | None) -> dict:
    if not key:
        return {'pix_key_type': None, 'destination_enc': None, 'destination_masked': None, 'pix_updated_at': None}
    return {'pix_key_type': key_type, 'destination_enc': security.encrypt(json.dumps({'pix_key': key})),
            'destination_masked': f'••••{key[-2:]}', 'pix_updated_at': timeutil.now()}


def _check_coupon(conn, coupon: dict, commission_bps: int) -> None:
    """Mesma regra da criação: desconto + comissão + proprietário não passam do preço."""
    try:
        scheduling.check_new_coupon(conn, coupon['discount_type'], coupon['discount_value'], coupon['game_id'],
                                    coupon['min_minutes'], commission_bps)
    except AppError as error:
        raise unprocessable('coupon_exceeds_platform_cut',
                            f"O cupom {coupon['code']} seria recusado no checkout com essa comissão. {error.message} "
                            'Reduza a comissão ou desative o cupom.')


def _check_active_coupons(conn, streamer_id, commission_bps: int) -> None:
    for coupon in all_(conn, 'select * from coupons where streamer_id=%s and active', (streamer_id,)):
        _check_coupon(conn, coupon, commission_bps)


def check_coupon_reactivation(conn, coupon: dict, stripe_token=None) -> None:
    streamer = one(conn, 'select status, commission_bps, destination_enc from streamers where id=%s for share', (coupon['streamer_id'],))
    if streamer['status'] == 'archived':
        raise conflict('streamer_archived', 'Streamer arquivado: reative o cadastro antes de ativar o cupom.')
    _require_receiving(conn, coupon['streamer_id'], streamer, stripe_token)
    _check_coupon(conn, coupon, streamer['commission_bps'])


def public(row: dict) -> dict:
    out = {k: v for k, v in row.items() if k not in ('destination_enc', 'payout_blocked_at')}
    return {**out, 'payout_blocked': row.get('payout_blocked_at') is not None}


def create(conn, data: dict, pix: tuple[str, str] | None, by_user, *, include_owner_match: bool = True) -> dict:
    _check_commission(conn, data['commission_bps'])
    _name_free(conn, data['name'])
    _check_owner(conn, data.get('owner_user_id'))
    row = insert(conn, 'streamers', {**data, **_pix_columns(*(pix or (None, None))), 'created_by': by_user})
    match = owner_match_info(conn, row) if include_owner_match else None
    audit_event(conn, 'streamer.created', 'streamers', row['id'], details={
        'commission_bps': row['commission_bps'], 'has_pix': bool(pix),
        'owner_match_checked': include_owner_match,
    })
    return {**public(row), **(match or {})}


def _lock(conn, streamer_id) -> dict:
    """Cupons antes do streamer: é a ordem em que a compra com cupom trava as duas linhas."""
    conn.execute('select id from coupons where streamer_id=%s order by id for update', (streamer_id,)).fetchall()
    row = one(conn, 'select * from streamers where id=%s for no key update', (streamer_id,))
    if not row:
        raise not_found('Streamer não encontrado.')
    return row


def _changes_holder(conn, before: dict, changed: dict) -> bool:
    """Passa o cadastro a outra pessoa: troca um e-mail já preenchido, muda quem recebe, ou volta a preencher um
    cadastro solto por exclusão de conta. Identificar pela primeira vez quem nunca foi identificado não conta."""
    if 'email' not in changed and 'owner_user_id' not in changed:
        return False
    after = {**before, **changed}
    if 'email' in changed and before['email'] and (after['email'] or '').lower() != before['email'].lower():
        return True
    from . import stripe_readiness
    receiver = stripe_readiness.resolve_streamer_user(conn, before['owner_user_id'], before['email'])
    if receiver and receiver != stripe_readiness.resolve_streamer_user(conn, after['owner_user_id'], after['email']):
        return True
    return bool(one(conn, 'select 1 from streamer_release_proofs where streamer_id=%s', (before['id'],)))


def edit(conn, streamer_id, data: dict, pix: tuple[str, str] | None, clear_pix: bool, *,
         include_owner_match: bool = True, stripe_token=None, pix_only_self_service: bool = False,
         actor=None, record_status: bool = True, owner_level: bool = False) -> dict:
    if pix_only_self_service and (data or not pix or clear_pix):
        raise ValueError("pix_only_self_service exige somente uma chave válida")
    before = _lock(conn, streamer_id)
    if 'name' in data:
        _name_free(conn, data['name'], before['id'])
    if 'commission_bps' in data and data['commission_bps'] != before['commission_bps']:
        _check_commission(conn, data['commission_bps'])
        _check_active_coupons(conn, before['id'], data['commission_bps'])
    changed = {k: v for k, v in data.items() if before[k] != v}
    email_changed = 'email' in changed
    if changed.get('owner_user_id'):
        _check_owner(conn, changed['owner_user_id'])
    if _changes_holder(conn, before, changed) and one(conn, '''select 1 where
            exists (select 1 from streamer_commissions where streamer_id=%(id)s)
            or exists (select 1 from streamer_payouts where streamer_id=%(id)s)
            or exists (select 1 from streamer_partnership_events where streamer_id=%(id)s)''', {'id': before['id']}):
        raise conflict('recipient_has_history', 'Este cadastro já tem comissões, repasses ou histórico de parceria: o e-mail e a conta '
                       'vinculada não podem ser trocados. Arquive-o e crie um cadastro novo.')
    if email_changed:           # endereço novo ainda não recebeu as boas-vindas; o envio antigo fica na auditoria
        changed.update(email_sent_at=None, email_sent_by=None)
    if pix or clear_pix:
        changed.update(_pix_columns(*(pix or (None, None))))
        if pix and before['pix_updated_at'] and changed['pix_updated_at'] <= before['pix_updated_at']:
            changed['pix_updated_at'] = before['pix_updated_at'] + timedelta(microseconds=1)
    if pix:
        changed['payout_blocked_at'] = None      # chave cadastrada de novo: o Pix manual volta a sair
    if 'status' in changed and record_status:      # quem já registra a própria transição desliga
        # Card 666: conferido depois da trava, contra o status que está mesmo gravado.
        if not owner_level:
            raise forbidden('Somente superadministrador com MFA confirmado pode pausar ou reativar.')
        from . import streamer_partnership
        streamer_partnership.sync_panel(conn, before, changed['status'], actor)
    prospective = {**before, **changed}
    activates_commission = ('commission_bps' in changed and changed['commission_bps'] > before['commission_bps'])
    changes_recipient = any(k in changed for k in ('status', 'email')) or ('destination_enc' in changed and not pix_only_self_service)
    if prospective['commission_bps'] and prospective['status'] == 'active' and (activates_commission or changes_recipient):
        if one(conn, 'select 1 from coupons where streamer_id=%s and active limit 1', (streamer_id,)):
            from . import stripe_readiness
            # E-mail novo desfaz o vínculo: não há recebedor até o novo aceite.
            receiver = None if email_changed else stripe_readiness.streamer_user(conn, streamer_id)
            _require_receiving(conn, streamer_id, prospective, stripe_token, receiver=receiver)
    if not changed:
        match = owner_match_info(conn, before) if include_owner_match else None
        audit_event(conn, 'streamer.updated', 'streamers', before['id'], details={
            'fields': [], 'pix_changed': False,
            'owner_match_checked': include_owner_match,
        })
        return {**public(before), **(match or {})}
    try:
        update(conn, 'streamers', before['id'], changed)
    except psycopg.errors.UniqueViolation as error:
        if error.diag.constraint_name != 'streamers_user_uidx':
            raise
        raise conflict('already_linked', 'A conta vinculada a este cadastro já está em outro cadastro ativo. '
                                         'Desvincule um deles antes de reativar.')
    if email_changed:
        streamer_link.unlink(conn, before, 'E-mail do cadastro alterado')
        if pix:
            conn.execute('update streamers set payout_blocked_at=null where id=%s', (before['id'],))
    status = changed.get('status')
    action = ('streamer.paused' if status == 'paused' else 'streamer.resumed' if status == 'active'
              else 'streamer.updated')
    after = one(conn, 'select * from streamers where id=%s', (before['id'],))
    match = owner_match_info(conn, after) if include_owner_match else None
    audit_event(conn, action, 'streamers', before['id'], details={
        'fields': sorted(k for k in changed if not k.startswith(('destination', 'email_sent'))),
        'commission_bps': {'before': before['commission_bps'], 'after': changed.get('commission_bps', before['commission_bps'])},
        'pix_changed': bool(pix or clear_pix),
        'owner_match_checked': include_owner_match,
    })
    return {**public(after), **(match or {})}


def unlink(conn, streamer_id, reason: str) -> dict:
    row = _lock(conn, streamer_id)
    if not streamer_link.unlink(conn, row, reason):
        raise conflict('not_linked', 'Este cadastro não está vinculado a nenhuma conta.')
    return {'ok': True}


def remove(conn, streamer_id, reason: str, *, owner_level: bool = False, actor=None) -> dict:
    """Sem movimento, apaga (com os cupons nunca usados); com histórico, arquiva e desativa os cupons."""
    row = _lock(conn, streamer_id)
    used = one(conn, '''select 1 where exists (select 1 from streamer_commissions where streamer_id=%(id)s)
        or exists (select 1 from streamer_payouts where streamer_id=%(id)s)
        or exists (select 1 from streamer_partnership_events where streamer_id=%(id)s)
        or exists (select 1 from coupon_redemptions cr join coupons c on c.id=cr.coupon_id
                   where cr.streamer_id=%(id)s or c.streamer_id=%(id)s)''', {'id': row['id']})
    if used:
        # Card 666: arquivar é encerrar a parceria na hora.
        if not owner_level:
            raise forbidden('Somente superadministrador com MFA confirmado pode encerrar uma parceria.')
        from . import streamer_partnership
        streamer_partnership.record_archive(conn, row, reason, actor)
        conn.execute('update coupons set active=false where streamer_id=%s', (row['id'],))
        update(conn, 'streamers', row['id'], {'status': 'archived'})
        streamer_link.invalidate_invites(conn, row['id'])
        audit_event(conn, 'streamer.archived', 'streamers', row['id'], reason=reason)
    else:
        streamer_link.unlink(conn, row, f'Cadastro excluído: {reason}')     # nunca desfaz vínculo em silêncio
        conn.execute('delete from coupons where streamer_id=%s', (row['id'],))
        conn.execute('delete from streamers where id=%s', (row['id'],))
        audit_event(conn, 'streamer.deleted', 'streamers', row['id'], reason=reason)
    return {'ok': True, 'archived': bool(used)}


def _coupon_rows(conn, streamer_ids: list) -> dict:
    out: dict = {sid: [] for sid in streamer_ids}
    for row in all_(conn, '''select c.*, u.used, u.pending from coupons c
            cross join lateral (select count(*) filter (where r.status='redeemed') used,
                                       count(*) filter (where r.status='reserved') pending
                                from coupon_redemptions r where r.coupon_id=c.id) u
            where c.streamer_id = any(%s) order by c.active desc, c.created_at desc''', (streamer_ids,)):
        row['state'] = scheduling.coupon_state(row, row['used'] + row['pending'], timeutil.now())
        out[row['streamer_id']].append(row)
    return out


def _money(conn, streamer_ids: list) -> dict:
    keys = ('available_cents', 'pending_cents', 'blocked_cents', 'held_cents', 'paid_cents',
            'test_available_cents', 'test_pending_cents', 'test_held_cents', 'test_paid_cents')
    out = {sid: dict.fromkeys(keys, 0) for sid in streamer_ids}
    # Origem só de teste nunca entra nos valores reais; aparece à parte, nas colunas test_*.
    real = f'not {owner_payouts.TEST_ONLY_SETTLEMENT}'
    test = owner_payouts.test_rows('st.streamer_id')
    for row in all_(conn, f'''
            select st.streamer_id,
              coalesce(sum(st.amount_cents) filter (where {_AVAILABLE} and {real}), 0) available_cents,
              coalesce(sum(st.amount_cents) filter (where st.status='eligible' and not ({_MATURE})
                  and {real}), 0) pending_cents,
              coalesce(sum(st.amount_cents) filter (where st.status='eligible' and {_MATURE}
                  and {real} and not ({PAYABLE} and not {_REFUND_IN_FLIGHT})), 0) blocked_cents,
              coalesce(sum(st.amount_cents) filter (where st.status='held' and {real}), 0) held_cents,
              coalesce(sum(st.amount_cents) filter (where st.status='paid' and {real}), 0) paid_cents,
              coalesce(sum(st.amount_cents) filter (where {_available()} and {test}), 0) test_available_cents,
              coalesce(sum(st.amount_cents) filter (where st.status='eligible' and not ({_MATURE})
                  and {test}), 0) test_pending_cents,
              coalesce(sum(st.amount_cents) filter (where st.status='held' and {test}), 0) test_held_cents,
              coalesce(sum(st.amount_cents) filter (where st.status='paid'
                  and {owner_payouts.TEST_ONLY_SETTLEMENT}), 0) test_paid_cents
            from streamer_commissions st join game_sessions s on s.id=st.session_id
            where st.streamer_id = any(%(ids)s) group by st.streamer_id''',
            {**_deadlines(conn), 'ids': streamer_ids}):
        out[row.pop('streamer_id')] = row
    return out


def _summaries(conn, rows: list[dict]) -> list[dict]:
    ids = [r['id'] for r in rows]
    coupons, money = _coupon_rows(conn, ids), _money(conn, ids)
    access = streamer_link.access_info(conn, rows)
    out = []
    for r in rows:
        mine = coupons[r['id']]
        live = next((c for c in mine if c['active']), None)
        usable = bool(live) and r['status'] == 'active' and live['state'] in ('active', 'scheduled')
        left = (None if usable and live['max_redemptions'] is None
                else max(0, live['max_redemptions'] - live['used'] - live['pending']) if usable else 0)
        m = money[r['id']]
        latest = mine[0] if mine else None          # o ativo vem primeiro; sem ativo, o mais recente
        out.append({**public(r), **m, **access[r['id']], 'receivable_cents': m['available_cents'] + m['pending_cents'],
                    'has_active_coupon': usable, 'coupon_code': live['code'] if live else None,
                    'coupon_state': latest['state'] if latest else None,
                    'coupons_used': sum(c['used'] for c in mine), 'coupons_available': left,
                    'email_sent': r['email_sent_at'] is not None,
                    # O aviso "não envie Pix" depende da ORIGEM: só quando tudo o que há a pagar é de teste.
                    'test_payout': m['test_available_cents'] > 0 and m['available_cents'] == 0,
                    'test_mixed': m['test_available_cents'] > 0 and m['available_cents'] > 0})
    return out


def account_streamers(conn, user_id) -> list:
    """Cadastros que a exclusão da conta alcança. Critério ÚNICO dos impedimentos, da limpeza e da exportação:
    vinculado à conta ou, sem vínculo, apontando para ela (conta de proprietário; na falta dela, e-mail
    confirmado). Não define quem recebe, que é só o vinculado. Chame antes de o e-mail da conta ser trocado."""
    return [r['id'] for r in all_(conn, '''select s.id from streamers s join users u on u.id=%s
        where s.user_id=u.id or (s.user_id is null and (s.owner_user_id=u.id or (s.owner_user_id is null
            and u.email_verified_at is not null and lower(s.email)=lower(u.email))))''', (user_id,))]


def release_account(conn, user_id, email: str, *, email_verified: bool) -> None:
    """Exclusão de conta (LGPD), pelo titular ou pelo admin. Nome e histórico financeiro ficam.

    Cadastro vinculado à conta: o vínculo é desfeito (`user_id`, `linked_at`, `linked_via`) e saem e-mail, chave
    Pix, contato e canal; o cadastro é pausado e os cupons desativados (a equipe reativa se a parceria continuar).
    Cadastro SEM vínculo que aponta para a pessoa (conta de proprietário ou, na falta dela, e-mail confirmado)
    recebe o mesmo tratamento. E-mail não confirmado não prova titularidade.
    Cadastro vinculado a OUTRA conta perde apenas o que é da conta excluída (o e-mail e a marca de proprietário)."""
    params = {'user': user_id, 'email': email if email_verified else None}
    params['mine'] = account_streamers(conn, user_id)    # antes de desfazer os vínculos
    mine = 'id = any(%(mine)s)'
    # Só avisos pertencentes aos cadastros desta conta: endereço isolado pode ser compartilhado.
    conn.execute("""update notification_deliveries d set status=case when d.status in ('pending','failed','sending')
            then 'skipped' else d.status end, to_address=null, payload='{}'::jsonb
        from streamer_review_history e join streamer_review_holds h on h.id=e.hold_id
        join streamer_commissions c on c.id=h.commission_id
        where d.user_id is null and c.streamer_id=any(%(mine)s)
          and d.dedupe_key in ('streamer_review:'||e.id::text||':email',
                               'streamer_review:'||e.id::text||':external:email')
          and d.event_code in ('streamer_review_held','streamer_review_released',
                               'streamer_review_rejected','streamer_review_cancelled')""", params)
    # Card 666: o mesmo para os avisos da parceria; a chave leva o id do cadastro ou o do evento.
    conn.execute("""update notification_deliveries d set status=case when d.status in ('pending','failed','sending')
            then 'skipped' else d.status end, to_address=null, payload='{}'::jsonb
        where d.user_id is null and starts_with(d.event_code, 'streamer_partnership_')
          and split_part(d.dedupe_key, ':', 2) in (
              select s.id::text from streamers s where s.id=any(%(mine)s)
              union select e.id::text from streamer_partnership_events e where e.streamer_id=any(%(mine)s))""", params)
    # Cupons antes do streamer: mesma ordem de travas de `_lock`.
    conn.execute(f'''update coupons set active=false
        where active and streamer_id in (select id from streamers where {mine})''', params)
    for row in all_(conn, 'select id, name, user_id from streamers where user_id=%(user)s for no key update', params):
        streamer_link.unlink(conn, row, 'Conta excluída')
    rows = all_(conn, f'''update streamers set owner_user_id=null, email=null, email_sent_at=null, email_sent_by=null,
            pix_key_type=null, destination_enc=null, destination_masked=null, pix_updated_at=null, contact='', channel_url='',
            status=case when status='active' then 'paused' else status end
        where {mine} returning id''', params)
    # Card 666: conta excluída não volta sozinha ao fim da pausa; o cadastro segue pausado até a equipe decidir.
    conn.execute(f'''update streamer_partnerships set paused_at=null, pause_until=null, from_pause=false,
            state=case when state='paused' then 'active' else state end
        where streamer_id in (select id from streamers where {mine})''', params)
    # Card 601: nada do que a pessoa escreveu fica no cadastro que veio de candidatura, nem a candidatura dele.
    conn.execute(f"update streamers set notes='' where invite_same_email and {mine}", params)
    conn.execute('delete from streamer_applications where streamer_id = any(%(mine)s)', params)
    for row in rows:
        streamer_link.invalidate_invites(conn, row['id'])
        audit_event(conn, 'streamer.account_released', 'streamers', row['id'], reason='account_deleted')
    conn.execute('update streamers set owner_user_id=null where owner_user_id=%(user)s', params)
    # O gatilho desfaz o vínculo quando o e-mail muda; aqui quem saiu foi outra pessoa, e o vínculo dela fica.
    others = all_(conn, '''select id, user_id, linked_at, linked_via, payout_blocked_at from streamers
        where user_id is not null and lower(email)=lower(%(email)s) for no key update''', params)
    conn.execute('''update streamers set email=null, email_sent_at=null, email_sent_by=null
        where lower(email)=lower(%(email)s)''', params)
    for row in others:
        conn.execute('update streamers set user_id=%s, linked_at=%s, linked_via=%s, payout_blocked_at=%s where id=%s',
                     (row['user_id'], row['linked_at'], row['linked_via'], row['payout_blocked_at'], row['id']))
    # O convite guarda o e-mail de quem o recebeu.
    conn.execute('delete from streamer_invites where used_by=%s or lower(email)=lower(%s)', (user_id, email))
    # Card 601: candidaturas do e-mail, só quando ele é comprovadamente da pessoa.
    if email_verified:
        from . import streamer_applications
        streamer_applications.delete_for_email(conn, email)


def export_data(conn, user_id) -> dict:
    """Portabilidade: só o que é do próprio streamer. Nada do jogador, de outro streamer ou da equipe."""
    from . import streamer_applications
    mine = account_streamers(conn, user_id)
    verified = one(conn, 'select email from users where id=%s and email_verified_at is not null', (user_id,))
    return {
        'streamer_candidaturas': streamer_applications.export_for_email(conn, verified['email']) if verified else [],
        # E-mail só quando é o da própria conta: com conta vinculada, o do cadastro pode ser de outra pessoa.
        'streamer_cadastros': all_(conn, '''select name, platforms, commission_bps, status,
                case when lower(email)=(select lower(email) from users where id=%s) then email end email,
                channel_url, started_on, pix_key_type, destination_masked, created_at
            from streamers where id = any(%s) order by created_at''', (user_id, mine)),
        'streamer_parceria': all_(conn, '''select event, public_reason, effective_date, occurred_at
            from streamer_partnership_events where streamer_id = any(%s) order by occurred_at''', (mine,)),
        'streamer_cupons': all_(conn, '''select code, discount_type, discount_value, active, valid_from, valid_until,
                created_at from coupons where streamer_id = any(%s) order by created_at''', (mine,)),
        'streamer_comissoes': all_(conn, '''select base_cents, share_bps, amount_cents, status, created_at, updated_at
            from streamer_commissions where streamer_id = any(%s) order by created_at''', (mine,)),
        'streamer_repasses_pix': all_(conn, '''select amount_cents, discount_cents, destination_masked, paid_on, created_at
            from streamer_payouts where streamer_id = any(%s) order by created_at''', (mine,)),
        'descontos_no_repasse': payout_discounts.export_for_user(conn, user_id),
    }


def listing(conn, streamer_id=None, status: str | None = None) -> dict:
    rows = all_(conn, f'''select * from streamers
        where (%s::uuid is null or id=%s)
          and (case when %s::text is null then status<>'archived' or %s::uuid is not null
                    -- Arquivado com dinheiro em aberto continua na grade e nos totais.
                    or exists (select 1 from streamer_commissions st
                               where st.streamer_id=streamers.id and (st.status='held' or (st.status='eligible'
                                   and not {owner_payouts.hidden_test('st.streamer_id')})))
               else status=%s end)
        order by lower(name), id''', (streamer_id, streamer_id, status, streamer_id, status))
    items = _summaries(conn, rows)
    keys = ('receivable_cents', 'available_cents', 'pending_cents', 'blocked_cents', 'held_cents', 'paid_cents', 'coupons_used',
            'test_available_cents', 'test_paid_cents')
    return {'items': items, 'totals': {k: sum(i[k] for i in items) for k in keys}}


def detail(conn, streamer_id, *, include_owner_match: bool = True) -> dict:
    row = one(conn, 'select * from streamers where id=%s', (streamer_id,))
    if not row:
        raise not_found('Streamer não encontrado.')
    out = _summaries(conn, [row])[0]
    interest = (one(conn, 'select owner_interest_at from users where id=%s', (row['user_id'],))
                if include_owner_match and row['user_id'] else None)
    out['owner_interest_at'] = interest['owner_interest_at'] if interest else None
    # Card 601: o que a pessoa informou na candidatura e não é campo do cadastro.
    out['application'] = one(conn, '''select audience, message, created_at, terms_version, terms_accepted_at,
            email_confirmed_at from streamer_applications where streamer_id=%s order by created_at desc limit 1''',
        (row['id'],))
    if include_owner_match:
        out.update(owner_match_info(conn, row))
    out['pix_key'] = None
    if row['destination_enc']:
        out['pix_key'] = json.loads(security.decrypt(row['destination_enc']))['pix_key']
        audit_event(conn, 'streamer.pix_viewed', 'streamers', row['id'])
    out['coupons'] = _coupon_rows(conn, [row['id']])[row['id']]
    sender = one(conn, 'select username from users where id=%s', (row['email_sent_by'],)) if row['email_sent_by'] else None
    out['email_sent_by_username'] = sender['username'] if sender else None
    out['redemptions'] = all_(conn, '''
        select cr.id, cr.created_at, cr.status redemption_status, cr.discount_cents, cr.streamer_share_bps,
               c.code coupon_code, r.code reservation_code, r.price_cents, r.total_cents, g.title game,
               st.id commission_id, st.amount_cents commission_cents, st.status commission_status, st.hold_reason
        from coupon_redemptions cr
        join coupons c on c.id=cr.coupon_id
        join reservations r on r.id=cr.reservation_id
        join games g on g.id=r.game_id
        left join streamer_commissions st on st.reservation_id=r.id
        where cr.streamer_id=%s order by cr.created_at desc, cr.id limit 500''', (row['id'],))
    out['payouts'] = all_(conn, f'''select p.id, p.amount_cents, p.destination_masked, p.paid_on, p.proof_url, p.notes,
               p.created_at, u.username paid_by_username,
               exists (select 1 from streamer_commissions st where st.payout_id=p.id
                   and {owner_payouts.TEST_ONLY_SETTLEMENT}) is_test
        from streamer_payouts p join users u on u.id=p.paid_by
        where p.streamer_id=%s order by p.created_at desc limit 500''', (row['id'],))
    return out


def pay(conn, streamer_id, *, expected_amount_cents: int, expected_pix_updated_at, paid_on, proof_url: str | None, notes: str,
        idempotency_key: str, by_user) -> dict:
    """Registra um Pix feito à mão, quitando todas as comissões já liberadas."""
    payout_deadline.lock(conn)
    streamer = one(conn, 'select * from streamers where id=%s for no key update', (streamer_id,))
    if not streamer:
        raise not_found('Streamer não encontrado.')
    existing = one(conn, 'select * from streamer_payouts where streamer_id=%s and idempotency_key=%s',
                   (streamer['id'], idempotency_key))
    if existing:
        if existing['amount_cents'] != expected_amount_cents:
            raise conflict('idempotency_conflict', 'Esta chave de idempotência já foi utilizada com outros parâmetros.')
        return {'ok': True, 'idempotent': True, 'payout': existing}
    if streamer['pix_updated_at'] != expected_pix_updated_at:
        raise conflict('destination_changed', 'A chave Pix mudou. Atualize a tela e confira o destino antes de pagar.')
    if not streamer['destination_enc']:
        raise conflict('no_destination', 'Cadastre a chave Pix do streamer antes de registrar o repasse.')
    if streamer['payout_blocked_at']:
        raise conflict('unlinked_blocked', 'O vínculo deste cadastro foi desfeito. Vincule uma conta ou cadastre a '
                                           'chave Pix de novo antes de registrar o repasse.')
    test_column = owner_payouts.TEST_ONLY_SETTLEMENT if owner_payouts.test_allowed(streamer['id']) else 'false'
    rows = all_(conn, f'''select st.id, st.amount_cents, {test_column} is_test from streamer_commissions st
        join game_sessions s on s.id=st.session_id
        where st.streamer_id=%(id)s and {_available()} order by st.id for update of st''',
        {'id': streamer['id'], **_deadlines(conn)})
    gross = sum(r['amount_cents'] for r in rows)
    test = any(r['is_test'] for r in rows)
    # Card 661: o Pix é o líquido; repasse de teste não consome desconto real.
    moves = [] if test else payout_discounts.prepare(conn, 'streamer', streamer['id'], gross)
    discount = sum(cents for _, cents in moves)
    total = gross - discount
    if not gross and discount >= 0:
        raise conflict('nothing_to_pay', 'Não há comissão liberada para repasse.')
    if total != expected_amount_cents:
        raise conflict('amount_changed', 'O valor liberado mudou. Atualize a tela e confira antes de pagar.',
                       current_amount_cents=total, discount_cents=discount)
    if test:
        if not all(r['is_test'] for r in rows):
            raise conflict('mixed_origin', 'Há comissão real e de teste juntas; o repasse de teste não mistura as duas.')
        proof_url = proof_url or owner_payouts.TEST_PROOF_URL
    payout = insert(conn, 'streamer_payouts', {
        'streamer_id': streamer['id'], 'amount_cents': total, 'discount_cents': discount,
        'destination_masked': streamer['destination_masked'],
        'paid_on': paid_on, 'proof_url': proof_url, 'notes': notes, 'paid_by': by_user,
        'idempotency_key': idempotency_key, 'created_at': timeutil.now()})
    conn.execute('''update streamer_commissions set status='paid', payout_id=%s, version=version+1
                    where id = any(%s)''', (payout['id'], [r['id'] for r in rows]))
    # Devolução e retenção que se anulam também são registradas.
    payout_discounts.record(conn, moves, streamer_payout_id=payout['id'])
    audit_event(conn, 'streamer.payout_paid', 'streamer_payouts', payout['id'],
                details={'streamer_id': str(streamer['id']), 'amount_cents': total, 'commissions': len(rows),
                         **({'test': True} if test else {})})
    # Só avisa conta vinculada que também está na lista de teste: não pode alcançar um cliente real.
    if test and owner_payouts.test_allowed(streamer['user_id']):
        notifications.notify(conn, str(streamer['user_id']), 'owner_payout_paid',
                             {'valor': f'{timeutil.money(total)} ({owner_payouts.TEST_LABEL})',
                              'destino': streamer['destination_masked'], 'jogo': 'comissão de streamer',
                              'marca_teste': owner_payouts.TEST_LABEL},
                             dedupe=f"streamer_test_payout:{payout['id']}", link=STREAMER_PAGE)
    return {'ok': True, 'idempotent': False, 'payout': payout}


_RECEIVER_UNSET = object()


def _require_receiving(conn, streamer_id, streamer, stripe_token, *, receiver=_RECEIVER_UNSET):
    if not streamer['commission_bps']:
        return
    from . import stripe_readiness
    user_id = stripe_readiness.streamer_user(conn, streamer_id) if receiver is _RECEIVER_UNSET else receiver
    if not stripe_readiness.required(conn, user_id):
        return
    from ..routers.owner import _pix_key_ok
    if not _pix_key_ok(_safe_pix_of(streamer['destination_enc'], context='coupon')):
        raise conflict('pix_required', 'Cadastre uma chave Pix válida para o streamer antes de ativar o cupom.')
    stripe_readiness.require(conn, user_id, stripe_token)


def prepare_coupon(conn, streamer_id, active: bool, stripe_token=None) -> int:
    """Valida o vínculo de um cupom novo e devolve a comissão. Cupom ativo já vencido ou esgotado é desativado."""
    mine = all_(conn, 'select * from coupons where streamer_id=%s order by id for update', (streamer_id,))
    streamer = one(conn, 'select * from streamers where id=%s for no key update', (streamer_id,))
    if not streamer:
        raise not_found('Streamer não encontrado.')
    if streamer['status'] == 'archived':
        raise conflict('streamer_archived', 'Streamer arquivado: reative o cadastro antes de criar cupom.')
    if active:
        _require_receiving(conn, streamer_id, streamer, stripe_token)
        for c in (c for c in mine if c['active']):
            taken = one(conn, "select count(*) n from coupon_redemptions where coupon_id=%s and status<>'released'",
                        (c['id'],))['n']
            if scheduling.coupon_state(c, taken, timeutil.now()) in ('active', 'scheduled'):
                raise conflict('streamer_has_active_coupon',
                               f"Este streamer já tem um cupom ativo ({c['code']}). Desative-o antes.")
            conn.execute('update coupons set active=false where id=%s', (c['id'],))
            audit_event(conn, 'coupon.updated_by_admin', 'coupons', c['id'],
                        details={'before': {'active': True}, 'after': {'active': False}})
    return streamer['commission_bps']
