"""Card 597, pacote S0: correções das falhas atuais que atingem o streamer."""
from uuid import uuid4

import pytest

from app.core.db import all_, one, tx
from app.services import stripe_accounts, stripe_readiness

from conftest import admin_api, at, link_streamers, login, make_user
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
    link_streamers()                      # o recebedor é a conta vinculada pelo convite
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


@pytest.mark.parametrize(('identified_by', 'played'), [('email', True), ('email', False), ('owner', True)])
def test_cadastro_sem_vinculo_com_valor_devido_impede_a_exclusao_e_e_exportado(world, freeze, identified_by, played):
    """Sem convite usado, o cadastro ainda é apagado junto com a conta: então também impede e é exportado."""
    person = make_user('sem_vinculo_s0', roles=('client', 'owner'))
    admin, streamer = _setup(world, freeze)
    data = {'email': person['email']} if identified_by == 'email' else {'owner_user_id': str(person['id'])}
    assert admin.patch(f"/admin/streamers/{streamer['id']}", json=data).status_code == 200
    player, rid, _ = _buy(world, freeze)
    if played:
        _play(freeze, player, rid)
    _real_sale(rid)
    assert _record(streamer)['user_id'] is None
    api = login(person)
    assert [r['name'] for r in api.get('/me/export').json()['streamer_cadastros']] == ['Fulana']
    code = 'streamer_commissions' if played else 'streamer_pending_sales'
    assert [b['code'] for b in api.get('/me/deletion-eligibility').json()['impediments']] == [code]
    assert _delete(api, person).status_code == 409
    boss, _ = admin_api('chefe_sem_vinculo')
    r = boss.delete(f"/admin/users/{person['id']}", json={'reason': 'pedido do titular'})
    assert r.status_code == 409 and r.json()['code'] == 'user_in_use', r.text
    assert _record(streamer)['destination_enc']


# ---------------------------------------------------------------- 3. exportação LGPD
def _other_streamer_with_payout(admin):
    """Segundo cadastro com comissão e repasse próprios, de valor e chave diferentes."""
    other = _streamer(admin, name='Beltrano', email='outro@exemplo.com',
                      pix_key_type='email', pix_key='beltrano@exemplo.zz')
    assert _coupon(admin, other, code='BELTRANO10').status_code == 201
    return other


def _add_history(streamer_id, amount, masked, admin_id, source_reservation):
    """Copia a venda jogada para outra reserva e registra comissão paga e repasse para `streamer_id`."""
    with tx() as conn:
        payout = one(conn, """insert into streamer_payouts(streamer_id, amount_cents, destination_masked, paid_on,
                paid_by, idempotency_key) values (%s,%s,%s,current_date,%s,%s) returning id""",
                     (streamer_id, amount, masked, admin_id, str(uuid4())))
        conn.execute("""insert into streamer_commissions(streamer_id, reservation_id, session_id, base_cents,
                share_bps, amount_cents, status, payout_id)
            select %s, reservation_id, id, 9999, 1000, %s, 'paid', %s from game_sessions where reservation_id=%s""",
                     (streamer_id, amount, payout['id'], source_reservation))


_EXPORT_TIMESTAMP_KEYS = frozenset({'created_at', 'updated_at', 'occurred_at'})


def _strip_timestamps(value):
    if isinstance(value, dict):
        return {k: _strip_timestamps(v) for k, v in value.items() if k not in _EXPORT_TIMESTAMP_KEYS}
    if isinstance(value, list):
        return [_strip_timestamps(item) for item in value]
    return value


def _collect_ints(value) -> set[int]:
    if isinstance(value, bool):
        return set()
    if isinstance(value, int):
        return {value}
    if isinstance(value, dict):
        out: set[int] = set()
        for item in value.values():
            out |= _collect_ints(item)
        return out
    if isinstance(value, list):
        out = set()
        for item in value:
            out |= _collect_ints(item)
        return out
    return set()


def _assert_export_no_leaks(data: dict, *, forbidden_texts: tuple[str, ...], forbidden_ints: tuple[int, ...]) -> None:
    streamer_data = _strip_timestamps({k: v for k, v in data.items() if k.startswith('streamer_')})
    ints = _collect_ints(streamer_data)
    for value in forbidden_ints:
        assert value not in ints, value
    text = str(streamer_data)
    for secret in forbidden_texts:
        assert secret not in text, secret


def test_exportacao_traz_so_os_dados_do_proprio_streamer(world, freeze):
    person, admin, streamer, rid = _commission_sale(world, freeze)
    other = _other_streamer_with_payout(admin)
    player, other_rid, _ = _buy(world, freeze, coupon='BELTRANO10', username='cliente_beltrano')
    _play(freeze, player, other_rid)
    _sql('delete from streamer_commissions where reservation_id=%s', other_rid)
    admin_id = _one("select id from users where username='chefe_st'")['id']
    _add_history(other['id'], 777, '••••zz', admin_id, other_rid)
    _sql('update streamers set notes=%s, contact=%s where id=%s', 'nota interna da equipe', 'agente Ciclano',
         streamer['id'])
    freeze(at(9, 9))                                  # comissão: 7 dias desde a aprovação do pagamento
    assert _pay_streamer(admin, streamer, 300).status_code == 201

    data = login(person).get('/me/export').json()
    [record] = data['streamer_cadastros']
    assert record['name'] == 'Fulana' and record['destination_masked'] == '••••om'
    assert [c['code'] for c in data['streamer_cupons']] == ['FULANA10']
    assert [(c['amount_cents'], c['status']) for c in data['streamer_comissoes']] == [(300, 'paid')]
    assert [p['amount_cents'] for p in data['streamer_repasses_pix']] == [300]
    buyer = _one('select u.id, u.username, u.email from users u join reservations r on r.user_id=u.id where r.id=%s', rid)
    _assert_export_no_leaks(
        data,
        forbidden_texts=('streamer@exemplo.com', 'nota interna', 'Ciclano', 'Beltrano', 'BELTRANO10',
                         'outro@exemplo.com', '••••zz', str(buyer['id']), buyer['username'], buyer['email'], str(rid)),
        forbidden_ints=(777,),
    )

    stranger = login(make_user('sem_parceria')).get('/me/export').json()
    assert not any(stranger[k] for k in stranger if k.startswith('streamer_'))


def test_exportacao_validacao_ignora_microssegundos_e_pega_vazamento_real():
    """Card 679: timestamp com .877766 nao gera falso positivo, mas vazamento real de 777 falha."""
    base = {
        'streamer_comissoes': [{'amount_cents': 300, 'status': 'paid',
                                'created_at': '2026-12-31T12:29:31.877766-03:00',
                                'updated_at': '2026-12-31T12:29:31.877766-03:00'}],
        'streamer_repasses_pix': [{'amount_cents': 300, 'destination_masked': '••••om',
                                   'paid_on': '2026-12-09',
                                   'created_at': '2026-12-31T12:29:31.877766-03:00'}],
        'streamer_parceria': [{'event': 'paused', 'occurred_at': '2026-12-31T12:29:31.877766-03:00'}],
    }
    _assert_export_no_leaks(base, forbidden_texts=('Beltrano', '••••zz'), forbidden_ints=(777,))
    leaked = {
        **base,
        'streamer_repasses_pix': [*base['streamer_repasses_pix'], {'amount_cents': 777, 'destination_masked': '••••om'}],
    }
    with pytest.raises(AssertionError, match='777'):
        _assert_export_no_leaks(leaked, forbidden_texts=('Beltrano', '••••zz'), forbidden_ints=(777,))


def test_dono_de_console_que_tambem_e_streamer_exporta_e_libera(world, freeze):
    person = make_user('dono_streamer_s0', roles=('client', 'owner'))
    admin, streamer = _setup(world, freeze)
    assert admin.patch(f"/admin/streamers/{streamer['id']}",
                       json={'owner_user_id': str(person['id'])}).status_code == 200
    link_streamers()
    data = login(person).get('/me/export').json()
    assert [r['name'] for r in data['streamer_cadastros']] == ['Fulana']
    assert [c['code'] for c in data['streamer_cupons']] == ['FULANA10']
    assert _delete(login(person), person).status_code == 202
    assert _record(streamer)['owner_user_id'] is None


# ---------------------------------------------------------------- 2b. venda em aberto, limpeza e admin
def _record(streamer):
    return _one('select * from streamers where id=%s', streamer['id'])


def _linked(world, freeze, username='pessoa_s0'):
    person = make_user(username)
    admin, streamer = _setup(world, freeze)
    assert admin.patch(f"/admin/streamers/{streamer['id']}", json={'email': person['email']}).status_code == 200
    link_streamers()
    return person, admin, streamer


def _assert_released(streamer):
    row = _record(streamer)
    assert (row['email'], row['owner_user_id'], row['destination_enc'], row['destination_masked'],
            row['pix_key_type'], row['contact'], row['channel_url'], row['status']) == (
        None, None, None, None, None, '', '', 'paused')
    assert not _one('select 1 from coupons where streamer_id=%s and active', streamer['id'])


def test_venda_paga_e_nao_jogada_impede_a_exclusao(world, freeze):
    person, _, streamer = _linked(world, freeze)
    _, rid, _ = _buy(world, freeze)
    _real_sale(rid)
    api = login(person)
    blocks = api.get('/me/deletion-eligibility').json()['impediments']
    assert [b['code'] for b in blocks] == ['streamer_pending_sales']
    assert _delete(api, person).status_code == 409
    assert _record(streamer)['email'] == person['email']
    _sql("update reservations set status='cancelled' where id=%s", rid)
    assert _delete(login(person), person).status_code == 202


def test_remarcacao_ainda_nao_jogada_impede_a_exclusao(world, freeze):
    person, _, _ = _linked(world, freeze)
    _, rid, _ = _buy(world, freeze)
    _real_sale(rid)
    columns = _one("""select string_agg(quote_ident(column_name), ',') c from information_schema.columns
        where table_schema='public' and table_name='reservations' and is_generated='NEVER'""")['c']
    _sql(f"""insert into reservations({columns}) select {",".join("n." + c for c in columns.split(","))} from reservations r,
        lateral jsonb_populate_record(r, jsonb_build_object('id', gen_random_uuid(), 'code', 'REMARC1',
            'rescheduled_from', r.id, 'starts_at', r.starts_at + interval '2 days',
            'ends_at', r.ends_at + interval '2 days', 'blocked_until', r.blocked_until + interval '2 days')) n
        where r.id=%s""", rid)
    _sql("update reservations set status='cancelled' where id=%s", rid)
    blocks = login(person).get('/me/deletion-eligibility').json()['impediments']
    assert 'streamer_pending_sales' in [b['code'] for b in blocks]


def test_comissao_ja_paga_nao_impede_e_a_chave_e_apagada(world, freeze):
    person, admin, streamer, _ = _commission_sale(world, freeze)
    _sql("update streamers set contact='11 99999', channel_url='https://twitch.tv/x' where id=%s", streamer['id'])
    freeze(at(9, 9))                                  # comissão: 7 dias desde a aprovação do pagamento
    assert _pay_streamer(admin, streamer, 300).status_code == 201
    assert _delete(login(person), person).status_code == 202
    _assert_released(streamer)
    assert _one('select destination_masked from streamer_payouts where streamer_id=%s',
                streamer['id'])['destination_masked'] == '••••om'
    # O cadastro solto, com histórico, não passa para outra pessoa.
    r = admin.patch(f"/admin/streamers/{streamer['id']}", json={'email': 'nova@exemplo.com'})
    assert r.status_code == 409 and r.json()['code'] == 'recipient_has_history', r.text


def test_cadastro_com_historico_nao_troca_de_recebedor(world, freeze):
    _, admin, streamer, _ = _commission_sale(world, freeze)
    other = make_user('outra_pessoa_s0')
    for change in ({'email': other['email']}, {'owner_user_id': str(other['id'])}):
        r = admin.patch(f"/admin/streamers/{streamer['id']}", json=change)
        assert r.status_code == 409 and r.json()['code'] == 'recipient_has_history', r.text


def test_email_nao_confirmado_nao_mexe_no_cadastro(world, freeze):
    person = make_user('sem_confirmar_s0', verified=False)
    admin, streamer = _setup(world, freeze)
    assert admin.patch(f"/admin/streamers/{streamer['id']}", json={'email': person['email']}).status_code == 200
    player, rid, _ = _buy(world, freeze)
    _play(freeze, player, rid)
    _real_sale(rid)
    assert _delete(login(person), person).status_code == 202
    row = _record(streamer)
    assert row['email'] == person['email'] and row['destination_enc'] and row['status'] == 'active'
    assert _one('select 1 from coupons where streamer_id=%s and active', streamer['id'])


def test_exclusao_pelo_admin_solta_o_cadastro(freeze):
    person = make_user('vinculada_admin_s0')
    admin, _ = admin_api('chefe_s0')
    streamer = _streamer(admin, owner_user_id=str(person['id']), email=person['email'])
    link_streamers()
    assert _coupon(admin, streamer).status_code == 201
    r = admin.delete(f"/admin/users/{person['id']}", json={'reason': 'pedido do titular'})
    assert r.status_code == 200, r.text
    _assert_released(streamer)
    _assert_unlinked(streamer)
    assert not _payee(person)


def _assert_unlinked(streamer):
    row = _record(streamer)
    assert (row['user_id'], row['linked_at'], row['linked_via']) == (None, None, None)


@pytest.mark.parametrize('by_admin', [False, True])
def test_conta_excluida_desfaz_o_vinculo(freeze, by_admin):
    person = make_user('vinculo_s0')
    admin, _ = admin_api('chefe_s0')
    streamer = _streamer(admin, email='outro-endereco@exemplo.com')
    _sql("update streamers set user_id=%s, linked_at=now(), linked_via='invite' where id=%s", person['id'], streamer['id'])
    if by_admin:
        assert admin.delete(f"/admin/users/{person['id']}", json={'reason': 'pedido do titular'}).status_code == 200
    else:
        assert _delete(login(person), person).status_code == 202
    _assert_released(streamer)
    _assert_unlinked(streamer)


def test_exclusao_de_outra_conta_nao_desfaz_o_vinculo_de_quem_recebe(freeze):
    gone, stays = make_user('sai_s0'), make_user('fica_s0')
    admin, _ = admin_api('chefe_s0')
    streamer = _streamer(admin, email=gone['email'], owner_user_id=str(gone['id']))
    _sql("update streamers set user_id=%s, linked_at=now(), linked_via='invite' where id=%s", stays['id'], streamer['id'])
    assert _delete(login(gone), gone).status_code == 202
    row = _record(streamer)
    assert (row['email'], row['owner_user_id']) == (None, None)
    assert row['user_id'] == stays['id'] and row['linked_via'] == 'invite' and row['destination_enc']
    assert row['status'] == 'active' and row['payout_blocked_at'] is None


def test_conta_apagada_pelo_admin_nunca_e_recebedora(freeze):
    person = make_user('fantasma_s0')
    admin, _ = admin_api('chefe_s0')
    streamer = _streamer(admin, owner_user_id=str(person['id']))
    _sql("update users set status='suspended', deleted_at=now() where id=%s", person['id'])
    with tx() as conn:
        assert stripe_readiness.streamer_user(conn, streamer['id']) is None
    assert not _payee(person)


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
    _sql("update streamers set status='archived', email=null, user_id=null, linked_at=null, linked_via=null where id=%s", streamer['id'])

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
