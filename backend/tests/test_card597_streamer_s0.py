"""Card 597, pacote S0: correções das falhas atuais que atingem o streamer."""
from uuid import uuid4

import pytest

from app.core.db import all_, one, tx
from app.services import stripe_accounts, stripe_readiness

from conftest import admin_api, at, login, make_user
from test_card499_streamers import _buy, _coupon, _play, _setup, _streamer
from test_card584_repasse_teste import _enable, _pay_streamer, _streamer_sale
from test_card597_split import _account, _sale, _transfer, connect  # noqa: F401  (fixture)
from test_repasses import _real_sale


def _sql(query, *args):
    with tx() as conn:
        conn.execute(query, args)


def _one(query, *args):
    with tx() as conn:
        return one(conn, query, args)


def _commission_sale(world, freeze, *, real=True):
    """Venda jogada com o cupom de um streamer cujo e-mail é o de uma conta do site."""
    person = make_user('pessoa_s0')
    admin, streamer = _setup(world, freeze)
    assert admin.patch(f"/admin/streamers/{streamer['id']}", json={'email': person['email']}).status_code == 200
    player, rid, _ = _buy(world, freeze)
    _play(freeze, player, rid)
    if real:
        _real_sale(rid)
    return person, admin, streamer, rid


def _delete(api, person):
    return api.post('/me/deletion', json={'current_password': person['password'], 'confirmed': True,
                                          'idempotency_key': str(uuid4())})


# ---------------------------------------------------------------- 1. link do aviso
def test_aviso_de_repasse_de_teste_leva_a_recebimentos(world, freeze, monkeypatch):
    admin, streamer, account, _ = _streamer_sale(world, freeze)
    _enable(monkeypatch, streamer['id'], account['id'])
    amount = admin.get(f"/admin/streamers/{streamer['id']}").json()['test_available_cents']
    assert _pay_streamer(admin, streamer, amount).status_code == 201
    link = _one("select link from notifications where user_id=%s and event_code='owner_payout_paid'", account['id'])
    assert link['link'] == '/recebimentos'


# ---------------------------------------------------------------- 2. exclusão de conta
@pytest.mark.parametrize('status', ['eligible', 'held'])
def test_comissao_pendente_impede_a_exclusao(world, freeze, status):
    person, _, streamer, rid = _commission_sale(world, freeze)
    _sql('update streamer_commissions set status=%s where reservation_id=%s', status, rid)
    api = login(person)
    blocks = api.get('/me/deletion-eligibility').json()['impediments']
    assert [b['code'] for b in blocks] == ['streamer_commissions']
    assert 'R$ 3,00' in blocks[0]['message']
    assert _delete(api, person).status_code == 409
    assert _one('select email from streamers where id=%s', streamer['id'])['email'] == person['email']


def test_comissao_so_de_teste_nao_impede_e_o_vinculo_sai(world, freeze):
    person, _, streamer, rid = _commission_sale(world, freeze, real=False)
    assert _delete(login(person), person).status_code == 202
    row = _one('select name, email, owner_user_id from streamers where id=%s', streamer['id'])
    assert (row['name'], row['email'], row['owner_user_id']) == ('Fulana', None, None)
    assert _one('select amount_cents from streamer_commissions where reservation_id=%s', rid)['amount_cents'] == 300
    assert _one("select 1 from audit_logs where action='streamer.account_released' and record_id=%s",
                str(streamer['id']))


def test_exclusao_da_conta_vinculada_nao_passa_o_recebimento_para_o_email(freeze):
    linked, other = make_user('vinculada_s0'), make_user('outra_s0')
    admin, _ = admin_api('chefe_s0')
    streamer = _streamer(admin, email=other['email'], owner_user_id=str(linked['id']))
    assert _delete(login(linked), linked).status_code == 202
    with tx() as conn:
        row = one(conn, 'select email, owner_user_id from streamers where id=%s', (streamer['id'],))
        assert (row['email'], row['owner_user_id']) == (None, None)
        assert stripe_readiness.streamer_user(conn, streamer['id']) is None
    # E a conta excluída não pode ser vinculada de novo.
    r = admin.patch(f"/admin/streamers/{streamer['id']}", json={'owner_user_id': str(linked['id'])})
    assert r.status_code == 422 and r.json()['code'] == 'invalid_owner_account', r.text


# ---------------------------------------------------------------- 3. exportação LGPD
def test_exportacao_traz_so_os_dados_do_proprio_streamer(world, freeze):
    person, admin, streamer, rid = _commission_sale(world, freeze)
    other = _streamer(admin, name='Beltrano', email='outro@exemplo.com')
    assert _coupon(admin, other, code='BELTRANO10').status_code == 201
    _sql('update streamers set notes=%s where id=%s', 'nota interna da equipe', streamer['id'])
    freeze(at(4, 9))
    assert _pay_streamer(admin, streamer, 300).status_code == 201

    data = login(person).get('/me/export').json()
    [record] = data['streamer_cadastros']
    assert record['name'] == 'Fulana' and record['destination_masked'] == '••••om'
    assert [c['code'] for c in data['streamer_cupons']] == ['FULANA10']
    assert [(c['amount_cents'], c['status']) for c in data['streamer_comissoes']] == [(300, 'paid')]
    assert [p['amount_cents'] for p in data['streamer_repasses_pix']] == [300]
    text = str({k: v for k, v in data.items() if k.startswith('streamer_')})
    player = _one('select u.id, u.username, u.email from users u join reservations r on r.user_id=u.id where r.id=%s', rid)
    for secret in ('streamer@exemplo.com', 'nota interna', 'Beltrano', 'BELTRANO10', 'outro@exemplo.com',
                   str(player['id']), player['username'], player['email'], str(rid)):
        assert secret not in text, secret

    stranger = login(make_user('sem_parceria')).get('/me/export').json()
    assert not any(stranger[k] for k in stranger if k.startswith('streamer_'))


# ---------------------------------------------------------------- 4. arquivado
def _payee(person):
    with tx() as conn:
        return stripe_accounts.is_payee(conn, person['id'])


@pytest.mark.parametrize(('status', 'payee'), [('eligible', True), ('held', True), ('cancelled', False)])
def test_arquivado_so_recebe_com_comissao_pendente(world, freeze, status, payee):
    person, admin, streamer, rid = _commission_sale(world, freeze, real=False)
    _sql('update streamer_commissions set status=%s where reservation_id=%s', status, rid)
    r = admin.delete(f"/admin/streamers/{streamer['id']}")
    assert r.status_code == 200 and r.json()['archived'], r.text
    assert _payee(person) is payee


def test_arquivado_sem_conta_no_site_aparece_so_com_pendencia(world, freeze):
    person, admin, streamer, rid = _commission_sale(world, freeze, real=False)
    _sql("update streamers set status='archived', email=null where id=%s", streamer['id'])

    def names():
        with tx() as conn:
            return [i['username'] for i in stripe_accounts.admin_listing(conn)['items'] if not i['user_id']]

    assert names() == ['Fulana']
    _sql("update streamer_commissions set status='cancelled' where reservation_id=%s", rid)
    assert names() == []


def test_arquivado_com_comissao_ja_enviada_pelo_stripe_nao_recebe(world, freeze, connect, monkeypatch):
    sale = _sale(world, freeze, monkeypatch, connect)
    _sql("update streamers set status='archived'")
    assert _payee(sale.person)
    for user in (sale.owner, sale.person):
        _account(user, connect)
    assert _transfer(sale).status_code == 200
    with tx() as conn:
        assert all_(conn, "select 1 from stripe_transfers where streamer_cents>0 and status='created'")
    assert not _payee(sale.person)
