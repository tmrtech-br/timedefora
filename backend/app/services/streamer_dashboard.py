"""Consultas pessoais do portal de streamer; sem dados do jogador ou mensagens internas."""
from __future__ import annotations

from ..core import timeutil
from ..core.db import all_, one
from . import payout_deadline, owner_payouts, stripe_accounts, stripe_provider, stripe_splits, streamers

PAGE_SIZE = 25


def _stripe_visible(conn, user_id, streamer_id):
    # O cadastro arquivado deixa de ser recebedor ativo, mas mantém leitura do histórico de teste.
    return stripe_accounts.enabled_for(conn, user_id) or bool(
        stripe_provider.configured() and stripe_provider.selected_for(conn, user_id) and one(conn,
            "select 1 from streamers where id=%s and user_id=%s and status='archived'",
            (streamer_id, user_id)))


def _facts_sql() -> str:
    test = owner_payouts.TEST_ONLY_SETTLEMENT.replace('st.reservation_id', 'cr.reservation_id')
    real_payable = streamers._AVAILABLE
    return f'''with facts as (
      select cr.id, ((cr.created_at at time zone 'America/Fortaleza')::date::timestamp
                     at time zone 'America/Fortaleza') as data,
             (cr.created_at at time zone 'America/Fortaleza')::date as dia,
             g.title as jogo, c.code as cupom, cr.status as redemption_status,
             coalesce(st.amount_cents,0) as comissao_centavos,
             case when {test} then 'teste'
                  when {owner_payouts.LIVE_ORIGIN_SETTLEMENT.replace('st.reservation_id', 'cr.reservation_id')}
                  then 'real' else 'indefinida' end as origem,
             greatest(0, coalesce((select sum(t.streamer_cents -
                    case when not %(owner)s and t.owner_cents=0 then t.offset_cents else 0 end)
                  from stripe_transfers t join payments pp on pp.id=t.payment_id
                  where pp.reservation_id=cr.reservation_id and t.recipient_user_id=%(user)s
                    and t.status in ('created','offset')), 0) - coalesce((select sum(rec.streamer_cents)
                  from stripe_recoveries rec join payments pp on pp.id=rec.payment_id
                  where pp.reservation_id=cr.reservation_id and rec.recipient_user_id=%(user)s
                    and (rec.status='reversed' or %(owner)s or exists
                      (select 1 from stripe_transfers rt where rt.id=rec.transfer_id and rt.owner_cents>0))), 0))
                  as stripe_enviado_centavos,
             case when st.status in ('cancelled','rejected','expired') or cr.status='released' then 'cancelada'
                  when st.status='paid' or exists (select 1 from stripe_transfers t
                       join payments pt on pt.id=t.payment_id
                       where pt.reservation_id=cr.reservation_id and t.recipient_user_id=%(user)s
                         and t.streamer_cents>0 and t.status in ('created','offset')) then 'enviada'
                  when st.status='eligible' and (case when {test} then
                       {streamers._MATURE} and not {streamers._REFUND_IN_FLIGHT}
                       and exists (select 1 from payments pp
                         where pp.reservation_id=cr.reservation_id and not pp.is_duplicate
                           and pp.status='approved' and ((pp.provider<>'stripe' and %(test_payout)s) or
                           (pp.approved_at + {payout_deadline.DAYS_SQL} * interval '1 day' <= %(stripe_cutoff)s and exists
                             (select 1 from stripe_splits sp where sp.payment_id=pp.id and sp.hold_reason is null
                               and sp.streamer_user_id=%(user)s and sp.streamer_cents>0)
                            and %(stripe_payable)s and exists (select 1 from stripe_accounts sa
                               where sa.user_id=%(user)s and sa.status='active')
                            and not exists (select 1 from stripe_transfers t where t.payment_id=pp.id
                              and t.recipient_user_id=%(user)s and t.status in ('held','sending','failed')))))
                       else {real_payable} end) then 'liberada'
                  else 'retida' end as situacao,
             case when st.status='eligible' and {streamers._MISSING_APPROVAL} then 'Pagamento sem data de aprovação; em análise.'
                  when st.status='eligible' and (case when st.origin='late_cancel' then st.reference_at else s.ended_at end) > %(cutoff)s
                    then case when st.origin='late_cancel' then 'Aguardando prazo de 24 horas.' else 'Aguardando 24 horas após a sessão.' end
                  when st.status='eligible' and {streamers._RECENT_PAYMENT}
                    and not {streamers._REFUND_IN_FLIGHT}
                    and not exists (select 1 from payments pp join stripe_splits sp on sp.payment_id=pp.id
                      where pp.reservation_id=cr.reservation_id and sp.hold_reason is not null
                        and sp.hold_reason <> 'aguarda_24h')
                    then 'Aguardando o prazo de ' || {payout_deadline.DAYS_SQL} ||
                         case when {payout_deadline.DAYS_SQL}=1 then ' dia.' else ' dias.' end
                  when st.status='expired' then 'Expirada por prazo de cadastro (regra antiga). Fale com o suporte.'
                  when st.status in ('cancelled','rejected') or cr.status='released' then 'Comissão cancelada.'
                  when st.status='held' then 'Comissão em análise.'
                  when st.id is null then 'Aguardando apuração.'
                  else null end as motivo,
             st.status as commission_status, (case when st.origin='late_cancel' then st.reference_at else s.ended_at end) ended_at,
             exists (select 1 from payments pp where pp.reservation_id=cr.reservation_id
                 and pp.provider='stripe' and not pp.is_duplicate) as stripe,
             ({streamers._RECENT_PAYMENT} and not {streamers._MISSING_APPROVAL} and not {streamers._REFUND_IN_FLIGHT}
               and not exists (select 1 from payments pp join stripe_splits sp on sp.payment_id=pp.id
                 where pp.reservation_id=cr.reservation_id and sp.hold_reason is not null
                   and sp.hold_reason <> 'aguarda_24h')) as waiting_seven,
             (not {streamers._MISSING_APPROVAL} and not {streamers._REFUND_IN_FLIGHT} and not exists
                 (select 1 from payments pp join stripe_splits sp on sp.payment_id=pp.id
                  where pp.reservation_id=cr.reservation_id and sp.hold_reason is not null
                    and sp.hold_reason <> 'aguarda_24h')) as waiting_safe
      from coupon_redemptions cr join streamers sm on sm.id=cr.streamer_id and sm.user_id=%(user)s
      join coupons c on c.id=cr.coupon_id join reservations r on r.id=cr.reservation_id
      join games g on g.id=r.game_id left join streamer_commissions st on st.reservation_id=cr.reservation_id
      left join game_sessions s on s.id=st.session_id
      where cr.streamer_id=%(streamer)s and cr.status<>'reserved' and (%(de)s::date is null or
          (cr.created_at at time zone 'America/Fortaleza')::date >= %(de)s)
        and (%(ate)s::date is null or (cr.created_at at time zone 'America/Fortaleza')::date <= %(ate)s)
        and (not ({test}) or %(show_test)s)
        and (%(stripe_enabled)s or not exists (select 1 from payments pp
                  where pp.reservation_id=cr.reservation_id and pp.provider='stripe'))
        and not exists (select 1 from payments pp where pp.reservation_id=cr.reservation_id
                        and pp.provider='stripe' and pp.provider_environment is distinct from 'test')
    )'''


def _params(conn, user_id, streamer_id, de=None, ate=None, is_owner=False):
    now = timeutil.now()
    stripe_enabled = _stripe_visible(conn, user_id, streamer_id)
    return {'user': user_id, 'streamer': streamer_id, 'de': de, 'ate': ate,
            **streamers._deadlines(conn), 'stripe_cutoff': now,
            'stripe_enabled': stripe_enabled,
            'stripe_payable': stripe_accounts.enabled_for(conn, user_id),
            'owner': is_owner,
            'test_payout': owner_payouts.test_allowed(streamer_id),
            'show_test': owner_payouts.test_allowed(streamer_id) or stripe_enabled}


def sales(conn, user_id, streamer_id, de, ate, pagina, situacao, is_owner=False):
    params = _params(conn, user_id, streamer_id, de, ate, is_owner)
    params.update(pagina=PAGE_SIZE * (pagina - 1), limit=PAGE_SIZE, situacao=situacao)
    base = _facts_sql()
    condition = "where (%(situacao)s::text is null or situacao=%(situacao)s)"
    count = one(conn, base + f' select count(*) n from facts {condition}', params)['n']
    rows = all_(conn, base + f''' select data, jogo, cupom, comissao_centavos, origem, situacao,
        case when situacao in ('retida','cancelada') then coalesce(motivo,'Aguardando liberação.') end motivo
        from facts {condition} order by data desc, id desc limit %(limit)s offset %(pagina)s''', params)
    return {'itens': rows, 'pagina': pagina, 'limite': PAGE_SIZE, 'total': count}


def summary(conn, user_id, streamer_id, de, ate, is_owner=False):
    params = _params(conn, user_id, streamer_id, de, ate, is_owner)
    base = _facts_sql()
    totals = all_(conn, base + ''' select origem,
        coalesce(sum(comissao_centavos) filter (where situacao='liberada'),0) disponivel_centavos,
        coalesce(sum(comissao_centavos) filter (where situacao='retida' and commission_status='eligible'
             and waiting_seven and ended_at <= %(cutoff)s),0) aguardando_7_dias_centavos,
        coalesce(sum(comissao_centavos) filter (where situacao='retida' and commission_status='eligible'
             and waiting_safe and ended_at > %(cutoff)s),0) aguardando_24_horas_centavos,
        coalesce(sum(comissao_centavos) filter (where situacao='retida' and not coalesce(
             (commission_status='eligible' and ((waiting_safe and ended_at > %(cutoff)s) or
              (waiting_seven and ended_at <= %(cutoff)s))),false)),0) retido_centavos,
        coalesce(sum(case when commission_status='paid' then comissao_centavos
                          when stripe then stripe_enviado_centavos else 0 end),0)::bigint enviado_centavos
        from facts group by origem''', params)
    grouped = all_(conn, base + ''' select origem, dia, jogo, situacao,
        count(*)::int quantidade, count(*) filter (where redemption_status='redeemed')::int usos,
        sum(case when situacao='cancelada' then 0 else comissao_centavos end)::bigint centavos
        from facts group by origem, dia, jogo, situacao order by origem, dia, jogo, situacao''', params)
    coupon = one(conn, '''select c.code, s.commission_bps
        from streamers s left join coupons c on c.streamer_id=s.id and c.active
        where s.id=%s and s.user_id=%s''', (streamer_id, user_id))
    empty = {'disponivel_centavos': 0, 'aguardando_7_dias_centavos': 0, 'aguardando_24_horas_centavos': 0,
             'retido_centavos': 0, 'enviado_centavos': 0}
    by_origin = {name: dict(empty) for name in ('real', 'teste', 'indefinida')}
    for row in totals:
        by_origin[row.pop('origem')] = row
    # Dívidas são por pessoa, não por perfil: nunca atribuir a dívida conjunta somente aos cupons.
    debt = one(conn, '''select coalesce(bool_or(r.owner_cents>0),false) shared,
        coalesce(sum(greatest(0, r.owner_cents+r.streamer_cents -
            coalesce((select sum(o.cents) from stripe_debt_offsets o join stripe_transfers t on t.id=o.transfer_id
                       where o.recovery_id=r.id and t.status in ('sending','created','offset')),0))),0)::bigint valor
        from stripe_recoveries r where r.recipient_user_id=%s and r.status='debt' ''', (user_id,)) if params['stripe_enabled'] else {'valor': 0, 'shared': False}
    by_origin['teste']['divida_centavos'] = debt['valor']
    for origin, values in by_origin.items():
        values['disponivel_bruto'] = values['disponivel_centavos']
        values['divida_em_aberto'] = debt['valor'] if origin == 'teste' else 0
    shared = bool(is_owner or debt['shared'])
    notice = None
    if debt['valor']:
        notice = ('A dívida é compartilhada com o aluguel e pode ser abatida no próximo lote, conforme o valor disponível.'
                  if shared else 'A dívida pode ser abatida no próximo lote, conforme o valor disponível.')
    # A consulta agrupa no banco; as séries não carregam linhas individuais de venda.
    daily, monthly, games, states = {}, {}, {}, {}
    if coupon is not None:
        coupon['usos'] = {name: 0 for name in by_origin}
    for row in grouped:
        origin, day, game, state = row['origem'], row['dia'], row['jogo'], row['situacao']
        if coupon is not None:
            coupon['usos'][origin] += row['usos']
        for dest, key in ((daily, (origin, day.isoformat())), (monthly, (origin, day.strftime('%Y-%m'))),
                          (games, (origin, game)), (states, (origin, state))):
            entry = dest.setdefault(key, {'quantidade': 0, 'centavos': 0})
            entry['quantidade'] += row['quantidade']
            entry['centavos'] += row['centavos']
    def serialize(data, field):
        return [{'origem': key[0], field: key[1], **value} for key, value in data.items()]
    return {'totais': by_origin, 'divida_compartilhada': shared,
            'abatimento_proximo_lote': bool(debt['valor']), 'aviso_abatimento': notice,
            'cupom': coupon, 'por_dia': serialize(daily, 'dia'),
            'por_mes': serialize(monthly, 'mes'), 'por_jogo': serialize(games, 'jogo'),
            'por_situacao': serialize(states, 'situacao')}


def payouts(conn, user_id, streamer_id, pagina, is_owner):
    stripe_enabled = _stripe_visible(conn, user_id, streamer_id)
    show_test = owner_payouts.test_allowed(streamer_id) or stripe_enabled
    params = {'user': user_id, 'streamer': streamer_id, 'test': show_test, 'stripe': stripe_enabled,
              'owner': is_owner, 'limit': PAGE_SIZE, 'offset': (pagina - 1) * PAGE_SIZE}
    test = owner_payouts.TEST_ONLY_SETTLEMENT
    base = f'''with recursive items as (
        select i.batch_id, i.payment_id, p.reservation_id, sp.streamer_cents,
               greatest(0,sp.total_cents-sp.refunded_cents) kept
        from stripe_batch_items i join stripe_splits sp on sp.payment_id=i.payment_id
        join payments p on p.id=i.payment_id
        join coupon_redemptions cr on cr.reservation_id=p.reservation_id
        join streamers sm on sm.id=cr.streamer_id and sm.user_id=%(user)s
        where %(stripe)s and p.provider='stripe' and p.provider_environment='test' and p.status='approved'
          and cr.streamer_id=%(streamer)s and sp.streamer_user_id=%(user)s
          and i.status='held' and sp.streamer_cents>0
          and not exists (select 1 from stripe_batch_items newer
              join stripe_batches nb on nb.id=newer.batch_id join stripe_batches cb on cb.id=i.batch_id
              where newer.payment_id=i.payment_id and nb.slot>cb.slot)
          and not exists (select 1 from streamer_commissions st
                          where st.reservation_id=p.reservation_id and st.status='paid')
          and not exists (select 1 from stripe_transfers t where t.payment_id=i.payment_id
                          and t.streamer_cents>0 and t.status in ('created','offset'))
    ), chain(root,id) as (
        select distinct reservation_id,reservation_id from items
        union select chain.root,r.id from reservations r join chain on r.rescheduled_from=chain.id
    ), held as (
        select i.batch_id, sum(least(i.streamer_cents, greatest(0, i.kept -
             coalesce((select sum(t.owner_cents+t.streamer_cents) from stripe_transfers t
                       where t.payment_id=i.payment_id and t.status in ('created','offset')),0) -
             case when exists (select 1 from stripe_transfers t where t.payment_id=i.payment_id
                       and t.owner_cents>0 and t.status in ('created','offset')) then 0 else
               coalesce((select sum(o.owner_cents) from owner_settlements o join chain ch on ch.id=o.reservation_id
                    where ch.root=i.reservation_id and o.status not in ('cancelled','rejected','paid')),0) end)))::bigint valor
        from items i group by i.batch_id
    ), transfers as (
        select t.batch_id, sum(t.streamer_cents)::bigint bruto, sum(t.offset_cents)::bigint abatido,
               bool_or(t.owner_cents>0) misto,
               sum(coalesce((select sum(rec.streamer_cents) from stripe_recoveries rec
                              where rec.transfer_id=t.id and rec.status='reversed'),0))::bigint revertido,
               sum(t.owner_cents+t.streamer_cents-t.offset_cents)::bigint liquido
        from stripe_transfers t join payments p on p.id=t.payment_id
        join coupon_redemptions cr on cr.reservation_id=p.reservation_id
        join streamers sm on sm.id=cr.streamer_id and sm.user_id=%(user)s
        where %(stripe)s and p.provider='stripe' and p.provider_environment='test'
          and cr.streamer_id=%(streamer)s and t.recipient_user_id=%(user)s
          and t.streamer_cents>0 and t.status in ('created','offset') group by t.batch_id
    ), rows as (
        select (p.paid_on::timestamp at time zone 'America/Fortaleza') data, p.paid_on data_pix,
               'pix'::text tipo, null::timestamptz lote,
               p.amount_cents::bigint enviado_centavos, 0::bigint abatido_centavos,
               0::bigint retido_centavos, 0::bigint revertido_centavos, null::bigint liquido_transferencia_centavos,
               false abatimento_compartilhado, 'enviado'::text situacao,
               case when exists (select 1 from streamer_commissions st where st.payout_id=p.id and {test})
                    then 'teste' when exists (select 1 from streamer_commissions st where st.payout_id=p.id
                     and {owner_payouts.LIVE_ORIGIN_SETTLEMENT}) then 'real' else 'indefinida' end origem, p.id ordenacao
        from streamer_payouts p join streamers sm on sm.id=p.streamer_id and sm.user_id=%(user)s
        where p.streamer_id=%(streamer)s and (%(test)s or not exists
          (select 1 from streamer_commissions st where st.payout_id=p.id and {test}))
          and (%(stripe)s or not exists (select 1 from streamer_commissions st
            join payments pp on pp.reservation_id=st.reservation_id
            where st.payout_id=p.id and pp.provider='stripe'))
          and not exists (select 1 from streamer_commissions st join payments pp on pp.reservation_id=st.reservation_id
            where st.payout_id=p.id and pp.provider='stripe' and pp.provider_environment is distinct from 'test')
        union all
        select coalesce(b.finished_at,b.slot), null::date, 'stripe', b.slot,
               case when %(owner)s or coalesce(t.misto,false) then coalesce(t.bruto,0)
                    else coalesce(t.bruto-t.abatido,0) end,
               coalesce(t.abatido,0), coalesce(h.valor,0), coalesce(t.revertido,0), t.liquido, (%(owner)s or coalesce(t.misto,false)),
               case when coalesce(h.valor,0)>0 then 'retido' else 'enviado' end, 'teste', b.id
        from stripe_batches b left join transfers t on t.batch_id=b.id
        left join held h on h.batch_id=b.id where t.batch_id is not null or h.batch_id is not null
        union all
        select t.created_at, null::date, 'stripe', null::timestamptz,
               case when %(owner)s or t.owner_cents>0 then t.streamer_cents else t.streamer_cents-t.offset_cents end,
               t.offset_cents, 0, coalesce((select sum(rec.streamer_cents) from stripe_recoveries rec
                   where rec.transfer_id=t.id and rec.status='reversed'),0)::bigint,
               t.owner_cents+t.streamer_cents-t.offset_cents, (%(owner)s or t.owner_cents>0),
               'enviado', 'teste', t.id
        from stripe_transfers t join payments p on p.id=t.payment_id
        join coupon_redemptions cr on cr.reservation_id=p.reservation_id
        join streamers sm on sm.id=cr.streamer_id and sm.user_id=%(user)s
        where %(stripe)s and p.provider='stripe' and p.provider_environment='test'
          and cr.streamer_id=%(streamer)s and t.recipient_user_id=%(user)s
          and t.streamer_cents>0 and t.status in ('created','offset') and t.batch_id is null
    )'''
    total = one(conn, base + ' select count(*) n from rows', params)['n']
    rows = all_(conn, base + ''' select data,data_pix,tipo,lote,enviado_centavos,abatido_centavos,retido_centavos,revertido_centavos,
          liquido_transferencia_centavos,abatimento_compartilhado,situacao,origem from rows
          order by data desc, ordenacao desc limit %(limit)s offset %(offset)s''', params)
    return {'itens': rows, 'pagina': pagina, 'limite': PAGE_SIZE, 'total': total}
