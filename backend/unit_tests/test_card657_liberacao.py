from unittest.mock import Mock

from app.services import streamer_commissions as sc


def test_liberar_ausencia_nova_retida_preserva_metade(monkeypatch):
    reservation = {'id': 'venda', 'price_cents': 1000, 'total_cents': 1000}
    row = {'id': 'comissao', 'reservation_id': 'venda', 'session_id': 'sessao', 'version': 1,
           'status': 'held', 'share_bps': 1000, 'released_causes': [], 'amount_cents': 50,
           'hold_reason': 'chargeback'}
    facts = {'refunded': 0, 'incidents': [], 'statuses': {'charged_back'}, 'replacement': None, 'pending_cancel': False}
    def one(conn, sql, params):
        if 'select reservation_id from streamer_commissions' in sql:
            return {'reservation_id': 'venda'}
        if 'from reservations' in sql:
            return reservation
        if 'select * from streamer_commissions where' in sql:
            return row
        if 'from streamer_commission_decisions' in sql:
            return None
        if 'from session_events where' in sql:   # card 660: marco dos termos já gravado
            return {'details': {'applies': True}}
        if 'from game_sessions' in sql:
            return {'id': 'sessao', 'reservation_id': 'venda', 'end_reason': 'no_show',
                    'absence_policy_657': 'absence_policy_657' in sql}
        if 'update streamer_commissions' in sql:
            return {**row, 'amount_cents': params[0], 'status': params[1]}
        raise AssertionError(sql)
    monkeypatch.setattr(sc, 'one', one)
    monkeypatch.setattr(sc, '_lock_sale', lambda *_: None)
    monkeypatch.setattr(sc, '_chain', lambda *_: ['venda'])
    monkeypatch.setattr(sc, '_facts', lambda *_: facts)
    monkeypatch.setattr(sc, 'insert', Mock())
    monkeypatch.setattr(sc, 'audit_event', Mock())
    monkeypatch.setattr(sc.owner_payouts, 'cancel_stale', Mock())
    from app.services import owner_settlements
    monkeypatch.setattr(owner_settlements, '_uncovered_failed_refunds', lambda *_: [])
    result = sc.decide(Mock(), 'comissao', action='release', actor_user_id='admin', reason='contestação resolvida',
                       expected_version=1, idempotency_key='chave-123456')
    assert (result['commission']['amount_cents'], result['commission']['status']) == (50, 'eligible')
