"""Contratos HTTP do modo manutenção."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from threading import Barrier

from conftest import Api, admin_api, at, login, make_user, reserve


def schedule(api, start=at(2, 8), end=at(2, 9)):
    return api.put('/admin/maintenance', json={
        'starts_at': start.isoformat(), 'ends_at': end.isoformat(), 'message': 'Manutenção em teste.',
    })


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
