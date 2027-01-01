"""Card 584: repasse de TESTE (sem Pix), só em ambiente de teste e só para IDs listados."""
import pytest

from app.core.db import all_, one, tx
from app.services import owner_payouts

from conftest import admin_api, at, login, make_user, pay, reserve, link_streamers
from test_card499_streamers import _buy, _play, _setup
from test_repasses import _console_do_dono, _real_sale, enrollment_payload

PROOF = owner_payouts.TEST_PROOF_URL


def _enable(monkeypatch, *ids, env='test', flag=True):
    monkeypatch.setattr(owner_payouts.settings, 'env', env)
    monkeypatch.setattr(owner_payouts.settings, 'test_payouts_enabled', flag)
    monkeypatch.setattr(owner_payouts.settings, 'test_payout_ids', tuple(str(i) for i in ids))


def _owner_sale(world, freeze):
    """Venda paga no simulador e jogada num console de proprietário: origem só de teste."""
    freeze(at(2, 7))
    owner = make_user('dono_584', roles=('client', 'owner'))
    owner_api = _console_do_dono(world, owner)
    admin, _ = admin_api('chefe_584')
    player, rid, _ = _buy(world, freeze, coupon=None, username='jogador_584')
    _play(freeze, player, rid)
    return owner, owner_api, admin, rid


def _schedule():
    with tx() as conn:
        made = owner_payouts.schedule_due(conn)
        owner_payouts.dispatch(conn)
        return made


def _payouts():
    with tx() as conn:
        return all_(conn, 'select * from owner_payouts')


def _settlement(rid):
    with tx() as conn:
        return one(conn, 'select * from owner_settlements where reservation_id=%s', (rid,))


def _hold_for_review(rid):
    with tx() as conn:
        conn.execute("update game_sessions set end_reason='failure' where reservation_id=%s", (rid,))
        conn.execute("update owner_settlements set status='held', hold_reason='Encerrada por falha.' where reservation_id=%s", (rid,))


def _release(admin, settlement):
    return admin.post(f"/admin/owner-payouts/review/{settlement['id']}/release",
                      json={'reason': 'ensaio', 'expected_version': settlement['version'], 'idempotency_key': 'ensaio-0001'})


def _events(action):
    """Marca de teste de cada registro de auditoria desta ação."""
    with tx() as conn:
        return [bool((r['details'] or {}).get('test')) for r in all_(conn, 'select details from audit_logs where action=%s', (action,))]


@pytest.mark.parametrize('blocked', ['desligado', 'producao', 'fora_da_lista'])
def test_sem_as_tres_condicoes_o_bloqueio_continua_igual(world, freeze, monkeypatch, blocked):
    owner, owner_api, admin, rid = _owner_sale(world, freeze)
    _enable(monkeypatch, owner['id'] if blocked != 'fora_da_lista' else admin_api('outro_584')[1]['id'],
            env='production' if blocked == 'producao' else 'test', flag=blocked != 'desligado')
    if blocked != 'fora_da_lista':  # o SQL das consultas é o mesmo de antes do card
        assert owner_payouts.with_test(owner_payouts.PAYABLE_SETTLEMENT) is owner_payouts.PAYABLE_SETTLEMENT
        assert owner_payouts.hidden_test() is owner_payouts.TEST_ONLY_SETTLEMENT
    freeze(at(9, 9))
    assert _schedule() == 0 and _payouts() == []

    # Mesmo um repasse gravado à força não é marcado como pago.
    st = _settlement(rid)
    with tx() as conn:
        pid = one(conn, '''insert into owner_payouts(settlement_id, owner_user_id, amount_cents, destination_kind,
                destination_masked, status, scheduled_for, provider)
            values (%s,%s,%s,'pix','••••om','awaiting_manual',now(),'manual') returning id''',
                  (st['id'], owner['id'], st['owner_cents']))['id']
    r = admin.post(f'/admin/owner-payouts/{pid}/mark-paid', json={})
    assert r.status_code == 409 and r.json()['code'] == 'payout_unavailable', r.text
    assert owner_api.get('/owner/payouts').json() == []
    assert _settlement(rid)['status'] == 'eligible' and _events('owner.payout_paid') == []

    with tx() as conn:
        conn.execute('delete from owner_payouts where id=%s', (pid,))
    _hold_for_review(rid)
    r = _release(admin, _settlement(rid))
    assert r.status_code == 409 and r.json()['code'] == 'origin_test_blocks_release', r.text


def test_proprietario_de_teste_libera_paga_e_ve_o_recebimento(world, freeze, monkeypatch):
    owner, owner_api, admin, rid = _owner_sale(world, freeze)
    _enable(monkeypatch, owner['id'])
    with tx() as conn:  # nem um provedor automático paga um repasse de teste sozinho
        conn.execute('''insert into global_settings(key, value) values ('payout_provider', '"sandbox"')
                        on conflict (key) do update set value=excluded.value''')

    _hold_for_review(rid)
    assert _release(admin, _settlement(rid)).status_code == 200
    assert _settlement(rid)['status'] == 'eligible'

    assert _schedule() == 0  # carência de 24 h vale também no teste
    freeze(at(9, 9))
    assert _schedule() == 1
    [payout] = _payouts()
    assert (payout['status'], payout['provider']) == ('awaiting_manual', 'manual')
    [row] = admin.get('/admin/owner-payouts?view=test').json()
    assert row['is_test'] and row['test_payout']
    assert admin.get('/admin/owner-payouts').json() == []  # nunca na visão de pagamentos reais

    r = admin.post(f"/admin/owner-payouts/{payout['id']}/mark-paid", json={})
    assert r.status_code == 200, r.text
    again = admin.post(f"/admin/owner-payouts/{payout['id']}/mark-paid", json={})
    assert again.status_code == 409 and again.json()['code'] == 'already_paid'
    [mine] = owner_api.get('/owner/payouts').json()
    assert mine['is_test'] and mine['status'] == 'paid' and mine['proof_url'] == PROOF
    assert _events('owner.payout_paid') == [True]
    with tx() as conn:
        titles = [r['title'] for r in all_(conn, "select title from notifications where user_id=%s and title like '%%TESTE%%'", (owner['id'],))]
        mails = all_(conn, "select payload from notification_deliveries where user_id=%s and event_code='owner_sale_completed'", (owner['id'],))
    assert titles and 'TESTE' in mails[0]['payload']['valor']


def test_venda_real_do_mesmo_dono_continua_sem_etiqueta(world, freeze, monkeypatch):
    owner, owner_api, admin, rid = _owner_sale(world, freeze)
    _real_sale(rid)
    _enable(monkeypatch, owner['id'])
    freeze(at(9, 9))
    assert _schedule() == 1
    [payout] = _payouts()
    assert payout['provider'] == 'manual'
    assert admin.post(f"/admin/owner-payouts/{payout['id']}/mark-paid", json={}).status_code == 200
    [mine] = owner_api.get('/owner/payouts').json()
    assert not mine['is_test'] and mine['proof_url'] is None
    assert _events('owner.payout_paid') == [False]


def _streamer_sale(world, freeze):
    admin, streamer = _setup(world, freeze)
    account = make_user('conta_st', roles=('client', 'owner'))
    account_api = login(account)
    account_api.post('/owner/enrollment', json=enrollment_payload(account_api.get('/owner/terms').json()))
    assert admin.patch(f"/admin/streamers/{streamer['id']}", json={'owner_user_id': str(account['id'])}).status_code == 200
    link_streamers()
    player, rid, _ = _buy(world, freeze)
    _play(freeze, player, rid)
    freeze(at(9, 9))                                  # comissão de streamer: 7 dias desde a aprovação
    return admin, streamer, account, account_api


def _pay_streamer(admin, streamer, amount, key='ensaio-streamer-1'):
    return admin.post(f"/admin/streamers/{streamer['id']}/payouts",
                      json={'expected_amount_cents': amount, 'expected_pix_updated_at': admin.get(f"/admin/streamers/{streamer['id']}").json()['pix_updated_at'], 'idempotency_key': key})


def test_streamer_de_teste_recebe_uma_vez_e_ve_o_recebimento(world, freeze, monkeypatch):
    admin, streamer, account, account_api = _streamer_sale(world, freeze)
    url = f"/admin/streamers/{streamer['id']}"

    # Sem o ambiente de teste: nada disponível, como hoje.
    assert admin.get(url).json()['available_cents'] == 0
    r = _pay_streamer(admin, streamer, 300)
    assert r.status_code == 409 and r.json()['code'] == 'nothing_to_pay', r.text

    _enable(monkeypatch, streamer['id'], account['id'])
    detail = admin.get(url).json()
    amount = detail['test_available_cents']
    assert amount > 0 and detail['test_payout'] and not detail['test_mixed'] and detail['available_cents'] == 0
    wrong = _pay_streamer(admin, streamer, amount + 1)
    assert wrong.status_code == 409 and wrong.json()['code'] == 'amount_changed'
    r = _pay_streamer(admin, streamer, amount)
    assert r.status_code == 201, r.text
    assert r.json()['payout']['proof_url'] == PROOF
    assert _pay_streamer(admin, streamer, amount).json()['idempotent'] is True

    detail = admin.get(url).json()
    assert detail['test_available_cents'] == 0 and detail['test_paid_cents'] == amount and detail['paid_cents'] == 0
    assert [p['is_test'] for p in detail['payouts']] == [True]
    assert _events('streamer.payout_paid') == [True]
    [mine] = account_api.get('/owner/payouts').json()
    assert mine['is_test'] and mine['amount_cents'] == amount and mine['game'] == 'Comissão de streamer'
    with tx() as conn:
        assert one(conn, "select 1 from notifications where user_id=%s and title like '%%TESTE%%'", (account['id'],))

    _enable(monkeypatch, streamer['id'], account['id'], env='production')
    assert account_api.get('/owner/payouts').json() == []
    # Depois de desligado, o registro de teste continua fora dos totais reais.
    listing = admin.get('/admin/streamers').json()['totals']
    assert listing['paid_cents'] == 0 and listing['test_paid_cents'] == amount


def test_streamer_em_producao_continua_sem_disponivel(world, freeze, monkeypatch):
    admin, streamer, _, _ = _streamer_sale(world, freeze)
    _enable(monkeypatch, streamer['id'], env='production')
    assert admin.get(f"/admin/streamers/{streamer['id']}").json()['available_cents'] == 0
    r = _pay_streamer(admin, streamer, 300)
    assert r.status_code == 409 and r.json()['code'] == 'nothing_to_pay', r.text


def test_ids_invalidos_na_configuracao_sao_ignorados(monkeypatch):
    from app.config import _uuid_list
    monkeypatch.setenv('TEST_PAYOUT_IDS', " 6F9619FF-8B86-D011-B42D-00C04FC964FF , x' or '1'='1, ")
    assert _uuid_list('TEST_PAYOUT_IDS') == ('6f9619ff-8b86-d011-b42d-00c04fc964ff',)


def _payment_status(rid, status):
    with tx() as conn:
        conn.execute('update payments set status=%s where reservation_id=%s', (status, rid))


@pytest.mark.parametrize('real,status', [(True, 'refunded'), (True, 'charged_back'), (False, 'charged_back'), (False, 'refunded')])
def test_id_listado_nao_paga_venda_estornada_ou_contestada(world, freeze, monkeypatch, real, status):
    owner, _, admin, rid = _owner_sale(world, freeze)
    if real:
        _real_sale(rid)
    _enable(monkeypatch, owner['id'])
    freeze(at(9, 9))
    assert _schedule() == 1
    _payment_status(rid, status)  # antes de a apuração ser atualizada
    [payout] = _payouts()
    r = admin.post(f"/admin/owner-payouts/{payout['id']}/mark-paid", json={})
    assert r.status_code == 409 and r.json()['code'] == 'payout_unavailable', r.text
    assert _payouts()[0]['status'] == 'awaiting_manual'


def test_streamer_listado_com_venda_real_nao_mostra_aviso_de_teste(world, freeze, monkeypatch):
    admin, streamer, account, account_api = _streamer_sale(world, freeze)
    with tx() as conn:
        rid = one(conn, 'select reservation_id from streamer_commissions')['reservation_id']
    _real_sale(rid)
    _enable(monkeypatch, streamer['id'], account['id'])
    url = f"/admin/streamers/{streamer['id']}"
    detail = admin.get(url).json()
    assert not detail['test_payout'] and not detail['test_mixed'] and detail['test_available_cents'] == 0
    amount = detail['available_cents']
    assert amount > 0
    r = _pay_streamer(admin, streamer, amount)
    assert r.status_code == 201 and r.json()['payout']['proof_url'] is None, r.text
    detail = admin.get(url).json()
    assert detail['paid_cents'] == amount and detail['test_paid_cents'] == 0
    assert [p['is_test'] for p in detail['payouts']] == [False]
    assert _events('streamer.payout_paid') == [False] and account_api.get('/owner/payouts').json() == []


def test_streamer_listado_com_venda_real_estornada_nao_tem_o_que_pagar(world, freeze, monkeypatch):
    admin, streamer, _, _ = _streamer_sale(world, freeze)
    with tx() as conn:
        rid = one(conn, 'select reservation_id from streamer_commissions')['reservation_id']
    _real_sale(rid)
    _payment_status(rid, 'charged_back')
    _enable(monkeypatch, streamer['id'])
    r = _pay_streamer(admin, streamer, 100)
    assert r.status_code == 409 and r.json()['code'] == 'nothing_to_pay', r.text


def test_comissao_real_e_de_teste_juntas_nao_sao_pagas(world, freeze, monkeypatch):
    admin, streamer = _setup(world, freeze)
    rids = []
    for name in ('cliente_real', 'cliente_teste'):
        player, rid, _ = _buy(world, freeze, username=name)
        _play(freeze, player, rid)
        rids.append(rid)
    _real_sale(rids[0])
    freeze(at(9, 9))
    _enable(monkeypatch, streamer['id'])
    detail = admin.get(f"/admin/streamers/{streamer['id']}").json()
    assert detail['test_mixed'] and not detail['test_payout']
    assert detail['available_cents'] > 0 and detail['test_available_cents'] > 0
    for amount in (detail['available_cents'], detail['available_cents'] + detail['test_available_cents']):
        r = _pay_streamer(admin, streamer, amount, key=f'misto-{amount}-00')
        assert r.status_code == 409 and r.json()['code'] in ('mixed_origin', 'amount_changed'), r.text
    assert r.json()['code'] == 'mixed_origin'
    with tx() as conn:
        assert all_(conn, 'select 1 from streamer_payouts') == []


def test_conta_fora_da_lista_nao_recebe_aviso_nem_recibo(world, freeze, monkeypatch):
    admin, streamer, account, account_api = _streamer_sale(world, freeze)
    _enable(monkeypatch, streamer['id'])
    amount = admin.get(f"/admin/streamers/{streamer['id']}").json()['test_available_cents']
    assert _pay_streamer(admin, streamer, amount).status_code == 201
    assert account_api.get('/owner/payouts').json() == []
    with tx() as conn:
        assert all_(conn, "select 1 from notification_deliveries where user_id=%s and event_code='owner_payout_paid'",
                    (account['id'],)) == []


def test_texto_do_email_de_teste_avisa_que_nada_foi_enviado():
    from app.services.notifications import render
    marked = {'valor': 'R$ 3,00', 'marca_teste': owner_payouts.TEST_LABEL}
    assert render('Venda concluída: {valor}', marked, False).startswith('[TESTE, sem dinheiro real] ')
    assert 'Nenhum Pix foi enviado' in render('<p>Enviado</p>', marked, True)
    assert render('Venda concluída: {valor}', {'valor': 'R$ 3,00'}, False) == 'Venda concluída: R$ 3,00'


@pytest.mark.parametrize('app_env,expected', [(None, False), ('', False), ('staging', True)])
def test_sem_app_env_declarado_o_teste_nao_liga(monkeypatch, app_env, expected):
    from app.config import Settings
    monkeypatch.setenv('TEST_PAYOUTS_ENABLED', '1')
    if app_env is None:
        monkeypatch.delenv('APP_ENV', raising=False)
    else:
        monkeypatch.setenv('APP_ENV', app_env)
    assert Settings().test_payouts_enabled is expected


def test_origem_a_conferir_nao_entra_pelo_ramo_de_teste(world, freeze, monkeypatch):
    owner, _, admin, rid = _owner_sale(world, freeze)
    with tx() as conn:  # live, sem corte payments_real_since: nem real nem teste
        conn.execute("update payments set provider='mercadopago', provider_environment='live' where reservation_id=%s", (rid,))
    _enable(monkeypatch, owner['id'])
    freeze(at(9, 9))
    assert _schedule() == 0 and _payouts() == []


def test_streamer_aguarda_sete_dias_exatos(world, freeze, monkeypatch):
    from datetime import timedelta
    admin, streamer, account, _ = _streamer_sale(world, freeze)
    _enable(monkeypatch, streamer['id'], account['id'])
    with tx() as conn:
        sale = one(conn, """select p.approved_at from payments p
            join streamer_commissions c on c.reservation_id=p.reservation_id
            where c.streamer_id=%s and p.status='approved' and not p.is_duplicate""", (streamer['id'],))
    deadline = sale['approved_at'] + timedelta(days=7)
    freeze(deadline - timedelta(microseconds=1))
    assert admin.get(f"/admin/streamers/{streamer['id']}").json()['test_available_cents'] == 0
    freeze(deadline)
    assert admin.get(f"/admin/streamers/{streamer['id']}").json()['test_available_cents'] > 0
