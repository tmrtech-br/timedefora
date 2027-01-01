"""Card 678: estorno pendente ou falho impede uso de reposição."""
import pytest

from app.core.db import insert, one, tx
from app.services import preparation
from conftest import at
from test_recuperacao import _falhou


@pytest.mark.parametrize('status', ['requested', 'processing', 'failed'])
def test_estorno_da_venda_original_bloqueia_antes_do_preparo(world, freeze, monkeypatch, status):
    api, original = _falhou(world, freeze, 'card678_' + status)
    response = api.post(f'/reservations/{original}/reschedule', json={})
    assert response.status_code == 200, response.text
    replacement = response.json()['reservation_id']
    with tx() as conn:
        payment = one(conn, 'select * from payments where reservation_id=%s', (original,))
        insert(conn, 'refunds', {'payment_id': payment['id'], 'reservation_id': original,
                                 'amount_cents': 1, 'reason': 'Teste de estorno', 'status': status})
        start = one(conn, 'select starts_at from reservations where id=%s', (replacement,))['starts_at']
    freeze(start)
    calls = []
    monkeypatch.setattr(preparation, 'ensure_now', lambda rid: calls.append(rid) or 'ready')
    joined = api.post(f'/reservations/{replacement}/join', json={'input_device': 'gamepad'})
    assert joined.status_code == 409, joined.text
    assert not calls
