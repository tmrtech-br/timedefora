"""Card 484: a fila de revisão carregada em lote devolve o mesmo resultado e não consulta linha a linha."""
from uuid import uuid4

from psycopg.types.json import Jsonb

from app.core.db import insert, one, tx
from app.services import owner_settlements
from conftest import at, make_user

OPEN = 'Há incidente aberto ou sem responsabilidade definida; resolva o incidente antes de liberar.'
RENTER = 'Incidente com responsabilidade impeditiva; não é possível liberar.'
PENDING = 'Há estorno ou cancelamento pendente; aguarde a conclusão antes de liberar.'
CHARGEBACK = 'Há contestação (chargeback) no pagamento; não é possível liberar.'
TEST = 'Origem de teste ou simulação nunca pode ser liberada para pagamento real.'
CHECK = 'Origem a conferir (sem pagamento real comprovado) não pode ser liberada para pagamento real.'
BUSY = 'Já existe repasse em processamento ou pago para esta apuração.'
BUSY_REJECT = ('Não é possível rejeitar: já existe repasse em processamento ou pago. '
               'Use o fluxo de reconciliação.')
NOT_HELD = 'Somente apurações retidas podem ser liberadas.'
MANUAL = 'Apuração retida para revisão humana.'
S = owner_settlements

# Na ordem da fila: (cenário, causa, motivo, origem, repasse, bloqueio de liberação, bloqueio de rejeição)
EXPECTED = [
    ('fim_anormal', 'session_end_review', S.SESSION_END_HOLD_REASON, 'real', None, None, None),
    ('fim_anormal_liberado', 'manual_hold', MANUAL, 'real', None, None, None),
    ('incidente_aberto', 'open_incident', S.OPEN_INCIDENT_HOLD_REASON, 'real', None, OPEN, None),
    ('culpa_do_jogador', 'manual_hold', MANUAL, 'real', None, RENTER, None),
    ('estorno_pendente', 'pending_refund', S.PENDING_REFUND_HOLD_REASON, 'real', None, PENDING, None),
    ('estorno_recusado', 'failed_refund', S.FAILED_REFUND_HOLD_REASON, 'real', None, None, None),
    ('estorno_recusado_liberado', 'manual_hold', 'Motivo gravado', 'real', None, None, None),
    ('estorno_recusado_coberto', 'manual_hold', MANUAL, 'real', None, None, None),
    ('chargeback', 'chargeback', S.CHARGEBACK_HOLD_REASON, 'real', None, CHARGEBACK, None),
    ('cancelamento_pedido', 'pending_cancellation', S.PENDING_CANCEL_HOLD_REASON, 'real', None, PENDING, None),
    ('cancelamento_aprovado_sem_estorno', 'pending_cancellation', S.PENDING_CANCEL_HOLD_REASON, 'real', None,
     PENDING, None),
    ('pagamento_de_teste', 'origin_test', S.ORIGIN_TEST_HOLD_REASON, 'test', None, TEST, None),
    ('cupom_simulado', 'full_coupon', S.FULL_COUPON_HOLD_REASON, 'test', None, TEST, None),
    ('cupom_real', 'full_coupon', S.FULL_COUPON_HOLD_REASON, 'coupon', None, None, None),
    ('cupom_antigo', 'full_coupon', S.FULL_COUPON_HOLD_REASON, 'check', None, CHECK, None),
    ('sem_pagamento', 'missing_payment', S.MISSING_PAYMENT_HOLD_REASON, 'check', None, CHECK, None),
    ('elegivel_sem_pagamento', 'missing_payment', S.MISSING_PAYMENT_HOLD_REASON, 'check', None, NOT_HELD, None),
    ('repasse_em_envio', 'manual_hold', MANUAL, 'real', 'processing', BUSY, BUSY_REJECT),
    ('repasse_cancelado', 'manual_hold', MANUAL, 'real', 'cancelled', None, None),
]
NAMES = [row[0] for row in EXPECTED]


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
            # Do mais novo ao mais antigo; os dois primeiros empatam e são ordenados pelo id.
            updated = at(2, 6, 60 - max(index, 1))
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
                'end_reason': 'failure' if name.startswith('fim_anormal') else 'time_up',
            })
            st = insert(conn, 'owner_settlements', {
                'session_id': session['id'], 'reservation_id': r['id'], 'owner_user_id': owner['id'],
                'base_cents': 1000, 'owner_share_bps': 3000, 'owner_cents': 300,
                'status': 'eligible' if name == 'elegivel_sem_pagamento' else 'held', 'updated_at': updated,
                'released_causes': ['session_end_review'] if name == 'fim_anormal_liberado' else [],
                'hold_reason': 'Motivo gravado' if name == 'estorno_recusado_liberado' else None,
            })
            ids[name] = {'id': st['id'], 'reservation_id': r['id'], 'reservation_code': r['code'],
                         'version': st['version'], 'session_ended_at': at(day, 8, 5), 'updated_at': updated}
            if free or name.endswith('sem_pagamento'):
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
                return insert(conn, 'refunds', {'payment_id': pm['id'], 'reservation_id': r['id'], 'amount_cents': cents,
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
            elif name == 'estorno_recusado_liberado':
                cause = f"failed_refund:{refund('failed', 100)['id']}"
                conn.execute('update owner_settlements set released_causes=%s, updated_at=%s where id=%s',
                             ([cause], updated, st['id']))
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
                insert(conn, 'owner_payouts', {  # o esquema permite um repasse por apuração
                    'settlement_id': st['id'], 'owner_user_id': owner['id'], 'amount_cents': 300,
                    'status': 'processing' if name == 'repasse_em_envio' else 'cancelled',
                    'scheduled_for': at(day, 9)})
    return ids


def test_fila_em_lote_devolve_todos_os_campos_na_ordem(world):
    seeded = _seed(world, NAMES)
    seeded[NAMES[0]]['updated_at'] = seeded[NAMES[1]]['updated_at']
    order = sorted(NAMES[:2], key=lambda n: seeded[n]['id']) + NAMES[2:]
    by_name = {row[0]: row[1:] for row in EXPECTED}
    expected = []
    for name in order:
        cause, reason, origin, payout, release_block, reject_block = by_name[name]
        expected.append({
            **seeded[name], 'owner_username': 'dono_c484', 'game': 'GTA VI', 'owner_cents': 300, 'base_cents': 1000,
            'status': 'eligible' if name == 'elegivel_sem_pagamento' else 'held', 'cause': cause,
            'hold_reason': reason, 'origin': origin, 'payout_status': payout,
            'can_release': release_block is None, 'release_block_reason': release_block,
            'can_reject': reject_block is None, 'reject_block_reason': reject_block,
        })
    with tx() as conn:
        assert owner_settlements.list_review_queue(conn) == expected


class _Counting:
    def __init__(self, conn):
        self.conn, self.calls = conn, 0

    def execute(self, *args, **kwargs):
        self.calls += 1
        return self.conn.execute(*args, **kwargs)


def test_fila_faz_o_mesmo_numero_de_consultas_para_qualquer_tamanho(world):
    _seed(world, NAMES)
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
