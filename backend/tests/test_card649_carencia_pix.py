"""Card 649: a carência do Pix após ativar o MFA é parâmetro crítico, só do superadministrador, de 1 a 720 horas."""
from app.core.db import one, tx

from conftest import admin_api

URL = '/admin/settings/streamer_pix_mfa_cooldown_hours'


def _set(api, value):
    return api.put(URL, json={'value': value, 'reason': 'Ajuste de segurança'})


def _stored():
    with tx() as conn:
        row = one(conn, "select value from global_settings where key='streamer_pix_mfa_cooldown_hours'")
    return row and row['value']


def test_so_superadmin_grava_a_carencia(world):
    before = _stored()
    for role in ('admin', 'operator'):
        api, _ = admin_api(f'{role}649', role=role)
        assert _set(api, 12).status_code == 403, role
    assert _stored() == before


def test_superadmin_grava_somente_inteiro_de_1_a_720(world):
    boss, _ = admin_api('super649')
    before = _stored()
    for value in (0, -1, 721, 1.5, '24', True, None):
        assert _set(boss, value).status_code == 422, repr(value)
    assert _stored() == before
    for value in (1, 720):
        assert _set(boss, value).status_code == 200, value
        assert _stored() == value
