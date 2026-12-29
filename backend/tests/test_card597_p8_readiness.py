"""P8 exercitado em banco descartável com transporte Stripe substituído."""
from datetime import timedelta
from concurrent.futures import ThreadPoolExecutor

import pytest
from psycopg.types.json import Jsonb

from app.core import timeutil
from app.core.errors import AppError
from app.core.db import insert, one, tx
from app.services import stripe_accounts, stripe_readiness, console_profiles, scheduling
from conftest import add_pix, admin_api, at, login, make_user, pay, reserve, link_streamers
from test_card473_publicar_exige_pix import _owner_console
from test_card499_streamers import _coupon, _streamer
from test_card597_cadastro import connect  # noqa: F401
from test_card597_stripe import use_stripe
from test_repasses import _console_do_dono
from test_recuperacao import _falhou_durante_sessao


def test_parametro_exige_superadmin_mfa_e_motivo():
    admin, _ = admin_api('admin_p8', role='admin')
    super_sem_mfa = login(make_user('super_p8_sem_mfa', roles=('client', 'superadmin')))
    sup, _ = admin_api('super_p8')
    url = '/admin/settings/stripe_required_to_publish'
    assert admin.put(url, json={'value': True, 'reason': 'teste do parâmetro'}).status_code == 403
    assert super_sem_mfa.put(url, json={'value': True, 'reason': 'teste do parâmetro'}).status_code == 403
    assert sup.put(url, json={'value': True, 'reason': 'x'}).status_code == 422
    assert sup.put(url, json={'value': True, 'reason': 'teste do parâmetro'}).status_code == 200


def test_remarcacao_nao_cria_reserva_em_console_restrito(world, freeze, connect, monkeypatch):  # noqa: F811
    player, rid, _ = _falhou_durante_sessao(world, freeze)
    owner = make_user('dono_remarcacao_p8', roles=('client', 'owner'))
    _console_do_dono(world, owner)
    use_stripe(owner, monkeypatch=monkeypatch)
    with tx() as conn:
        conn.execute("insert into stripe_accounts(user_id, account_id, status) values (%s,'acct_recovery_p8','restricted')", (owner['id'],))
        conn.execute("insert into global_settings(key,value) values ('stripe_required_to_publish',%s)", (Jsonb(True),))
    result = player.post(f'/reservations/{rid}/reschedule', json={'game_id': str(world['game']['id']),
                         'console_id': str(world['console']['id'])})
    assert result.status_code == 409
    with tx() as conn:
        assert not one(conn, 'select 1 from reservations where rescheduled_from=%s', (rid,))


def test_republicacao_restrita_preserva_marca_e_avisa(world, connect, monkeypatch):  # noqa: F811
    _, owner, cid = _owner_console(world, 'dono_perfil_p8')
    _, supervisor = admin_api('super_perfil_p8')
    use_stripe(owner, monkeypatch=monkeypatch)
    connect.accounts['fixture'] = {'id': 'acct_profile_p8', 'capability': 'restricted'}
    with tx() as conn:
        add_pix(conn, owner['id'])
        conn.execute("insert into stripe_accounts(user_id, account_id, status) values (%s,'acct_profile_p8','active')", (owner['id'],))
        conn.execute("insert into global_settings(key,value) values ('stripe_required_to_publish',%s)", (Jsonb(True),))
        conn.execute('update consoles set is_published=true where id=%s', (cid,))
        state = console_profiles.activate_deadline(conn, cid)
        conn.execute("update console_game_assignments set ends_at=ends_at+interval '8 days'")
        assert console_profiles.expire_deadlines(conn, state['deadline'] + timedelta(seconds=1), strict=True)['expired'] == 1
    token = stripe_readiness.prepare(owner['id'])
    with tx() as conn:
        console_profiles.deactivate_requirement(conn, cid, stripe_tokens={str(owner['id']): token})
        row = one(conn, 'select is_published, profile_unpublished_revision from consoles where id=%s', (cid,))
        assert not row['is_published'] and row['profile_unpublished_revision'] is not None
        assert one(conn, "select 1 from notification_deliveries where user_id=%s and event_code='staff_incident'", (supervisor['id'],))


def test_remarcacao_da_equipe_nao_move_para_console_restrito(world, freeze, connect, monkeypatch):  # noqa: F811
    owner = make_user('dono_remarcacao_admin_p8', roles=('client', 'owner'))
    _console_do_dono(world, owner)
    other_owner = make_user('outro_dono_p8', roles=('client', 'owner'))
    with tx() as conn:
        other = insert(conn, 'consoles', {'code': 'AAA-ALT', 'name': 'Outro console',
            'platform_id': world['platform']['id'], 'status': 'online', 'owner_user_id': other_owner['id']})
        insert(conn, 'console_connection_configs', {'console_id': other['id'], 'method': 'simulated', 'validated_at': at(2, 7),
            'video_validated_at': at(2, 7), 'audio_validated_at': at(2, 7), 'control_validated_at': at(2, 7), 'heartbeat_validated_at': at(2, 7)})
        insert(conn, 'owner_console_rates', {'console_id': other['id'], 'min_minutes': 10, 'max_minutes': 120,
                                             'rate_unit': 'minute', 'rate_cents': 100})
        insert(conn, 'console_game_assignments', {'console_id': other['id'], 'game_id': world['game']['id'],
                                                   'starts_at': at(2, 8), 'ends_at': at(2, 10)})
        conn.execute('update consoles set is_published=true where id=%s', (other['id'],))
    freeze(at(2, 8))
    player = login(make_user('jogador_remarc_p8'))
    reservation = reserve(player, world, 10, 'scheduled', at(2, 9), console_id=str(world['console']['id']))
    assert reservation.status_code == 201
    rid = reservation.json()['id']
    assert pay(player, rid).status_code == 200
    use_stripe(owner, monkeypatch=monkeypatch)
    with tx() as conn:
        conn.execute("insert into stripe_accounts(user_id, account_id, status) values (%s,'acct_admin_resched_p8','restricted')", (owner['id'],))
        conn.execute("insert into global_settings(key,value) values ('stripe_required_to_publish',%s)", (Jsonb(True),))
        before = one(conn, 'select console_id, owner_user_id, owner_share_bps from reservations where id=%s', (rid,))
        slots = scheduling.find_slots(conn, world['game']['id'], 10, 'scheduled', at(2, 9, 30), today_only=False)
        assert any(str(slot.console_id) == str(other['id']) for slot in slots)
    admin, _ = admin_api('admin_remarcacao_p8')
    result = admin.post(f'/admin/reservations/{rid}/reschedule', json={'start_at': at(2, 9, 30).isoformat(), 'reason': 'Teste de remarcação'})
    assert result.status_code == 409 and result.json()['code'] == 'slot_unavailable'
    assert 'estorno' in result.json()['detail']
    with tx() as conn:
        after = one(conn, 'select console_id, owner_user_id, owner_share_bps from reservations where id=%s', (rid,))
    assert before == after


def test_alerta_deduplica_concorrencia_preservando_conta_causa_e_estado(world, freeze, caplog):
    _, supervisor = admin_api('super_alerta_p8')
    first = make_user('alerta_dono_a')
    second = make_user('alerta_dono_b')
    freeze(at(2, 8))
    with tx() as conn:
        conn.execute("insert into stripe_accounts(user_id, account_id, status) values (%s,'acct_alerta_a','active')", (first['id'],))
    with ThreadPoolExecutor(max_workers=4) as executor:
        list(executor.map(lambda _: stripe_readiness._unavailable(first['id'], 'provider'), range(8)))
    stripe_readiness._unavailable(first['id'], 'configuration')
    stripe_readiness._unavailable(second['id'], 'provider')
    with tx() as conn:
        conn.execute("update stripe_accounts set account_id='acct_alerta_b' where user_id=%s", (first['id'],))
    stripe_readiness._unavailable(first['id'], 'provider')
    freeze(at(2, 9))
    stripe_readiness._unavailable(first['id'], 'provider')
    with tx() as conn:
        notices = conn.execute("select dedupe_key from notification_deliveries where user_id=%s and event_code='staff_incident'", (supervisor['id'],)).fetchall()
        stripe_accounts._changed(conn, first['id'], 'pending', 'restricted')
        stripe_accounts._changed(conn, first['id'], 'pending', 'restricted')
        stripe_accounts._changed(conn, first['id'], 'restricted', 'active')
        states = conn.execute("select dedupe_key from notification_deliveries where user_id=%s and event_code='stripe_account_status'", (first['id'],)).fetchall()
    assert len(notices) == 5
    assert len(states) == 2
    assert caplog.text.count('Verificação Stripe indisponível') == 12


def test_indisponibilidade_avisa_e_preserva_reserva_de_conta_ativa(world, connect, monkeypatch, caplog):  # noqa: F811
    owner = make_user('dono_offline_p8', roles=('client', 'owner'))
    _console_do_dono(world, owner)
    _, supervisor = admin_api('super_offline_p8')
    use_stripe(owner, monkeypatch=monkeypatch)
    with tx() as conn:
        conn.execute("insert into stripe_accounts(user_id, account_id, status) values (%s,'acct_offline_p8','active')", (owner['id'],))
        conn.execute("insert into global_settings(key,value) values ('stripe_required_to_publish',%s)", (Jsonb(True),))
    def unavailable(*args, **kwargs):
        raise RuntimeError('simulada')
    monkeypatch.setattr(stripe_accounts.StripeProvider, 'request_v2', unavailable)
    token = stripe_readiness.prepare(owner['id'])
    with tx() as conn:
        assert stripe_readiness.booking_ready(conn, owner['id'], token)
        with pytest.raises(AppError) as error:
            stripe_readiness.require(conn, owner['id'], token)
        assert error.value.code == 'stripe_unavailable'
        assert one(conn, "select 1 from notification_deliveries where user_id=%s and event_code='staff_incident'", (supervisor['id'],))
    assert 'indisponível' in caplog.text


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
    link_streamers()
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
    link_streamers()
    end = timeutil.now() + timedelta(days=5)
    coupon = _coupon(admin, streamer, valid_until=end.isoformat())
    assert coupon.status_code == 201
    path = f"/admin/coupons/{coupon.json()['id']}"
    connect.set_capability('restricted')
    assert admin.patch(path, json={'valid_until': (end - timedelta(days=1)).isoformat()}).status_code == 200
    refused = admin.patch(path, json={'valid_until': (end + timedelta(days=1)).isoformat()})
    assert refused.status_code == 409 and refused.json()['code'] == 'stripe_account_required'


@pytest.mark.parametrize('mode', ['commission', 'resume', 'limit', 'user_limit'])
def test_edicao_nao_ativa_comissao_com_conta_restrita(world, connect, monkeypatch, mode):  # noqa: F811
    payee = make_user('streamer_edicao_p8')
    use_stripe(payee, monkeypatch=monkeypatch)
    connect.accounts['fixture'] = {'id': 'acct_edit_p8', 'capability': 'active'}
    with tx() as conn:
        conn.execute("insert into stripe_accounts(user_id, account_id, status) values (%s,'acct_edit_p8','active')", (payee['id'],))
        conn.execute("insert into global_settings(key,value) values ('stripe_required_to_publish',%s)", (Jsonb(True),))
    admin, _ = admin_api('admin_edicao_p8')
    streamer = _streamer(admin, bps=0 if mode == 'commission' else 1000, owner_user_id=str(payee['id']))
    link_streamers()
    coupon = _coupon(admin, streamer, max_redemptions=2)
    assert coupon.status_code == 201
    if mode == 'resume':
        assert admin.patch(f"/admin/streamers/{streamer['id']}", json={'status': 'paused'}).status_code == 200
    connect.set_capability('restricted')
    if mode in ('limit', 'user_limit'):
        result = admin.patch(f"/admin/coupons/{coupon.json()['id']}", json={'max_redemptions': 3} if mode == 'limit' else {'per_user_limit': 51})
    else:
        result = admin.patch(f"/admin/streamers/{streamer['id']}", json={'commission_bps': 1000} if mode == 'commission' else {'status': 'active'})
    assert result.status_code == 409 and result.json()['code'] == 'stripe_account_required'


def test_trocar_o_proprietario_do_cadastro_nao_troca_o_recebedor(world, connect, monkeypatch):  # noqa: F811
    first = make_user('streamer_titular_a_p8')
    second = make_user('streamer_titular_b_p8')
    use_stripe(first, second, monkeypatch=monkeypatch)
    connect.accounts['a'] = {'id': 'acct_change_a', 'capability': 'active'}
    connect.accounts['b'] = {'id': 'acct_change_b', 'capability': 'restricted'}
    with tx() as conn:
        conn.execute("insert into global_settings(key,value) values ('stripe_required_to_publish',%s)", (Jsonb(True),))
        for user, account in ((first, 'acct_change_a'), (second, 'acct_change_b')):
            conn.execute("insert into stripe_accounts(user_id, account_id, status) values (%s,%s,'active')", (user['id'], account))
    admin, _ = admin_api('admin_troca_p8')
    streamer = _streamer(admin, owner_user_id=str(first['id']))
    link_streamers()
    assert _coupon(admin, streamer).status_code == 201
    result = admin.patch(f"/admin/streamers/{streamer['id']}", json={'owner_user_id': str(second['id'])})
    # Card 597 S1: `owner_user_id` é só antifraude; o recebedor continua sendo a conta vinculada.
    assert result.status_code == 200, result.text
    with tx() as conn:
        assert stripe_readiness.streamer_user(conn, streamer['id']) == first['id']


def test_reducao_de_comissao_com_conta_restrita_e_permitida(world, connect, monkeypatch):  # noqa: F811
    payee = make_user('streamer_red_p8')
    use_stripe(payee, monkeypatch=monkeypatch)
    connect.accounts['fixture'] = {'id': 'acct_reduce_p8', 'capability': 'active'}
    with tx() as conn:
        conn.execute("insert into stripe_accounts(user_id, account_id, status) values (%s,'acct_reduce_p8','active')", (payee['id'],))
        conn.execute("insert into global_settings(key,value) values ('stripe_required_to_publish',%s)", (Jsonb(True),))
    admin, _ = admin_api('admin_red_p8')
    streamer = _streamer(admin, owner_user_id=str(payee['id']))
    link_streamers()
    assert _coupon(admin, streamer).status_code == 201
    connect.set_capability('restricted')
    result = admin.patch(f"/admin/streamers/{streamer['id']}", json={'commission_bps': 500})
    assert result.status_code == 200 and result.json()['commission_bps'] == 500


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


def test_desvinculo_restrito_com_flag_desligada_nao_reabre_apos_ativacao(connect, monkeypatch):  # noqa: F811
    user = make_user('titular_p8_baixa')
    use_stripe(user, monkeypatch=monkeypatch)
    with tx() as conn:
        conn.execute("insert into stripe_accounts(user_id,account_id,status) values (%s,'acct_baixa_p8','restricted')", (user['id'],))
    stripe_accounts.unlink(user['id'], user['id'], 'cadastro incorreto')
    with tx() as conn:
        conn.execute("insert into global_settings(key,value) values ('stripe_required_to_publish',%s)", (Jsonb(True),))
    token = stripe_readiness.prepare(user['id'])
    with tx() as conn:
        assert not stripe_readiness.booking_ready(conn, user['id'], token)
