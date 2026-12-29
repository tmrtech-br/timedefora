"""P8 exercitado em banco descartável com transporte Stripe substituído."""
from datetime import timedelta

from psycopg.types.json import Jsonb

from app.core import timeutil
from app.core.db import one, tx
from app.services import stripe_accounts, stripe_readiness
from conftest import add_pix, admin_api, at, login, make_user, reserve
from test_card473_publicar_exige_pix import _owner_console
from test_card499_streamers import _coupon, _streamer
from test_card597_cadastro import connect  # noqa: F401
from test_card597_stripe import use_stripe
from test_repasses import _console_do_dono


def test_parametro_exige_superadmin_mfa_e_motivo():
    admin, _ = admin_api('admin_p8', role='admin')
    super_sem_mfa = login(make_user('super_p8_sem_mfa', roles=('client', 'superadmin')))
    sup, _ = admin_api('super_p8')
    url = '/admin/settings/stripe_required_to_publish'
    assert admin.put(url, json={'value': True, 'reason': 'teste do parâmetro'}).status_code == 403
    assert super_sem_mfa.put(url, json={'value': True, 'reason': 'teste do parâmetro'}).status_code == 403
    assert sup.put(url, json={'value': True, 'reason': 'x'}).status_code == 422
    assert sup.put(url, json={'value': True, 'reason': 'teste do parâmetro'}).status_code == 200


def test_publicacao_rele_conta_e_exige_pix(world, connect, monkeypatch):  # noqa: F811
    api, owner, cid = _owner_console(world, 'dono_publicacao_p8')
    _, supervisor = admin_api('super_restricao_p8')
    use_stripe(owner, monkeypatch=monkeypatch)
    connect.accounts['fixture'] = {'id': 'acct_publish_p8', 'capability': 'restricted'}
    with tx() as conn:
        add_pix(conn, owner['id'])
        conn.execute("insert into stripe_accounts(user_id, account_id, status) values (%s,'acct_publish_p8','active')", (owner['id'],))
        conn.execute("insert into global_settings(key,value) values ('stripe_required_to_publish',%s)", (Jsonb(True),))
    refused = api.post(f'/owner/consoles/{cid}/publish')
    assert refused.status_code == 409 and refused.json()['code'] == 'stripe_account_required'
    with tx() as conn:
        assert one(conn, "select 1 from notification_deliveries where user_id=%s and event_code='stripe_account_status'", (owner['id'],))
        assert one(conn, "select 1 from notification_deliveries where user_id=%s and event_code='staff_incident'", (supervisor['id'],))
    connect.set_capability('active')
    accepted = api.post(f'/owner/consoles/{cid}/publish')
    assert accepted.status_code == 200
    with tx() as conn:
        conn.execute('delete from owner_payout_destinations where user_id=%s', (owner['id'],))
    assert api.post(f'/owner/consoles/{cid}/unpublish').status_code == 200
    refused_pix = api.post(f'/owner/consoles/{cid}/publish')
    assert refused_pix.status_code == 409 and refused_pix.json()['code'] == 'pix_required'


def test_cupom_de_comissao_exige_conta_ativa(world, connect, monkeypatch):  # noqa: F811
    payee = make_user('streamer_p8')
    use_stripe(payee, monkeypatch=monkeypatch)
    connect.accounts['fixture'] = {'id': 'acct_streamer_p8', 'capability': 'restricted'}
    with tx() as conn:
        conn.execute("insert into stripe_accounts(user_id, account_id, status) values (%s,'acct_streamer_p8','active')", (payee['id'],))
        conn.execute("insert into global_settings(key,value) values ('stripe_required_to_publish',%s)", (Jsonb(True),))
    admin, _ = admin_api('admin_streamer_p8')
    streamer = _streamer(admin, owner_user_id=str(payee['id']))
    refused = _coupon(admin, streamer)
    assert refused.status_code == 409 and refused.json()['code'] == 'stripe_account_required'
    connect.set_capability('active')
    assert _coupon(admin, streamer).status_code == 201


def test_restricao_impede_renovacao_mas_nao_antecipacao_do_fim(world, connect, monkeypatch):  # noqa: F811
    payee = make_user('streamer_renovacao_p8')
    use_stripe(payee, monkeypatch=monkeypatch)
    connect.accounts['fixture'] = {'id': 'acct_renew_p8', 'capability': 'active'}
    with tx() as conn:
        conn.execute("insert into stripe_accounts(user_id, account_id, status) values (%s,'acct_renew_p8','active')", (payee['id'],))
        conn.execute("insert into global_settings(key,value) values ('stripe_required_to_publish',%s)", (Jsonb(True),))
    admin, _ = admin_api('admin_renovacao_p8')
    streamer = _streamer(admin, owner_user_id=str(payee['id']))
    end = timeutil.now() + timedelta(days=5)
    coupon = _coupon(admin, streamer, valid_until=end.isoformat())
    assert coupon.status_code == 201
    path = f"/admin/coupons/{coupon.json()['id']}"
    connect.set_capability('restricted')
    assert admin.patch(path, json={'valid_until': (end - timedelta(days=1)).isoformat()}).status_code == 200
    refused = admin.patch(path, json={'valid_until': (end + timedelta(days=1)).isoformat()})
    assert refused.status_code == 409 and refused.json()['code'] == 'stripe_account_required'


def test_restricao_bloqueia_nova_reserva_sem_alterar_existente(world, freeze, connect, monkeypatch):  # noqa: F811
    owner = make_user('dono_p8', roles=('client', 'owner'))
    _console_do_dono(world, owner)
    use_stripe(owner, monkeypatch=monkeypatch)
    connect.accounts['fixture'] = {'id': 'acct_p8', 'capability': 'active'}
    with tx() as conn:
        conn.execute("insert into stripe_accounts(user_id, account_id, status) values (%s,%s,'active')", (owner['id'], 'acct_p8'))
        conn.execute("insert into global_settings(key,value) values ('stripe_required_to_publish',%s)", (Jsonb(True),))
    freeze(at(2, 8))
    player = login(make_user('jogador_p8'))
    first = reserve(player, world, 10, 'scheduled', at(2, 9))
    assert first.status_code == 201
    rid = first.json()['id']
    connect.set_capability('restricted')
    second = reserve(login(make_user('jogador_p8_outro')), world, 10, 'scheduled', at(2, 9, 30))
    assert second.status_code == 409
    with tx() as conn:
        assert one(conn, 'select status from reservations where id=%s', (rid,))['status'] == 'pending_payment'
        assert one(conn, 'select status from stripe_accounts where user_id=%s', (owner['id'],))['status'] == 'restricted'
        assert one(conn, 'select is_published from consoles where id=%s', (world['console']['id'],))['is_published']


def test_verificacao_de_um_titular_nao_libera_outro(connect, monkeypatch):  # noqa: F811
    first = make_user('titular_p8_a')
    second = make_user('titular_p8_b')
    use_stripe(first, second, monkeypatch=monkeypatch)
    connect.accounts['a'] = {'id': 'acct_p8_a', 'capability': 'active'}
    connect.accounts['b'] = {'id': 'acct_p8_b', 'capability': 'restricted'}
    with tx() as conn:
        conn.execute("insert into global_settings(key,value) values ('stripe_required_to_publish',%s)", (Jsonb(True),))
        for user, account in ((first, 'acct_p8_a'), (second, 'acct_p8_b')):
            conn.execute("insert into stripe_accounts(user_id, account_id, status) values (%s,%s,'active')", (user['id'], account))
    first_token = stripe_readiness.prepare(first['id'])
    second_token = stripe_readiness.prepare(second['id'])
    with tx() as conn:
        assert stripe_readiness.ready(conn, first['id'], first_token)
        assert not stripe_readiness.ready(conn, second['id'], first_token)
        assert not stripe_readiness.booking_ready(conn, second['id'], second_token)


def test_desvinculo_nao_reabre_reservas_nem_reutiliza_chave_de_criacao(connect, monkeypatch):  # noqa: F811
    user = make_user('titular_p8_desvinculo')
    use_stripe(user, monkeypatch=monkeypatch)
    with tx() as conn:
        conn.execute("insert into global_settings(key,value) values ('stripe_required_to_publish',%s)", (Jsonb(True),))
        before = one(conn, """insert into stripe_accounts(user_id, account_id, status)
                              values (%s,'acct_unlink_p8','active') returning created_at""", (user['id'],))
    stripe_accounts.unlink(user['id'], user['id'], 'cadastro incorreto')
    with tx() as conn:
        after = one(conn, 'select account_id, status, created_at from stripe_accounts where user_id=%s', (user['id'],))
        assert after['account_id'] is None and after['status'] == 'restricted'
        assert int(after['created_at'].timestamp()) > int(before['created_at'].timestamp())
    assert stripe_readiness.prepare(user['id']) is None
