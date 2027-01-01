"""Permissões e validação dos parâmetros de análise de retenção."""
import pytest

from conftest import admin_api
from app.core.db import all_, one, tx
from app.services import payments
from test_card499_streamers import _buy, _commission, _payment, _play, _setup


@pytest.mark.parametrize('key,value', [
    ('streamer_review_days', 10),
    ('streamer_review_external_days', 30),
    ('streamer_review_day_type', 'business'),
    ('streamer_review_external_day_type', 'calendar'),
    ('streamer_review_holidays', ['2027-01-01']),
])
def test_apenas_superadmin_altera(world, key, value):
    admin, _ = admin_api('admin683', role='admin')
    superadmin, _ = admin_api('super683')
    body = {'value': value, 'reason': 'Configuração aprovada'}
    assert admin.put(f'/admin/settings/{key}', json=body).status_code == 403
    assert superadmin.put(f'/admin/settings/{key}', json=body).status_code == 200
    assert key not in admin.get('/admin/settings').json()['values']
    assert superadmin.get('/admin/settings').json()['values'][key] == value


@pytest.mark.parametrize('key,value', [
    ('streamer_review_days', True),
    ('streamer_review_external_days', 0),
    ('streamer_review_day_type', 'invalid'),
    ('streamer_review_holidays', ['2027-02-30']),
    ('streamer_review_holidays', ['2027-01-01', '2027-01-01']),
])
def test_valores_invalidos(world, key, value):
    superadmin, _ = admin_api('super683invalid')
    assert superadmin.put(f'/admin/settings/{key}', json={'value': value, 'reason': 'Teste válido'}).status_code == 422


def test_historico_mantem_inicio_e_prazo_e_registra_atribuicao(world, freeze):
    admin, _ = _setup(world, freeze)
    player, rid, _ = _buy(world, freeze)
    _play(freeze, player, rid)
    with tx() as conn:
        payments.apply_status(conn, _payment(rid)['id'], 'charged_back', 'webhook')
    commission = _commission(rid)
    with tx() as conn:
        before = one(conn, 'select * from streamer_review_holds where commission_id=%s', (commission['id'],))
        conn.execute('update streamer_commissions set hold_reason=%s where id=%s', ('Outra causa', commission['id']))
    assert before['original_basis'] == 'bank_dispute'
    assert (before['original_days'], before['original_day_type']) == (10, 'business')
    assert (before['original_external_days'], before['original_external_day_type']) == (30, 'calendar')
    url = f"/admin/streamers/commissions/{commission['id']}/platform-delay"
    assert admin.post(url, json={'reason': 'cur'}).status_code == 422
    assert admin.post(url, json={'reason': 'Atraso apurado pela equipe'}).status_code == 200
    with tx() as conn:
        after = one(conn, 'select * from streamer_review_holds where id=%s', (before['id'],))
        history = all_(conn, 'select event, actor_user_id from streamer_review_history where hold_id=%s order by occurred_at, event', (before['id'],))
    assert before == after
    assert {row['event'] for row in history} == {'held', 'reason_changed', 'platform_delay'}
    assert next(row for row in history if row['event'] == 'platform_delay')['actor_user_id'] is not None
