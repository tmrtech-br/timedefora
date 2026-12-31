"""Card 603: vendas, comissão e lucro por streamer num período. Somente leitura; não muda regra de pagamento.

Venda = reserva paga com cupom do streamer (`coupon_redemptions` resgatado). A data é a da aprovação do pagamento.
Venda totalmente estornada ou contestada (líquido 0) não entra nas contagens, mas o que ficou retido segue no custo.
Comissão e parte do proprietário saem das apurações já gravadas. Enquanto a sessão não acontece não há apuração:
o valor entra como previsto, com o mesmo percentual e a mesma base, para o lucro não aparecer inflado.
"""
from __future__ import annotations

from datetime import datetime

from ..core.db import all_
from .owner_settlements import settlement_base
from .streamer_commissions import commission_cents

FORMULA = 'Lucro Time de Fora = valor líquido pago pelos clientes - comissão do streamer - parte do proprietário'
NOTE = ('Valor bruto, sem as taxas do provedor de pagamento (não ficam gravadas). O valor pago já desconta cupons e '
        'reembolsos. Comissão soma paga, devida, retida e prevista; cancelada, rejeitada e expirada não contam.')

_SUMS = ('sales_count', 'net_paid_cents', 'commission_paid_cents', 'commission_due_cents', 'commission_held_cents',
         'commission_forecast_cents', 'commission_cents', 'owner_share_cents', 'profit_cents')
_COMMISSION_BUCKET = {'paid': 'commission_paid_cents', 'eligible': 'commission_due_cents', 'held': 'commission_held_cents'}
# Situações em que a sessão ainda pode acontecer e gerar apuração.
_OPEN = ('pending_payment', 'confirmed', 'active', 'needs_resolution')


def _sales(conn, date_from: datetime, date_to: datetime, scope: str) -> list:
    """Uma linha por venda. `scope` é o filtro de origem (real ou teste) sobre `payments pm`."""
    return all_(conn, f'''with recursive sales as (
            select pm.reservation_id,
                   sum(case when pm.status='approved' then greatest(0, pm.amount_cents - coalesce((
                         select sum(rf.amount_cents) from refunds rf
                         where rf.payment_id=pm.id and rf.status='completed'), 0)) else 0 end)::bigint net_paid_cents,
                   bool_or(pm.status in ('refunded','charged_back')) reversed
            from payments pm
            where not pm.is_duplicate and pm.status in ('approved','refunded','charged_back') and {scope}
              and exists (select 1 from coupon_redemptions cr where cr.reservation_id=pm.reservation_id
                          and cr.status='redeemed' and cr.streamer_id is not null)
            group by pm.reservation_id
            having min(coalesce(pm.approved_at, pm.created_at)) between %(date_from)s and %(date_to)s
          ), tree as (
            select reservation_id root, reservation_id id from sales
            union select t.root, r.id from reservations r join tree t on r.rescheduled_from=t.id
          ), owner_side as (
            select t.root, count(o.id) rows,
                   coalesce(sum(o.owner_cents) filter (where o.status in ('held','eligible','paid')), 0)::bigint cents
            from tree t left join owner_settlements o on o.reservation_id=t.id group by t.root
          ), leaf as (
            select t.root, bool_or(r.status = any(%(open)s)) pending, bool_or(r.id=t.root) unmoved
            from tree t join reservations r on r.id=t.id
            where not exists (select 1 from reservations c where c.rescheduled_from=r.id)
            group by t.root
          )
        select cr.streamer_id, cr.streamer_share_bps, s.net_paid_cents, s.reversed, leaf.pending, leaf.unmoved,
               r.price_cents, r.total_cents, r.coupon_id, r.owner_user_id, r.owner_share_bps,
               c.code coupon_code, st.status commission_status, st.amount_cents commission_amount,
               owner_side.rows owner_rows, owner_side.cents owner_cents,
               coalesce((select sum(rf.amount_cents) from refunds rf join payments p on p.id=rf.payment_id
                         where p.reservation_id=s.reservation_id and not p.is_duplicate
                           and rf.status='completed'), 0)::bigint refunded_cents
        from sales s
        join coupon_redemptions cr on cr.reservation_id=s.reservation_id
        join coupons c on c.id=cr.coupon_id
        join reservations r on r.id=s.reservation_id
        join leaf on leaf.root=s.reservation_id
        join owner_side on owner_side.root=s.reservation_id
        left join streamer_commissions st on st.reservation_id=s.reservation_id
        order by cr.created_at''', {'date_from': date_from, 'date_to': date_to, 'open': list(_OPEN)})


def _owner_share(sale: dict) -> int:
    if sale['owner_rows']:
        return sale['owner_cents']
    # Remarcada antes de jogar não prevê: a reposição é gratuita e sem cupom (recovery.reschedule), base 0.
    if not sale['pending'] or not sale['unmoved'] or not sale['owner_user_id']:
        return 0
    return commission_cents(settlement_base(sale), sale['owner_share_bps'] or 0,
                            sale['total_cents'], sale['refunded_cents'])


def summary(conn, date_from: datetime, date_to: datetime, scope: str) -> dict:
    rows: dict = {}
    refunded_count = 0
    for sale in _sales(conn, date_from, date_to, scope):
        item = rows.setdefault(sale['streamer_id'], dict.fromkeys(_SUMS, 0))
        item['coupon_code'] = sale['coupon_code']            # ordem cronológica: fica o cupom mais recente
        # Card 651: líquido 0 só tira da contagem quando houve estorno ou chargeback.
        if sale['net_paid_cents'] == 0 and (sale['reversed'] or sale['refunded_cents']):
            refunded_count += 1
        else:
            item['sales_count'] += 1
        item['net_paid_cents'] += sale['net_paid_cents']
        item['owner_share_cents'] += _owner_share(sale)
        if sale['commission_status'] is None:
            if sale['pending']:
                item['commission_forecast_cents'] += commission_cents(
                    sale['price_cents'], sale['streamer_share_bps'] or 0, sale['total_cents'], sale['refunded_cents'])
        elif bucket := _COMMISSION_BUCKET.get(sale['commission_status']):
            item[bucket] += sale['commission_amount']
    for item in rows.values():
        item['commission_cents'] = sum(item[k] for k in ('commission_paid_cents', 'commission_due_cents',
                                                         'commission_held_cents', 'commission_forecast_cents'))
        item['profit_cents'] = item['net_paid_cents'] - item['commission_cents'] - item['owner_share_cents']
    # Só vendas estornadas e nenhum valor retido: não há o que mostrar do streamer.
    rows = {k: v for k, v in rows.items() if v['sales_count'] or v['commission_cents'] or v['owner_share_cents']}
    people = all_(conn, 'select id, name, status, commission_bps from streamers where id = any(%s)', (list(rows),))
    items = [{'streamer_id': p['id'], 'name': p['name'], 'status': p['status'], 'commission_bps': p['commission_bps'],
              **rows[p['id']]} for p in people]
    items.sort(key=lambda i: (-i['profit_cents'], i['name'].lower()))
    return {'formula': FORMULA, 'note': NOTE, 'items': items,
            'totals': {'streamers_count': sum(1 for i in items if i['sales_count']), 'refunded_count': refunded_count,
                       **{k: sum(i[k] for i in items) for k in _SUMS}}}
