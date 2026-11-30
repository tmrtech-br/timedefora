"""Contratos HTTP do modo manutenção."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from threading import Barrier, Event

from conftest import Api, admin_api, at, login, make_user, reserve


def test_manutencao_atrasada_impede_preparacao_e_inicio(world, freeze):
    from app import worker
    from app.core.db import one, tx
    from app.services import maintenance
    from conftest import pay

    admin, _ = admin_api()
    player = login(make_user())
    reserved = reserve(player, world, 10, 'scheduled', at(2, 9))
    assert reserved.status_code == 201, reserved.text
    rid = reserved.json()['id']
    assert pay(player, rid).status_code == 200
    response = admin.put('/admin/maintenance', json={'ends_at': at(2, 8).isoformat()})
    assert response.status_code == 200, response.text

    freeze(at(2, 9))
    worker.tick()
    with tx() as conn:
        assert one(conn, 'select status from reservations where id=%s', (rid,))['status'] == 'needs_resolution'
        assert one(conn, 'select id from console_preparations where reservation_id=%s', (rid,)) is None
        assert one(conn, 'select id from game_sessions where reservation_id=%s', (rid,)) is None
        assert maintenance.intersects(maintenance.booking_block(conn), at(3, 11), at(3, 12))


def test_pode_estender_manutencao_depois_de_encaminhar_reserva_para_resolucao(world, freeze):
    from app import worker
    from conftest import pay

    admin, _ = admin_api()
    player = login(make_user())
    booked = reserve(player, world, 10, 'scheduled', at(2, 9))
    assert booked.status_code == 201, booked.text
    assert pay(player, booked.json()['id']).status_code == 200
    assert admin.put('/admin/maintenance', json={'ends_at': at(2, 8).isoformat()}).status_code == 200
    freeze(at(2, 9))
    worker.tick()

    extended = admin.patch('/admin/maintenance', json={'ends_at': at(2, 10).isoformat()})
    assert extended.status_code == 200, extended.text


def schedule(api, start=at(2, 8), end=at(2, 9)):
    return api.put('/admin/maintenance', json={
        'starts_at': start.isoformat(), 'ends_at': end.isoformat(), 'message': 'Manutenção em teste.',
    })


def test_superadmin_conclui_mfa_em_outra_sessao_durante_manutencao(world, freeze):
    import pyotp
    from app.core import timeutil

    account = make_user(roles=('client', 'superadmin'))
    admin = login(account)
    secret = admin.post('/me/mfa/setup').json()['secret']
    code = pyotp.TOTP(secret).at(timeutil.now())
    assert admin.post('/me/mfa/confirm', json={'code': code}).status_code == 200
    assert admin.put('/admin/maintenance', json={'ends_at': at(2, 8).isoformat()}).status_code == 200

    freeze(at(2, 7, 1))
    other_device = login(account)
    profile = other_device.get('/me/session').json()['user']
    assert 'superadmin' in profile['roles'] and not profile['mfa_verified']
    assert other_device.get('/me').status_code == 503
    assert other_device.delete('/admin/maintenance').status_code == 503
    verified = other_device.post('/auth/mfa/verify', json={'code': pyotp.TOTP(secret).at(timeutil.now())})
    assert verified.status_code == 200, verified.text
    assert other_device.get('/me/session').json()['user']['mfa_verified']
    assert other_device.delete('/admin/maintenance').status_code == 200


def test_superadmin_sem_mfa_pode_cadastrar_durante_manutencao(world):
    import pyotp
    from app.core import timeutil

    admin, _ = admin_api()
    assert admin.put('/admin/maintenance', json={'ends_at': at(2, 8).isoformat()}).status_code == 200
    second = login(make_user('sem_mfa', roles=('client', 'superadmin')))
    profile = second.get('/me/session').json()['user']
    assert not profile['mfa_enabled'] and not profile['maintenance_access']
    assert second.get('/me').status_code == 503
    assert second.delete('/admin/maintenance').status_code == 503
    setup = second.post('/me/mfa/setup')
    assert setup.status_code == 200, setup.text
    code = pyotp.TOTP(setup.json()['secret']).at(timeutil.now())
    assert second.post('/me/mfa/confirm', json={'code': code}).status_code == 200
    assert second.get('/me/session').json()['user']['maintenance_access']
    assert second.delete('/admin/maintenance').status_code == 200


def test_superadmin_com_mfa_opcional_acessa_manutencao_sem_cadastro(world, monkeypatch):
    from app.config import settings

    monkeypatch.setattr(settings, 'require_admin_mfa', False)
    admin = login(make_user(roles=('client', 'superadmin')))
    assert admin.put('/admin/maintenance', json={'ends_at': at(2, 8).isoformat()}).status_code == 200
    profile = admin.get('/me/session').json()['user']
    assert not profile['mfa_enabled'] and not profile['admin_mfa_required']
    assert profile['maintenance_access']
    assert admin.delete('/admin/maintenance').status_code == 200


def test_programacao_bloqueia_so_a_janela_e_encerra_sozinha(world, freeze):
    admin, _ = admin_api()
    player = login(make_user())
    assert schedule(admin).status_code == 200
    assert Api().get('/maintenance').json()['state'] == 'scheduled'
    denied = reserve(player, world, 10, 'scheduled', at(2, 8, 30))
    assert denied.status_code == 409
    assert denied.json()['code'] == 'maintenance_window'
    queued = reserve(player, world, 10)
    assert queued.status_code == 201, queued.text
    assert datetime.fromisoformat(queued.json()['starts_at']) >= at(2, 9)

    freeze(at(2, 8, 15))
    denied = player.get('/me')
    assert denied.status_code == 503
    assert denied.json()['code'] == 'maintenance'
    assert admin.get('/me').status_code == 200
    assert Api().get('/health').status_code == 200
    assert player.post('/auth/logout').status_code == 200

    freeze(at(2, 9))
    assert Api().get('/maintenance').json()['state'] == 'off'


def test_provisoria_valida_impede_manutencao(world, freeze):
    admin, _ = admin_api()
    player = login(make_user())
    reserved = reserve(player, world, 10, 'scheduled', at(2, 8, 30))
    assert reserved.status_code == 201, reserved.text
    denied = schedule(admin)
    assert denied.status_code == 409
    assert denied.json()['conflicts'][0]['code'] == reserved.json()['code']


def test_programacao_e_reserva_concorrentes(world, freeze):
    admin, _ = admin_api()
    player = login(make_user())
    barrier = Barrier(2)

    def program():
        barrier.wait(timeout=10)
        return schedule(admin).status_code

    def book():
        barrier.wait(timeout=10)
        return reserve(player, world, 10, 'scheduled', at(2, 8, 30)).status_code

    with ThreadPoolExecutor(2) as pool:
        program_result = pool.submit(program)
        book_result = pool.submit(book)
        assert (program_result.result(), book_result.result()) in {(200, 409), (409, 201)}


def test_agente_lento_nao_bloqueia_programacao_de_manutencao(world, freeze, monkeypatch):
    from app import worker
    from app.gamebridge.registry import _ADAPTERS
    from conftest import pay

    admin, _ = admin_api()
    player = login(make_user())
    reserved = reserve(player, world, 10, 'scheduled', at(2, 8))
    assert reserved.status_code == 201, reserved.text
    assert pay(player, reserved.json()['id']).status_code == 200
    other = login(make_user('outro_jogador'))
    pending = reserve(other, world, 10, 'scheduled', at(2, 9))
    assert pending.status_code == 201, pending.text
    checkout = other.post(f"/reservations/{pending.json()['id']}/checkout", json={'method': 'pix'})
    assert checkout.status_code == 200, checkout.text
    pid = checkout.json()['payment_id']
    third = login(make_user('terceiro_jogador'))
    adapter = _ADAPTERS['simulated']
    prepare = adapter.prepare_console
    entered = Event()
    release = Event()

    def slow_prepare(*args, **kwargs):
        entered.set()
        assert release.wait(timeout=15)
        return prepare(*args, **kwargs)

    monkeypatch.setattr(adapter, 'prepare_console', slow_prepare)
    freeze(at(2, 8))
    with ThreadPoolExecutor(2) as pool:
        tick = pool.submit(worker.tick)
        try:
            assert entered.wait(timeout=5)
            result = pool.submit(schedule, admin, at(2, 10), at(2, 11))
            assert result.result(timeout=3).status_code == 200
            booked = pool.submit(reserve, third, world, 10, 'scheduled', at(2, 9, 30)).result(timeout=3)
            assert booked.status_code == 201, booked.text
            webhook = pool.submit(other.post, f'/payments/simulated/{pid}/notify',
                                  json={'outcome': 'approved'}).result(timeout=3)
            assert webhook.status_code == 200, webhook.text
        finally:
            release.set()
        assert tick.result(timeout=10)['sessions_started'] == 1
