"""Card 597 (S1b): comissão retida por cadastro incompleto expira; Pix obrigatório também no repasse Stripe."""
from datetime import timedelta

import pytest
from psycopg.types.json import Jsonb

from app.core.db import all_, one, tx
from app.services import legal, streamer_link, streamer_retention, stripe_accounts

from conftest import admin_api, at, login
from test_card597_split import LATER, _account, _sale, _sql, _transfer, connect  # noqa: F401

START = at(2, 8) + timedelta(days=7)        # venda aprovada em 02/12: pagável 7 dias depois
NO_PIX = 'update streamers set destination_enc=null, destination_masked=null, pix_key_type=null'
SINCE = 'streamer_retained_expiry_since'


def _accept(user_id, when=at(1, 0)):
    """Aceite da versão vigente, com o texto exibido naquele momento (prazo atual escrito nele)."""
    with tx() as conn:
        terms = streamer_link.current_terms(conn)
        conn.execute('delete from policy_acceptances where user_id=%s and policy_id=%s', (user_id, terms['id']))
        conn.execute('''insert into policy_acceptances(user_id, policy_id, context, details, accepted_at)
            values (%s,%s,'streamer_enrollment',%s,%s)''', (user_id, terms['id'], Jsonb({'body': terms['body']}), when))


def _change_days(boss, value):
    r = boss.put('/admin/settings/streamer_retained_expiry_days', json={'value': value, 'reason': 'Decisão do dono'})
    assert r.status_code == 200, r.text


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


def _run(freeze, days, **extra):
    freeze(START + timedelta(days=days, **extra))
    return streamer_retention.run()


@pytest.fixture
def sale(world, freeze, connect, monkeypatch):  # noqa: F811
    sale = _sale(world, freeze, monkeypatch, connect)
    _account(sale.owner, connect)
    sale.account = _account(sale.person, connect)
    sale.connect = connect
    _set('streamer_retained_expiry_days', 90)     # desligado por padrão
    _set(SINCE, at(1, 0).isoformat())             # ligado antes da venda
    _accept(sale.person['id'])
    _sql("update stripe_accounts set status='active'")
    return sale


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
    assert _run_after_paid() == 0


def _all_transfers():
    with tx() as conn:
        return all_(conn, 'select * from stripe_transfers')


def _run_after_paid():
    """Valor já enviado nunca expira, mesmo que o cadastro deixe de estar completo."""
    _set('streamer_retained_expiry_test', True)
    _sql(NO_PIX)
    with tx() as conn:
        return len(all_(conn, f'select 1 from streamer_commissions st where {streamer_retention._scope(True)}'))


def test_comissao_de_teste_nao_expira_sem_o_dono_ligar_e_zero_desliga(sale, freeze):
    _no_account(sale)
    assert _run(freeze, 200) == 0 and _mails() == []
    _set('streamer_retained_expiry_test', True)
    _set('streamer_retained_expiry_days', 0)
    assert _run(freeze, 201) == 0 and _mails() == []
    assert _commission()['status'] == 'eligible'


def test_avisos_uma_vez_cada_e_expira_no_dia_90_nem_antes(sale, freeze):
    _no_account(sale)
    _set('streamer_retained_expiry_test', True)
    for day, expected in ((29, 0), (30, 1), (31, 1), (60, 2), (83, 3), (89, 3)):
        assert _run(freeze, day) == 0
        assert len(_mails()) == expected, day
    assert _run(freeze, 90, minutes=-1) == 0
    assert _run(freeze, 90) == 1
    row = _commission()
    assert row['status'] == 'expired' and row['expired_at'] and '90 dias' in row['expired_reason']
    assert len(_mails()) == 4 and 'R$' in _mails()[0]['payload']['aviso']
    assert _run(freeze, 91) == 0 and len(_mails()) == 4
    assert _one("select 1 from audit_logs where action='streamer.commission_expired'")
    # Cadastro completado depois não traz o valor de volta.
    sale.connect.capability[sale.account] = 'active'
    boss, _ = admin_api('chefe_depois')
    assert _transfer(sale, boss).status_code == 200
    assert sum(r['streamer_cents'] for r in _all_transfers()) == 0
    split = _one('select * from stripe_splits')
    assert split['streamer_cents'] == 0 and split['platform_cents'] == 900 - split['owner_cents']


def test_primeira_execucao_atrasada_avisa_e_espera_7_dias(sale, freeze):
    _no_account(sale)
    _set('streamer_retained_expiry_test', True)
    assert _run(freeze, 200) == 0 and len(_mails()) == 1
    assert _run(freeze, 206) == 0
    assert _run(freeze, 207) == 1


def test_cadastro_completo_reinicia_o_prazo(sale, freeze):
    _set('streamer_retained_expiry_test', True)
    assert _run(freeze, 85) == 0 and _mails() == []        # completo: só marca a data
    _no_account(sale)
    assert _run(freeze, 114) == 0 and _mails() == []
    assert _run(freeze, 115) == 0 and len(_mails()) == 1   # 30 dias depois da última vez completo


def test_venda_real_sem_pix_expira_e_so_superadmin_devolve(sale, freeze):
    _sql("update payments set provider='mercadopago', provider_environment='live'")
    _set('payments_real_since', at(1, 0).isoformat())
    _sql(NO_PIX)
    assert _run(freeze, 83) == 0 and _run(freeze, 90) == 1
    cid = _commission()['id']
    staff, _ = admin_api('adm_s1b', role='admin')
    assert staff.post(f'/admin/streamers/commissions/{cid}/restore', json={'reason': 'Conferido'}).status_code == 403
    boss, _ = admin_api('super_s1b')
    report = boss.get('/admin/streamers/commissions/expired').json()
    assert report['total_cents'] == 100 and report['test_total_cents'] == 0
    assert boss.post(f'/admin/streamers/commissions/{cid}/restore', json={'reason': 'Conferido'}).status_code == 200
    row = _commission()
    assert row['status'] == 'eligible' and row['expired_at'] is None
    assert boss.post(f'/admin/streamers/commissions/{cid}/restore', json={'reason': 'Conferido'}).status_code == 409
    assert _run(freeze, 119) == 0 and _commission()['status'] == 'eligible'


def test_retencao_por_analise_nao_expira(sale, freeze):
    _no_account(sale)
    _set('streamer_retained_expiry_test', True)
    _sql("update streamer_commissions set status='held', hold_reason='Incidente aberto'")
    assert _run(freeze, 200) == 0 and _mails() == []


def test_repasse_em_andamento_nao_paga_o_que_expirou(sale, freeze, monkeypatch):
    _no_account(sale)
    _set('streamer_retained_expiry_test', True)
    assert _run(freeze, 83) == 0
    sale.connect.capability[sale.account] = 'active'
    real_sync = stripe_accounts.sync

    def sync(user_id):
        real_sync(user_id)
        if str(user_id) == str(sale.person['id']):       # entre a leitura da venda e a reserva do envio
            _no_account(sale)
            assert streamer_retention.run() == 1
            sale.connect.capability[sale.account] = 'active'

    monkeypatch.setattr(stripe_accounts, 'sync', sync)
    freeze(START + timedelta(days=90))
    boss, _ = admin_api('chefe_corrida')
    result = _transfer(sale, boss)
    assert result.status_code == 409 and result.json()['code'] == 'split_changed', result.text
    assert _all_transfers() == []


def test_sem_conta_vinculada_ou_sem_aceite_nada_expira(sale, freeze):
    _no_account(sale)
    _set('streamer_retained_expiry_test', True)
    _sql('delete from policy_acceptances where user_id=%s', sale.person['id'])
    assert _run(freeze, 300) == 0 and _mails() == []                    # nunca aceitou
    _accept(sale.person['id'])
    _sql('update streamers set user_id=null, linked_at=null, linked_via=null')
    assert _run(freeze, 301) == 0 and _mails() == [] and _commission()['status'] == 'eligible'


def test_ligado_sem_data_comeca_a_contar_agora(sale, freeze):
    _no_account(sale)
    _set('streamer_retained_expiry_test', True)
    _sql('delete from global_settings where key=%s', SINCE)
    assert _run(freeze, 200) == 0 and _mails() == []
    assert _one('select value from global_settings where key=%s', SINCE)['value']
    assert _run(freeze, 229) == 0 and _mails() == []                    # conta de agora, não da venda
    assert _run(freeze, 230) == 0 and len(_mails()) == 1


@pytest.mark.parametrize('changes', [(37,), (0, 90)])
def test_mudar_ou_religar_o_prazo_publica_termos_e_recomeca(sale, freeze, changes):
    _no_account(sale)
    _set('streamer_retained_expiry_test', True)
    for day in (30, 60, 83):
        assert _run(freeze, day) == 0
    freeze(START + timedelta(days=85))
    boss, _ = admin_api('super_muda')
    for value in changes:
        _change_days(boss, value)
    freeze(START + timedelta(days=115))       # card 604: a versão nova só vale depois do prazo de aviso
    with tx() as conn:
        terms = streamer_link.current_terms(conn)
        assert terms['version'] != '1.3' and f'Se em {changes[-1]} dias' in terms['body']
        assert streamer_link.terms_pending(conn, sale.person['id'])
    days = changes[-1]
    before = len(_mails())
    assert _run(freeze, 85 + 200) == 0 and len(_mails()) == before       # aceite antigo não vale
    _accept(sale.person['id'], START + timedelta(days=300))
    assert _run(freeze, 300 + days - 7) == 0 and len(_mails()) == before + 1     # aviso novo, contado do aceite
    assert _run(freeze, 300 + days, minutes=-1) == 0
    assert _run(freeze, 300 + days) == 1


def test_nunca_retroativo_conta_de_quando_o_prazo_foi_ligado(sale, freeze):
    _no_account(sale)
    _set('streamer_retained_expiry_test', True)
    _set(SINCE, (START + timedelta(days=200)).isoformat())
    assert _run(freeze, 229) == 0 and _mails() == []
    assert _run(freeze, 230) == 0 and len(_mails()) == 1
    assert _run(freeze, 289) == 0 and _run(freeze, 290) == 0             # o último aviso atrasado dá mais 7 dias
    assert _run(freeze, 297) == 1


def test_venda_parada_em_analise_reinicia_o_prazo(sale, freeze):
    _no_account(sale)
    _set('streamer_retained_expiry_test', True)
    assert _run(freeze, 83) == 0
    _sql('''insert into stripe_divergences(transfer_id, payment_id, roles, amount_cents)
            select 'tr_analise', id, 'streamer', 100 from payments limit 1''')
    assert _run(freeze, 120) == 0
    _sql('delete from stripe_divergences')
    assert _run(freeze, 121) == 0 and _commission()['status'] == 'eligible'
    assert streamer_retention.run() == 0


def test_chave_pix_ilegivel_nao_expira(sale, freeze):
    _no_account(sale)
    _set('streamer_retained_expiry_test', True)
    _sql("update streamers set destination_enc='nao-decifra'")
    assert _run(freeze, 300) == 0 and _mails() == []


def test_termos_1_2_citam_o_prazo_real_e_pedem_novo_aceite(sale):
    with tx() as conn:
        terms = streamer_link.current_terms(conn)
        assert terms['version'] == '1.3' and 'Se em 90 dias' in terms['body'] and '{' not in terms['body']
        assert streamer_link.terms_pending(conn, sale.person['id']) is False    # o vínculo de teste já aceitou a atual
    assert 'continua retido' in legal.streamer_retention_rule({'streamer_retained_expiry_days': 0})


def test_expiracao_vem_desligada(world):
    from app.services.settings_store import get_settings
    with tx() as conn:
        assert get_settings(conn)['streamer_retained_expiry_days'] == 0
    assert streamer_retention.run() == 0


def test_prazo_so_muda_por_superadmin_com_valor_valido(world):
    staff, _ = admin_api('adm_prazo', role='admin')
    body = {'value': 60, 'reason': 'Decisão do dono'}
    assert staff.put('/admin/settings/streamer_retained_expiry_days', json=body).status_code == 403
    boss, _ = admin_api('super_prazo')
    assert boss.put('/admin/settings/streamer_retained_expiry_days', json=body).status_code == 200
    assert boss.put('/admin/settings/streamer_retained_expiry_days', json={**body, 'value': -1}).status_code == 422
