"""Card 597 (S1b): Pix obrigatório também no repasse Stripe. Card 656: a comissão retida não expira mais."""
from datetime import timedelta

import pytest
from psycopg.types.json import Jsonb

from app import worker
from app.core.db import all_, one, tx
from app.services import legal, streamer_link, stripe_accounts

from conftest import admin_api, at, login
from test_card597_split import LATER, _account, _sale, _sql, _transfer, connect  # noqa: F401

START = at(2, 8) + timedelta(days=7)        # venda aprovada em 02/12: pagável 7 dias depois
NO_PIX = 'update streamers set destination_enc=null, destination_masked=null, pix_key_type=null'
KEY = '/admin/settings/streamer_retained_expiry_days'


def _accept(user_id, when=at(1, 0)):
    """Aceite da versão vigente, com o texto exibido naquele momento (prazo atual escrito nele)."""
    with tx() as conn:
        terms = streamer_link.current_terms(conn)
        conn.execute('delete from policy_acceptances where user_id=%s and policy_id=%s', (user_id, terms['id']))
        conn.execute('''insert into policy_acceptances(user_id, policy_id, context, details, accepted_at)
            values (%s,%s,'streamer_enrollment',%s,%s)''', (user_id, terms['id'], Jsonb({'body': terms['body']}), when))


@pytest.fixture(autouse=True)
def _keep_terms():
    """`policy_documents` não é limpa entre testes: desfaz as versões que a mudança de prazo publicar."""
    with tx() as conn:
        current = one(conn, "select id from policy_documents where kind='streamer_terms' and is_current")['id']
        known = [r['id'] for r in all_(conn, "select id from policy_documents where kind='streamer_terms'")]
    yield
    with tx() as conn:
        new = "select id from policy_documents where kind='streamer_terms' and not (id = any(%s))"
        conn.execute(f'delete from policy_acceptances where policy_id in ({new})', (known,))
        conn.execute("delete from policy_documents where kind='streamer_terms' and not (id = any(%s))", (known,))
        conn.execute('update policy_documents set is_current=true, frozen_retention_days=null where id=%s', (current,))


def _set(key, value):
    _sql('''insert into global_settings(key,value) values (%s,%s)
            on conflict (key) do update set value=excluded.value''', key, Jsonb(value))


def _one(query, *args):
    with tx() as conn:
        return one(conn, query, args)


def _commission():
    return _one('select * from streamer_commissions')


def _mails():
    with tx() as conn:
        return all_(conn, "select * from notification_deliveries where event_code='streamer_retention' "
                          "and channel='email' order by next_attempt_at")


def _no_account(sale, status='restricted'):
    sale.connect.capability[sale.account] = status
    _sql('update stripe_accounts set status=%s where user_id=%s', status, sale.person['id'])


def test_stripe_ativo_sem_pix_retem_so_a_parte_do_streamer_e_com_pix_paga(sale):
    saved = _one('select destination_enc, destination_masked, pix_key_type from streamers')
    _sql(NO_PIX)
    with tx() as conn:
        assert stripe_accounts.view(conn, sale.person['id'])['streamer_pix_required'] is True
    result = _transfer(sale)
    assert result.status_code == 200, result.text
    rows = {r['streamer_cents'] > 0: r for r in _all_transfers()}
    assert rows[False]['status'] == 'created' and rows[True]['status'] == 'held'
    assert rows[True]['hold_reason'] == 'sem_pix' and 'chave Pix' in result.text
    _sql('update streamers set destination_enc=%s, destination_masked=%s, pix_key_type=%s', *saved.values())
    assert _transfer(sale).status_code == 200
    assert {r['status'] for r in _all_transfers()} == {'created'}
    assert sum(r['streamer_cents'] for r in _all_transfers()) == 100


def _all_transfers():
    with tx() as conn:
        return all_(conn, 'select * from stripe_transfers')


@pytest.fixture
def sale(world, freeze, connect, monkeypatch):  # noqa: F811
    sale = _sale(world, freeze, monkeypatch, connect)
    _account(sale.owner, connect)
    sale.account = _account(sale.person, connect)
    sale.connect = connect
    # Situação herdada da regra antiga: parâmetro ligado, teste incluído e aceite dado.
    _set('streamer_retained_expiry_days', 90)
    _set('streamer_retained_expiry_since', at(1, 0).isoformat())
    _set('streamer_retained_expiry_test', True)
    _accept(sale.person['id'])
    _sql("update stripe_accounts set status='active'")
    return sale


def test_valor_retido_nao_expira_nem_avisa_perda_mesmo_com_o_parametro_antigo(sale, freeze):
    _no_account(sale)
    _sql(NO_PIX)
    for days in (30, 83, 90, 366, 2000):
        freeze(START + timedelta(days=days))
        worker.tick()
        assert _commission()['status'] == 'eligible', days
    assert _mails() == []
    assert not _one("select 1 from audit_logs where action='streamer.commission_expired'")


def test_venda_que_muda_durante_o_repasse_nao_e_enviada(sale, freeze, monkeypatch):
    real_sync = stripe_accounts.sync

    def sync(user_id):
        real_sync(user_id)
        if str(user_id) == str(sale.person['id']):       # entre a leitura da venda e a reserva do envio
            _sql("update streamer_commissions set status='cancelled'")

    monkeypatch.setattr(stripe_accounts, 'sync', sync)
    freeze(START + timedelta(days=90))
    boss, _ = admin_api('chefe_corrida')
    result = _transfer(sale, boss)
    assert result.status_code == 409 and result.json()['code'] == 'split_changed', result.text
    assert _all_transfers() == []


def test_expirada_no_historico_aparece_no_extrato_e_so_superadmin_devolve(sale):
    _sql("update streamer_commissions set status='expired', expired_at=now(), expired_reason='Regra antiga'")
    api = login(sale.person)
    row = api.get('/streamer/sales').json()['itens'][0]
    assert row['situacao'] == 'cancelada' and 'regra antiga' in row['motivo']
    cid = _commission()['id']
    staff, _ = admin_api('adm_s1b', role='admin')
    assert staff.post(f'/admin/streamers/commissions/{cid}/restore', json={'reason': 'Conferido'}).status_code == 403
    boss, _ = admin_api('super_s1b')
    report = boss.get('/admin/streamers/commissions/expired').json()
    assert report['total_cents'] + report['test_total_cents'] == 100
    assert boss.post(f'/admin/streamers/commissions/{cid}/restore', json={'reason': 'Conferido'}).status_code == 200
    row = _commission()
    assert row['status'] == 'eligible' and row['expired_at'] is None
    assert boss.post(f'/admin/streamers/commissions/{cid}/restore', json={'reason': 'Conferido'}).status_code == 409


def test_termos_dizem_que_o_valor_retido_nao_e_perdido(sale):
    with tx() as conn:
        body = streamer_link.current_terms(conn)['body']
    assert legal.STREAMER_RETENTION_RULE in body and '{' not in body
    assert 'deixa de ser devido' not in body and '90 dias' not in body


def test_parametro_so_aceita_zero_e_nao_publica_termos(world):
    from app.services.settings_store import get_settings
    with tx() as conn:
        assert get_settings(conn)['streamer_retained_expiry_days'] == 0
    _set('streamer_retained_expiry_days', 90)
    before = _one("select count(*) n from policy_documents where kind='streamer_terms'")['n']
    staff, _ = admin_api('adm_prazo', role='admin')
    assert staff.put(KEY, json={'value': 0, 'reason': 'Decisão do dono'}).status_code == 403
    boss, _ = admin_api('super_prazo')
    for value in (-1, 30, 90, 365):
        assert boss.put(KEY, json={'value': value, 'reason': 'Decisão do dono'}).status_code == 422, value
    assert boss.put(KEY, json={'value': 0, 'reason': 'Decisão do dono'}).status_code == 200
    assert _one("select count(*) n from policy_documents where kind='streamer_terms'")['n'] == before
