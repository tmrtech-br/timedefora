"""Card 479: estorno de pagamento de outro ambiente avisa a equipe uma vez e é retentado com espera."""
from app.config import settings
from app.core.db import one, tx
from app.services import payment_providers, payments

from test_card475_estorno_reserva import _paga


def _refund(rid_payment):
    with tx() as conn:
        rf = payments._request_refund(conn, rid_payment['id'], rid_payment['amount_cents'], 'Ambiente trocado', None)
        conn.execute("update payments set provider='mercadopago', provider_environment='live' where id=%s",
                     (rid_payment['id'],))
    return rf


def _row(rf):
    with tx() as conn:
        return one(conn, '''select *, extract(epoch from attempt_until - clock_timestamp()) wait
                            from refunds where id=%s''', (rf['id'],))


def _expire(rf):
    with tx() as conn:
        conn.execute("update refunds set attempt_until=clock_timestamp()-interval '1 second' where id=%s", (rf['id'],))


def test_outro_ambiente_avisa_uma_vez_e_espera_cada_vez_mais(world, freeze, monkeypatch):
    _, _, p = _paga(world, freeze, 'amb479')
    monkeypatch.setattr(settings, 'mp_env', 'test')
    alerts = []
    monkeypatch.setattr(payments.preparation, 'notify_staff', lambda *a, **kw: alerts.append((a, kw)))
    rf = _refund(p)

    payments.dispatch_refunds(p['id'])
    first = _row(rf)
    assert first['status'] == 'processing' and first['wait'] >= 299, first
    assert len(alerts) == 1
    assert 'ambiente' in alerts[0][0][2]['detalhe'].lower()
    assert alerts[0][1]['dedupe'] == f"refund-env-mismatch:{rf['id']}"

    with tx() as conn:
        conn.execute("update refunds set created_at=clock_timestamp()-interval '40 minutes' where id=%s", (rf['id'],))
    _expire(rf)
    payments.dispatch_refunds(p['id'])
    assert 2300 <= _row(rf)['wait'] <= 2500
    with tx() as conn:
        conn.execute("update refunds set created_at=clock_timestamp()-interval '5 days' where id=%s", (rf['id'],))
    _expire(rf)
    payments.dispatch_refunds(p['id'])
    assert _row(rf)['wait'] <= 3600, 'espera limitada a 1 hora'
    assert len(alerts) == 1, 'aviso só na primeira vez'


def test_ambiente_restaurado_conclui_o_estorno(world, freeze, monkeypatch):
    _, _, p = _paga(world, freeze, 'volta479')
    monkeypatch.setattr(settings, 'mp_env', 'test')
    monkeypatch.setattr(payments.preparation, 'notify_staff', lambda *a, **kw: None)
    rf = _refund(p)
    payments.dispatch_refunds(p['id'])
    monkeypatch.setattr(settings, 'mp_env', 'live')
    monkeypatch.setattr(payments, 'get_provider', lambda *a: payment_providers.SimulatedProvider())
    _expire(rf)
    payments.dispatch_refunds(p['id'])
    assert _row(rf)['status'] == 'completed'
