"""Permissões e validação dos parâmetros de análise de retenção."""
import pytest
import psycopg
from pathlib import Path
from datetime import timedelta

from conftest import Api, admin_api, login, make_user
from app.core.db import all_, insert, one, tx
from psycopg.types.json import Jsonb
from app.services import payments
from app.core import timeutil
from test_card499_streamers import _buy, _commission, _payment, _play, _setup


@pytest.mark.parametrize('key,value', [
    ('streamer_review_days', 10),
    ('streamer_review_external_days', 30),
    ('streamer_review_day_type', 'business'),
    ('streamer_review_external_day_type', 'calendar'),
    ('streamer_review_holidays', ['2027-01-01']),
    ('streamer_review_auto_release_enabled', False),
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
    ('streamer_review_external_day_type', 'invalid'),
    ('streamer_review_holidays', ['2027-02-30']),
    ('streamer_review_holidays', ['2027-01-01', '2027-01-01']),
])
def test_valores_invalidos(world, key, value):
    superadmin, _ = admin_api('super683invalid')
    assert superadmin.put(f'/admin/settings/{key}', json={'value': value, 'reason': 'Teste válido'}).status_code == 422


def test_interruptor_exige_superadmin_com_mfa_recente_e_audita_valor_anterior(world):
    staff, _ = admin_api('admin683gate', role='admin')
    boss, user = admin_api('super683gate')
    url = '/admin/settings/streamer_review_auto_release_enabled'
    body = {'value': True, 'reason': 'Alteração autorizada'}
    assert staff.put(url, json=body).status_code == 403
    with tx() as conn:
        conn.execute('update auth_sessions set mfa_verified_at=%s where user_id=%s',
                     (timeutil.now() - timedelta(minutes=11), user['id']))
    assert boss.put(url, json=body).status_code == 403
    with tx() as conn:
        conn.execute('update auth_sessions set mfa_verified_at=%s where user_id=%s', (timeutil.now(), user['id']))
    assert boss.put(url, json=body).status_code == 200
    with tx() as conn:
        row = one(conn, "select details from audit_logs where action='settings.changed' and record_id='streamer_review_auto_release_enabled' order by id desc limit 1")
    assert row['details']['previous_value'] is False and row['details']['value'] is True
    with tx() as conn:
        insert(conn, 'user_permissions', {'user_id': user['id'], 'overrides': Jsonb({'level:superadmin': False})})
    assert boss.put(url, json={'value': False, 'reason': 'Alteração autorizada'}).status_code == 403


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
    assert admin.post(url, json={'reason': 'cur', 'idempotency_key': 'chave-683'}).status_code == 422
    body = {'reason': 'Atraso apurado pela equipe', 'idempotency_key': 'chave-683'}
    first = admin.post(url, json=body)
    assert first.status_code == 200
    assert admin.post(url, json=body).json() == first.json()
    assert admin.post(url, json={**body, 'reason': 'Outro atraso'}).status_code == 409
    with tx() as conn:
        after = one(conn, 'select * from streamer_review_holds where id=%s', (before['id'],))
        history = all_(conn, 'select event, actor_user_id from streamer_review_history where hold_id=%s order by occurred_at, event', (before['id'],))
    assert before == after
    assert {row['event'] for row in history} == {'held', 'reason_changed', 'platform_delay'}
    assert next(row for row in history if row['event'] == 'platform_delay')['actor_user_id'] is not None


def test_contestacao_com_causa_prioritaria_e_feriados_congelados(world, freeze):
    admin, _ = _setup(world, freeze)
    player, rid, _ = _buy(world, freeze)
    _play(freeze, player, rid)
    setting = '/admin/settings/streamer_review_holidays'
    assert admin.put(setting, json={'value': ['2027-01-01'], 'reason': 'Calendário nacional'}).status_code == 200
    commission = _commission(rid)
    with tx() as conn:
        actor = one(conn, "select id from users where username='chefe_st'")
    with tx(actor['id']) as conn:
        conn.execute("update payments set status='charged_back' where reservation_id=%s", (rid,))
        conn.execute("update streamer_commissions set status='held', hold_reason='Incidente aberto' where id=%s", (commission['id'],))
        hold = one(conn, 'select * from streamer_review_holds where commission_id=%s', (commission['id'],))
        event = one(conn, "select actor_user_id from streamer_review_history where hold_id=%s and event='held'", (hold['id'],))
    assert hold['original_basis'] == 'bank_dispute'
    assert hold['original_holidays'] == ['2027-01-01']
    assert str(event['actor_user_id']) == str(actor['id'])
    assert admin.put(setting, json={'value': ['2027-04-21'], 'reason': 'Calendário atualizado'}).status_code == 200
    with tx(actor['id']) as conn:
        conn.execute("update streamer_commissions set hold_reason='Cancelamento pendente' where id=%s", (commission['id'],))
        changed = one(conn, 'select * from streamer_review_holds where id=%s', (hold['id'],))
        event = one(conn, "select actor_user_id from streamer_review_history where hold_id=%s and event='reason_changed'", (hold['id'],))
    assert changed == hold
    assert str(event['actor_user_id']) == str(actor['id'])
    assert login(make_user('streamer683')).post(f"/admin/streamers/commissions/{commission['id']}/platform-delay", json={
        'reason': 'Atraso da plataforma', 'idempotency_key': 'request-683'}).status_code == 403


def test_atribuicao_exige_comissao_retida(world, freeze):
    admin, _ = _setup(world, freeze)
    player, rid, _ = _buy(world, freeze)
    _play(freeze, player, rid)
    commission = _commission(rid)
    body = {'reason': 'Atraso da plataforma', 'idempotency_key': 'request-683'}
    assert admin.post(f"/admin/streamers/commissions/{commission['id']}/platform-delay", json=body).status_code == 409
    assert admin.post('/admin/streamers/commissions/00000000-0000-0000-0000-000000000001/platform-delay', json=body).status_code == 404
    url = f"/admin/streamers/commissions/{commission['id']}/platform-delay"
    assert Api().post(url, json=body).status_code in (401, 403)
    limited, user = admin_api('admin683restrito', role='admin')
    with tx() as conn:
        insert(conn, 'user_permissions', {'user_id': user['id'], 'overrides': Jsonb({'menu:financeiro': False})})
    assert limited.post(url, json=body).status_code == 403


def test_historico_e_prazo_original_sao_imutaveis(world, freeze):
    _setup(world, freeze)
    player, rid, _ = _buy(world, freeze)
    _play(freeze, player, rid)
    commission = _commission(rid)
    with tx() as conn:
        conn.execute("update streamer_commissions set status='held',hold_reason='Análise' where id=%s", (commission['id'],))
        hold = one(conn, 'select id from streamer_review_holds where commission_id=%s', (commission['id'],))
    for sql in ('update streamer_review_holds set original_days=1 where id=%s',
                'delete from streamer_review_holds where id=%s',
                'delete from streamer_review_history where hold_id=%s',
                "update streamer_review_history set reason='alterado' where hold_id=%s"):
        with pytest.raises(psycopg.Error), tx() as conn:
            conn.execute(sql, (hold['id'],))


@pytest.mark.parametrize('status', ['eligible', 'rejected', 'cancelled', 'paid'])
def test_fechamento_preserva_ator_e_dados_originais(world, freeze, status):
    admin, _ = _setup(world, freeze)
    player, rid, _ = _buy(world, freeze)
    _play(freeze, player, rid)
    commission = _commission(rid)
    with tx() as conn:
        actor = one(conn, "select id from users where username='chefe_st'")
    with tx(actor['id']) as conn:
        conn.execute("update streamer_commissions set status='held',hold_reason='Análise' where id=%s", (commission['id'],))
    body = {'reason': 'Atraso da plataforma', 'idempotency_key': 'request-683'}
    url = f"/admin/streamers/commissions/{commission['id']}/platform-delay"
    first = admin.post(url, json=body)
    assert first.status_code == 200
    with tx(actor['id']) as conn:
        if status == 'paid':
            payout = insert(conn, 'streamer_payouts', {'streamer_id': commission['streamer_id'],
                'amount_cents': commission['amount_cents'], 'destination_masked': 'teste', 'paid_on': '2027-01-01',
                'paid_by': actor['id'], 'idempotency_key': 'repasse-683'})
            conn.execute('update streamer_commissions set status=%s, payout_id=%s where id=%s', (status, payout['id'], commission['id']))
        else:
            conn.execute('update streamer_commissions set status=%s where id=%s', (status, commission['id']))
        hold = one(conn, 'select * from streamer_review_holds where commission_id=%s', (commission['id'],))
        event = one(conn, "select * from streamer_review_history where hold_id=%s and event='closed'", (hold['id'],))
    assert hold['end_status'] == status and hold['ended_at'] is not None
    assert str(event['actor_user_id']) == str(actor['id'])
    assert admin.post(url, json=body).json() == first.json()


def test_backfill_classifica_contestacao_com_causa_prioritaria(world, freeze):
    admin, _ = _setup(world, freeze)
    player, rid, _ = _buy(world, freeze)
    _play(freeze, player, rid)
    commission = _commission(rid)
    assert admin.put('/admin/settings/streamer_review_holidays', json={
        'value': ['2027-01-01'], 'reason': 'Calendário nacional'}).status_code == 200
    with tx() as conn:
        conn.execute("update payments set status='charged_back' where reservation_id=%s", (rid,))
        conn.execute("update streamer_commissions set status='held',hold_reason='Incidente aberto' where id=%s", (commission['id'],))
    sql = (Path(__file__).resolve().parents[1] / 'migrations/153_card683_retencao_analise.sql').read_text(encoding='utf-8-sig')
    class Rollback(Exception):
        pass
    with pytest.raises(Rollback), tx() as conn:
        conn.execute('drop table streamer_review_history, streamer_review_holds cascade')
        conn.execute('drop function streamer_review_open(uuid,text,timestamptz), streamer_review_track(), streamer_review_protect_original(), streamer_review_history_immutable() cascade')
        conn.execute(sql)
        hold = one(conn, 'select * from streamer_review_holds where commission_id=%s', (commission['id'],))
        assert hold['original_basis'] == 'bank_dispute'
        assert hold['original_holidays'] == ['2027-01-01']
        assert hold['held_at'] is not None
        raise Rollback()
