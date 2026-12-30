"""S2: isolamento, aceite e contrato das consultas pessoais do streamer."""
from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo
from app.config import settings
from app.core import security
from app.core.db import one, tx
from app.services import streamer_dashboard, stripe_accounts, stripe_splits
from conftest import admin_api, at, login, make_user
from test_card499_streamers import _buy, _coupon, _play
from test_card597_streamer_s1 import _accept, _linked
from test_repasses import _real_sale


def test_repasse_pix_preserva_data_em_sessao_utc(world, monkeypatch):
    admin, actor = admin_api('s2_admin_fuso')
    streamer, user, _ = _linked(admin, 's2_fuso')
    monkeypatch.setattr(stripe_accounts, 'enabled_for', lambda conn, uid: False)
    with tx() as conn:
        conn.execute("set local time zone 'UTC'")
        for paid_on in (date(2026, 12, 31), date(2027, 1, 1)):
            conn.execute('''insert into streamer_payouts(streamer_id,amount_cents,destination_masked,paid_on,
                           paid_by,idempotency_key) values (%s,100,'***',%s,%s,%s)''',
                         (streamer['id'], paid_on, actor['id'], f'fuso-{paid_on}'))
        rows = streamer_dashboard.payouts(conn, str(user['id']), streamer['id'], 1, False)['itens']
    assert [row['data'].astimezone(ZoneInfo('America/Fortaleza')).date() for row in rows] == [
        date(2027, 1, 1), date(2026, 12, 31)]
    assert rows[0]['data'] == datetime(2027, 1, 1, 3, tzinfo=timezone.utc)
    assert [row['data_pix'] for row in rows] == [date(2027, 1, 1), date(2026, 12, 31)]


def test_acesso_termos_e_isolamento(world, freeze, monkeypatch):
    admin, admin_user = admin_api('s2_admin')
    first, first_user, first_api = _linked(admin, 's2_first')
    second, second_user, second_api = _linked(admin, 's2_second')
    owner, owner_user, owner_api = _linked(admin, 's2_owner')
    with tx() as conn:
        conn.execute("insert into role_assignments(user_id, role_id) select %s,id from roles where code='owner'",
                     (owner_user['id'],))
    owner_api = login(owner_user)
    for api in (first_api, second_api, owner_api):
        response = api.get('/streamer/summary')
        assert response.status_code == 403 and response.json()['code'] == 'streamer_terms_required'
        assert _accept(api).status_code == 200
    monkeypatch.setattr(settings, 'test_payouts_enabled', True)
    monkeypatch.setattr(settings, 'test_payout_ids', tuple(str(s['id']) for s in (first, second, owner)))
    assert _coupon(admin, first, code='S2PRIMEIRO').status_code == 201
    assert _coupon(admin, second, code='S2SEGUNDO').status_code == 201
    assert _coupon(admin, owner, code='S2DONO').status_code == 201
    player, rid, _ = _buy(world, freeze, coupon='S2PRIMEIRO', username='s2_player')
    _play(freeze, player, rid)
    other_player, other_rid, _ = _buy(world, freeze, coupon='S2SEGUNDO', username='s2_other_player')
    _play(freeze, other_player, other_rid)
    owner_player, owner_rid, _ = _buy(world, freeze, coupon='S2DONO', username='s2_owner_player')
    _play(freeze, owner_player, owner_rid)
    with tx() as conn:
        conn.execute('''insert into streamer_payouts(streamer_id,amount_cents,destination_masked,paid_on,paid_by,idempotency_key)
                        values (%s,100,'***',current_date,%s,'s2-first-payout')''', (first['id'], admin_user['id']))
        conn.execute('''insert into streamer_payouts(streamer_id,amount_cents,destination_masked,paid_on,paid_by,idempotency_key)
                        values (%s,200,'***',current_date,%s,'s2-second-payout')''', (second['id'], admin_user['id']))
        conn.execute('''insert into streamer_payouts(streamer_id,amount_cents,destination_masked,paid_on,paid_by,idempotency_key)
                        values (%s,300,'***',current_date,%s,'s2-owner-payout')''', (owner['id'], admin_user['id']))
    response = first_api.get('/streamer/sales?streamer_id=' + str(second['id']))
    assert response.status_code == 200, response.text
    assert response.json()['total'] == 1 and response.json()['itens'][0]['cupom'] == 'S2PRIMEIRO'
    assert datetime.fromisoformat(response.json()['itens'][0]['data']).astimezone(timezone.utc).hour == 3
    assert first_api.get('/streamer/payouts').json()['total'] == 1
    assert first_api.get('/streamer/summary').json()['cupom']['code'] == 'S2PRIMEIRO'
    assert second_api.get('/streamer/sales').json()['itens'][0]['cupom'] == 'S2SEGUNDO'
    assert second_api.get('/streamer/payouts').json()['itens'][0]['enviado_centavos'] == 200
    assert 'S2SEGUNDO' not in response.text
    for api in (second_api, owner_api):
        assert 'S2PRIMEIRO' not in api.get('/streamer/summary').text
        assert 'S2PRIMEIRO' not in api.get('/streamer/sales').text
    assert owner_api.get('/streamer/sales').json()['itens'][0]['cupom'] == 'S2DONO'
    assert owner_api.get('/streamer/payouts').json()['itens'][0]['enviado_centavos'] == 300
    assert login(make_user('s2_unlinked')).get('/streamer/summary').status_code == 403
    assert admin.get('/streamer/summary').status_code == 403
    operator = login(make_user('s2_operator', roles=('client', 'operator')))
    assert operator.get('/streamer/summary').status_code == 403
    assert operator.get('/admin/streamers').status_code == 403
    assert first_api.get('/streamer/sales?pagina=0').status_code == 422
    assert first_api.get('/streamer/sales?limite=999').json()['limite'] == 25
    assert first_api.get('/streamer/sales?pagina=2').json()['itens'] == []
    assert first_api.get('/streamer/sales?de=2026-12-03&ate=2026-12-02').status_code == 422
    assert first_api.get('/streamer/sales?situacao=indefinida').status_code == 422
    assert 's2_player' not in response.text and str(rid) not in response.text
    assert login(make_user('s2_unverified', verified=False)).get('/streamer/summary').status_code == 403
    with tx() as conn:
        conn.execute("update streamers set status='archived' where id=%s", (first['id'],))
    assert first_api.get('/streamer/sales').json()['total'] == 1
    # O número de consultas não cresce com cada venda, jogo ou repasse retornado.
    class CountQueries:
        def __init__(self, conn):
            self.conn, self.count = conn, 0

        def execute(self, *args, **kwargs):
            self.count += 1
            return self.conn.execute(*args, **kwargs)

    monkeypatch.setattr(stripe_accounts, 'enabled_for', lambda conn, uid: False)
    with tx() as conn:
        counted = CountQueries(conn)
        streamer_dashboard.summary(counted, str(first_user['id']), first['id'], None, None)
        assert counted.count <= 4
        counted.count = 0
        streamer_dashboard.sales(counted, str(first_user['id']), first['id'], None, None, 1, None)
        assert counted.count <= 3
        counted.count = 0
        streamer_dashboard.payouts(counted, str(first_user['id']), first['id'], 1, False)
        assert counted.count <= 3


def test_perfil_duplo_exibe_bruto_e_abatimento_compartilhado(world, freeze, monkeypatch):
    admin, _ = admin_api('s2_admin_dual')
    streamer, owner, api = _linked(admin, 's2_dual')
    with tx() as conn:
        conn.execute("insert into role_assignments(user_id, role_id) select %s,id from roles where code='owner'",
                     (owner['id'],))
    api = login(owner)
    assert _accept(api).status_code == 200
    assert _coupon(admin, streamer, code='S2DUAL').status_code == 201
    player, rid, _ = _buy(world, freeze, coupon='S2DUAL', username='s2_dual_player')
    _play(freeze, player, rid)
    monkeypatch.setattr(stripe_accounts, 'enabled_for', lambda conn, user_id: str(user_id) == str(owner['id']))
    with tx() as conn:
        pay = one(conn, "update payments set provider='stripe', provider_environment='test' where reservation_id=%s returning id", (rid,))
        batch = one(conn, 'insert into stripe_batches(slot,finished_at) values (now(),now()) returning id')
        conn.execute('''insert into stripe_transfers(payment_id,recipient_user_id,owner_cents,streamer_cents,
                       status,stripe_transfer_id,batch_id,offset_cents)
                       values (%s,%s,500,300,'created','tr_test_s2',%s,200)''',
                     (pay['id'], owner['id'], batch['id']))
    response = api.get('/streamer/payouts')
    assert response.status_code == 200, response.text
    item = response.json()['itens'][0]
    assert item['enviado_centavos'] == 300
    assert item['abatido_centavos'] == 200 and item['abatimento_compartilhado'] is True
    assert item['liquido_transferencia_centavos'] == 600
    assert 'tr_test_s2' not in response.text
    with tx() as conn:
        conn.execute("delete from role_assignments where user_id=%s and role_id=(select id from roles where code='owner')", (owner['id'],))
        conn.execute('update stripe_transfers set owner_cents=0 where payment_id=%s', (pay['id'],))
    pure = login(owner).get('/streamer/payouts').json()['itens'][0]
    assert pure['enviado_centavos'] == 100 and pure['abatido_centavos'] == 200
    assert pure['abatimento_compartilhado'] is False and pure['liquido_transferencia_centavos'] == 100


def test_stripe_aguarda_sete_dias_e_respeita_retencao(world, freeze, monkeypatch):
    admin, _ = admin_api('s2_admin_prazo')
    streamer, user, api = _linked(admin, 's2_prazo')
    assert _accept(api).status_code == 200
    assert _coupon(admin, streamer, code='S2PRAZO').status_code == 201
    player, rid, _ = _buy(world, freeze, coupon='S2PRAZO', username='s2_prazo_player')
    _play(freeze, player, rid)
    monkeypatch.setattr(stripe_accounts, 'enabled_for', lambda conn, uid: str(uid) == str(user['id']))
    with tx() as conn:
        payment = one(conn, "update payments set provider='stripe', provider_environment='test' where reservation_id=%s returning *", (rid,))
        conn.execute("insert into stripe_accounts(user_id,account_id,status) values (%s,'acct_test_s2','active')", (user['id'],))
        conn.execute('''insert into stripe_splits(payment_id,total_cents,refunded_cents,owner_cents,streamer_cents,
                         platform_cents,streamer_user_id) values (%s,%s,0,0,300,%s,%s)''',
                     (payment['id'], payment['amount_cents'], payment['amount_cents'] - 300, user['id']))
    freeze(at(3, 9))
    waiting = api.get('/streamer/summary')
    assert waiting.status_code == 200, waiting.text
    assert waiting.json()['totais']['teste']['aguardando_7_dias_centavos'] == 300
    with tx() as conn:
        conn.execute("update stripe_splits set hold_reason='apuracao_retida' where payment_id=%s", (payment['id'],))
    held = api.get('/streamer/summary').json()['totais']['teste']
    assert held['retido_centavos'] == 300 and held['aguardando_7_dias_centavos'] == 0
    with tx() as conn:
        conn.execute('update stripe_splits set hold_reason=null where payment_id=%s', (payment['id'],))
    freeze(at(11, 9))
    ready = api.get('/streamer/summary').json()['totais']['teste']
    assert ready['disponivel_centavos'] == 300 and ready['aguardando_7_dias_centavos'] == 0
    with tx() as conn:
        conn.execute("update stripe_splits set hold_reason='apuracao_retida' where payment_id=%s", (payment['id'],))
    assert api.get('/streamer/summary').json()['totais']['teste']['retido_centavos'] == 300


def test_aguarda_24h_na_divisao_real_nao_e_retencao(world, freeze, monkeypatch):
    admin, _ = admin_api('s2_admin_espera_24')
    streamer, user, api = _linked(admin, 's2_espera_24')
    assert _accept(api).status_code == 200
    assert _coupon(admin, streamer, code='S2ESPERA24').status_code == 201
    player, rid, _ = _buy(world, freeze, coupon='S2ESPERA24', username='s2_espera_player')
    _play(freeze, player, rid)
    monkeypatch.setattr(stripe_accounts, 'enabled_for', lambda conn, uid: str(uid) == str(user['id']))
    with tx() as conn:
        payment = one(conn, "update payments set provider='stripe',provider_environment='test' where reservation_id=%s returning id", (rid,))
        split = stripe_splits._record(conn, stripe_splits._payment(conn, payment['id']))
    assert split['hold_reason'] == 'aguarda_24h'
    totals = api.get('/streamer/summary').json()['totais']['teste']
    assert totals['aguardando_24_horas_centavos'] == 300 and totals['retido_centavos'] == 0
    freeze(at(3, 9))  # divisão ainda não regravada; passa a aguardar os sete dias
    totals = api.get('/streamer/summary').json()['totais']['teste']
    assert totals['aguardando_7_dias_centavos'] == 300 and totals['retido_centavos'] == 0


def test_origens_real_e_teste_nao_sao_somadas(world, freeze, monkeypatch):
    admin, _ = admin_api('s2_admin_origens')
    streamer, _, api = _linked(admin, 's2_origens')
    assert _accept(api).status_code == 200
    assert _coupon(admin, streamer, code='S2ORIGENS').status_code == 201
    player, real_id, _ = _buy(world, freeze, coupon='S2ORIGENS', username='s2_real_player')
    _play(freeze, player, real_id)
    _real_sale(real_id)  # apenas a proveniência de um pagamento fictício no banco descartável
    player, test_id, _ = _buy(world, freeze, coupon='S2ORIGENS', username='s2_test_player')
    _play(freeze, player, test_id)
    monkeypatch.setattr(settings, 'test_payouts_enabled', True)
    monkeypatch.setattr(settings, 'test_payout_ids', (str(streamer['id']),))
    early = api.get('/streamer/summary').json()['totais']
    assert early['real']['aguardando_24_horas_centavos'] == 300
    assert early['real']['disponivel_centavos'] == 0
    freeze(at(5, 9))
    response = api.get('/streamer/summary')
    assert response.status_code == 200, response.text
    totals = response.json()['totais']
    assert totals['real']['aguardando_7_dias_centavos'] == 300
    assert totals['teste']['aguardando_7_dias_centavos'] == 300
    assert totals['real']['disponivel_centavos'] == 0
    freeze(at(9, 8))
    totals = api.get('/streamer/summary').json()['totais']
    assert totals['real']['disponivel_centavos'] == 300
    assert totals['teste']['disponivel_centavos'] == 300
    assert totals['indefinida']['disponivel_centavos'] == 0
    assert response.json()['cupom']['usos'] == {'real': 1, 'teste': 1, 'indefinida': 0}


def test_divida_abatida_uma_vez_e_reversao_visivel(world, freeze, monkeypatch):
    admin, _ = admin_api('s2_admin_divida')
    streamer, user, api = _linked(admin, 's2_divida')
    assert _accept(api).status_code == 200
    assert _coupon(admin, streamer, code='S2DIVIDA').status_code == 201
    reservations = []
    for name in ('s2_divida_a', 's2_divida_b'):
        player, rid, _ = _buy(world, freeze, coupon='S2DIVIDA', username=name)
        _play(freeze, player, rid)
        reservations.append(rid)
    monkeypatch.setattr(stripe_accounts, 'enabled_for', lambda conn, uid: str(uid) == str(user['id']))
    with tx() as conn:
        payments = [one(conn, "update payments set provider='stripe',provider_environment='test' where reservation_id=%s returning *", (rid,)) for rid in reservations]
        conn.execute("insert into stripe_accounts(user_id,account_id,status) values (%s,'acct_test_divida','active')", (user['id'],))
        for payment in payments:
            conn.execute('''insert into stripe_splits(payment_id,total_cents,refunded_cents,owner_cents,streamer_cents,
                platform_cents,streamer_user_id) values (%s,%s,0,0,300,%s,%s)''',
                (payment['id'], payment['amount_cents'], payment['amount_cents']-300, user['id']))
        transfer = one(conn, '''insert into stripe_transfers(payment_id,recipient_user_id,owner_cents,streamer_cents,
            status,stripe_transfer_id) values (%s,%s,0,300,'created','tr_test_divida') returning id''', (payments[0]['id'], user['id']))
        recovery = one(conn, '''insert into stripe_recoveries(payment_id,transfer_id,recipient_user_id,owner_cents,
            streamer_cents,status) values (%s,%s,%s,0,300,'debt') returning id''', (payments[0]['id'], transfer['id'], user['id']))
    freeze(at(11, 9))
    body = api.get('/streamer/summary').json()
    before = body['totais']['teste']
    assert before['divida_centavos'] == 300 and before['disponivel_centavos'] == 300
    assert before['disponivel_bruto'] == 300 and before['divida_em_aberto'] == 300
    assert body['abatimento_proximo_lote'] is True and body['aviso_abatimento']
    assert body['divida_compartilhada'] is False
    with tx() as conn:
        dual = streamer_dashboard.summary(conn, str(user['id']), streamer['id'], None, None, True)
    assert dual['divida_compartilhada'] is True and 'compartilhada' in dual['aviso_abatimento']
    with tx() as conn:
        offset = one(conn, '''insert into stripe_transfers(payment_id,recipient_user_id,owner_cents,streamer_cents,
             status,offset_cents) values (%s,%s,0,300,'offset',300) returning id''', (payments[1]['id'], user['id']))
        conn.execute('insert into stripe_debt_offsets(recovery_id,transfer_id,cents) values (%s,%s,300)', (recovery['id'], offset['id']))
    body = api.get('/streamer/summary').json()
    summary = body['totais']['teste']
    payouts = api.get('/streamer/payouts').json()['itens']
    assert summary['divida_centavos'] == 0 and summary['enviado_centavos'] == 300
    assert summary['divida_em_aberto'] == 0 and body['abatimento_proximo_lote'] is False
    assert isinstance(summary['enviado_centavos'], int)
    assert sum(item['enviado_centavos'] for item in payouts) == 300
    with tx() as conn:
        conn.execute("update stripe_recoveries set status='reversed',streamer_cents=100 where id=%s", (recovery['id'],))
    payouts = api.get('/streamer/payouts').json()['itens']
    assert sum(item['revertido_centavos'] for item in payouts) == 100


def test_retencao_aparece_apenas_no_lote_mais_recente(world, freeze, monkeypatch):
    admin, _ = admin_api('s2_admin_lotes')
    streamer, user, api = _linked(admin, 's2_lotes')
    assert _accept(api).status_code == 200
    assert _coupon(admin, streamer, code='S2LOTES').status_code == 201
    player, rid, _ = _buy(world, freeze, coupon='S2LOTES', username='s2_lotes_player')
    _play(freeze, player, rid)
    monkeypatch.setattr(stripe_accounts, 'enabled_for', lambda conn, uid: str(uid) == str(user['id']))
    with tx() as conn:
        payment = one(conn, "update payments set provider='stripe',provider_environment='test' where reservation_id=%s returning *", (rid,))
        conn.execute('''insert into stripe_splits(payment_id,total_cents,refunded_cents,owner_cents,streamer_cents,
            platform_cents,streamer_user_id,hold_reason) values (%s,%s,0,0,300,%s,%s,'apuracao_retida')''',
            (payment['id'], payment['amount_cents'], payment['amount_cents']-300, user['id']))
        for day in (9, 16):
            batch = one(conn, 'insert into stripe_batches(slot,finished_at) values (%s,%s) returning id', (at(day, 10), at(day, 11)))
            conn.execute("insert into stripe_batch_items(batch_id,payment_id,status) values (%s,%s,'held')", (batch['id'], payment['id']))
    rows = api.get('/streamer/payouts').json()['itens']
    assert len(rows) == 1 and rows[0]['retido_centavos'] == 300
    with tx() as conn:
        conn.execute("update payments set status='charged_back' where id=%s", (payment['id'],))
    assert api.get('/streamer/payouts').json()['itens'] == []


def test_limite_de_leituras_usa_usuario_da_sessao(world, monkeypatch):
    admin, _ = admin_api('s2_admin_rate')
    _, user, api = _linked(admin, 's2_rate')
    assert _accept(api).status_code == 200
    calls = []
    monkeypatch.setattr(security, 'rate_limit', lambda key, limit, window: calls.append((key, limit, window)))
    for path in ('summary', 'sales', 'payouts'):
        assert api.get('/streamer/' + path).status_code == 200
    assert calls == [(f"streamer-read:{user['id']}", 30, 60)] * 3
