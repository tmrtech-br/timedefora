"""Card 484: a fila de revisão carregada em lote devolve o mesmo resultado e não consulta linha a linha."""
from uuid import uuid4

from psycopg.types.json import Jsonb

from app.core.db import insert, one, tx
from app.services import owner_settlements
from conftest import at, make_user

# cenário -> (causa, origem, pode liberar, pode rejeitar, situação do repasse)
EXPECTED = {
    'fim_anormal': ('session_end_review', 'real', True, True, None),
    'incidente_aberto': ('open_incident', 'real', False, True, None),
    'culpa_do_jogador': ('manual_hold', 'real', False, True, None),
    'estorno_pendente': ('pending_refund', 'real', False, True, None),
    'estorno_recusado': ('failed_refund', 'real', True, True, None),
    'estorno_recusado_coberto': ('manual_hold', 'real', True, True, None),
    'chargeback': ('chargeback', 'real', False, True, None),
    'cancelamento_pedido': ('pending_cancellation', 'real', False, True, None),
    'cancelamento_aprovado_sem_estorno': ('pending_cancellation', 'real', False, True, None),
    'pagamento_de_teste': ('origin_test', 'test', False, True, None),
    'cupom_simulado': ('full_coupon', 'test', False, True, None),
    'cupom_real': ('full_coupon', 'coupon', True, True, None),
    'cupom_antigo': ('full_coupon', 'check', False, True, None),
    'sem_pagamento': ('missing_payment', 'check', False, True, None),
    'repasse_em_envio': ('manual_hold', 'real', False, False, 'processing'),
    'repasse_cancelado': ('manual_hold', 'real', True, True, 'cancelled'),
}


def _seed(world, names):
    owner = make_user('dono_c484', roles=('client', 'owner'))
    player = make_user('jog_c484')
    ids = {}
    with tx() as conn:
        conn.execute("""insert into global_settings(key,value) values ('payments_real_since',%s)
            on conflict (key) do update set value=excluded.value""", (Jsonb(at(2, 7).isoformat()),))
        coupon = insert(conn, 'coupons', {'code': 'CEM_C484', 'discount_type': 'percent', 'discount_value': 100})
        for index, name in enumerate(names):
            day = 3 + index
            free = name.startswith('cupom')
            r = insert(conn, 'reservations', {
                'code': f'LP-{uuid4().hex[:6].upper()}', 'user_id': player['id'], 'owner_user_id': owner['id'],
                'console_id': world['console']['id'], 'game_id': world['game']['id'],
                'assignment_id': world['assignment']['id'], 'starts_at': at(day, 8), 'ends_at': at(day, 8, 10),
                'blocked_until': at(day, 8, 10), 'mode': 'scheduled', 'minutes': 10, 'price_cents': 1000,
                'discount_cents': 1000 if free else 0, 'total_cents': 0 if free else 1000, 'owner_share_bps': 3000,
                'coupon_id': coupon['id'] if free else None, 'status': 'completed',
                'created_at': at(2, 6) if name == 'cupom_antigo' else at(2, 8),
            })
            session = insert(conn, 'game_sessions', {
                'reservation_id': r['id'], 'console_id': world['console']['id'], 'user_id': player['id'],
                'status': 'ended', 'adapter_method': 'simulated' if name == 'cupom_simulado' else 'local_bridge',
                'contract_starts_at': at(day, 8), 'contract_ends_at': at(day, 8, 10), 'ended_at': at(day, 8, 5),
                'end_reason': 'failure' if name == 'fim_anormal' else 'time_up',
            })
            st = insert(conn, 'owner_settlements', {
                'session_id': session['id'], 'reservation_id': r['id'], 'owner_user_id': owner['id'],
                'base_cents': 1000, 'owner_share_bps': 3000, 'owner_cents': 300, 'status': 'held',
            })
            ids[name] = st['id']
            if free or name == 'sem_pagamento':
                continue
            test = name == 'pagamento_de_teste'
            pm = insert(conn, 'payments', {
                'reservation_id': r['id'], 'user_id': player['id'], 'amount_cents': 1000, 'method': 'pix',
                'provider': 'simulated' if test else 'mercadopago',
                'provider_environment': None if test else 'live',
                'status': 'charged_back' if name == 'chargeback' else 'approved', 'created_at': at(2, 8),
                'idempotency_key': str(uuid4()),
            })

            def refund(status, cents):
                insert(conn, 'refunds', {'payment_id': pm['id'], 'reservation_id': r['id'], 'amount_cents': cents,
                                         'status': status, 'reason': 'Card 484'})

            if name == 'incidente_aberto':
                insert(conn, 'service_incidents', {'reservation_id': r['id'], 'console_id': world['console']['id'],
                                                   'kind': 'stream_failure', 'description': 'Aberto'})
            elif name == 'culpa_do_jogador':
                insert(conn, 'service_incidents', {'reservation_id': r['id'], 'console_id': world['console']['id'],
                                                   'kind': 'stream_failure', 'description': 'Resolvido',
                                                   'resolved_at': at(day, 9), 'owner_fault': 'renter'})
            elif name == 'estorno_pendente':
                refund('processing', 100)
            elif name == 'estorno_recusado':
                refund('failed', 100)
            elif name == 'estorno_recusado_coberto':
                refund('failed', 100)
                refund('completed', 100)
                conn.execute("update refunds set created_at=clock_timestamp()-interval '1 hour' "
                             "where reservation_id=%s and status='failed'", (r['id'],))
            elif name.startswith('cancelamento'):
                insert(conn, 'cancellation_requests', {
                    'reservation_id': r['id'], 'user_id': player['id'], 'reason': 'Pedido',
                    'status': 'requested' if name == 'cancelamento_pedido' else 'approved'})
            elif name.startswith('repasse'):
                insert(conn, 'owner_payouts', {
                    'settlement_id': st['id'], 'owner_user_id': owner['id'], 'amount_cents': 300,
                    'status': 'processing' if name == 'repasse_em_envio' else 'cancelled',
                    'scheduled_for': at(day, 9)})
    return ids


def _summary(item):
    return item['cause'], item['origin'], item['can_release'], item['can_reject'], item['payout_status']


def test_fila_em_lote_classifica_cada_cenario(world):
    ids = _seed(world, list(EXPECTED))
    with tx() as conn:
        items = {i['id']: i for i in owner_settlements.list_review_queue(conn)}
    assert {name: _summary(items[sid]) for name, sid in ids.items()} == EXPECTED


class _Counting:
    def __init__(self, conn):
        self.conn, self.calls = conn, 0

    def execute(self, *args, **kwargs):
        self.calls += 1
        return self.conn.execute(*args, **kwargs)


def test_fila_faz_o_mesmo_numero_de_consultas_para_qualquer_tamanho(world):
    _seed(world, list(EXPECTED))
    with tx() as conn:
        counting = _Counting(conn)
        assert len(owner_settlements.list_review_queue(counting)) == len(EXPECTED)
    assert counting.calls <= 5


def test_fila_vazia_consulta_uma_vez(world):
    with tx() as conn:
        counting = _Counting(conn)
        assert owner_settlements.list_review_queue(counting) == []
        assert one(conn, 'select 1 x')['x'] == 1
    assert counting.calls == 1
