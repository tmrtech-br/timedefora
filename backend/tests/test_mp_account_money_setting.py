"""Parâmetro "Saldo ou cartões salvos no Mercado Pago": padrão só Pix, alteração auditada."""
import pytest

from app.config import settings
from app.core.db import one, tx
from app.services.payment_providers import MercadoPagoProvider
from conftest import admin_api, at, login, make_user, reserve
from test_card188_interruptor_pagamento import _live_credentials, _switch


@pytest.mark.parametrize('enabled', [None, True])
def test_setting_reaches_the_checkout_and_is_audited(world, freeze, monkeypatch, enabled):
    freeze(at(2, 8))
    _live_credentials(monkeypatch)
    seen = []
    monkeypatch.setattr(MercadoPagoProvider, 'create_checkout', lambda self, p, r, title, method: seen.append(
        self.allow_account_money) or {'preference_id': 'pref', 'checkout_url': 'https://mp.example/c'})
    if enabled:
        admin, _ = admin_api('saldo_mp_admin')
        response = admin.put('/admin/settings/mp_account_money_enabled',
                             json={'value': True, 'reason': 'dono liberou o saldo'})
        assert response.status_code == 200, response.text
        with tx() as conn:
            row = one(conn, "select reason, details from audit_logs where action='settings.changed' "
                            "and record_id='mp_account_money_enabled'")
        assert row['reason'] == 'dono liberou o saldo' and row['details'] == {'value': True}
    _switch(True)
    player = login(make_user('saldo_mp_player'))
    rid = reserve(player, world, 10, 'scheduled', at(2, 9)).json()['id']
    response = player.post(f'/reservations/{rid}/checkout', json={'method': 'pix'})
    assert response.status_code == 200, response.text
    assert seen == [bool(enabled)]
