"""Card 485 (B): o notify do pagamento simulado responde sem esperar o preparo do console.

Usa um servidor HTTP real: o TestClient só devolve a resposta depois das tarefas de segundo plano,
então não serve para provar que a requisição não esperou o preparo.
"""
import socket
import threading
import time
from contextlib import contextmanager

import httpx
import pytest
import uvicorn

from app import worker
from app.core.db import one, tx
from app.gamebridge import AdapterError
from app.gamebridge.registry import _ADAPTERS
from app.main import app

from conftest import at, login, make_user, reserve


def _row(sql, *args):
    with tx() as conn:
        return one(conn, sql, args)


def _wait(check, seconds=10):
    limit = time.monotonic() + seconds
    while time.monotonic() < limit:
        if check():
            return True
        time.sleep(0.05)
    return False


@contextmanager
def _server():
    with socket.socket() as probe:
        probe.bind(('127.0.0.1', 0))
        port = probe.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, host='127.0.0.1', port=port, lifespan='off', log_level='warning'))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    try:
        assert _wait(lambda: server.started)
        yield f'http://127.0.0.1:{port}'
    finally:
        server.should_exit = True
        thread.join(20)


def _checkout(world, freeze):
    freeze(at(2, 8, 0))
    user = login(make_user('jogador_485'))
    rid = reserve(user, world, 10).json()['id']
    pid = user.post(f'/reservations/{rid}/checkout', json={'method': 'pix'}).json()['payment_id']
    return user, rid, pid


def _notify(base, user, pid, outcome='approved'):
    client = user.c
    return httpx.post(f'{base}/payments/simulated/{pid}/notify', json={'outcome': outcome},
                      headers={'x-csrf-token': client.cookies.get('lp_csrf') or '',
                               'cookie': '; '.join(f'{c.name}={c.value}' for c in client.cookies.jar)},
                      timeout=5)


def _slow_prepare(monkeypatch):
    """Preparo parado até `release`, como um console demorando para acordar."""
    started, release, calls = threading.Event(), threading.Event(), []
    sim = _ADAPTERS['simulated']
    original = sim.prepare_console

    def prepare(ref, game):
        calls.append(ref.console_id)
        started.set()
        release.wait(15)
        return original(ref, game)

    monkeypatch.setattr(sim, 'prepare_console', prepare)
    return started, release, calls


def test_notify_responde_com_preparo_em_andamento_e_tela_e_join_funcionam(world, freeze, monkeypatch):
    user, rid, pid = _checkout(world, freeze)
    started, release, calls = _slow_prepare(monkeypatch)
    with _server() as base:
        try:
            response = _notify(base, user, pid)   # antes da correção: ReadTimeout, preso no preparo
            assert response.status_code == 200 and response.json()['status'] == 'approved'
            assert started.wait(5)
            assert _row('select status from reservations where id=%s', rid)['status'] == 'confirmed'

            room = user.get(f'/reservations/{rid}/waiting-room').json()
            assert room['status'] == 'confirmed'
            assert room['console_ready'] is False and room['can_join'] is False
            assert room['preparation']['status'] == 'pending'

            early = user.post(f'/reservations/{rid}/join', json={'input_device': 'gamepad'})
            assert early.status_code == 409 and early.json()['code'] == 'console_preparing'

            again = _notify(base, user, pid)
            assert again.status_code == 200 and again.json()['status'] == 'approved'
        finally:
            release.set()
        assert _wait(lambda: _row('select status from console_preparations where reservation_id=%s', rid)['status'] == 'ready')
    assert len(calls) == 1   # sala, join e notify repetido não abriram outra tentativa
    assert _row('select count(*) as n from payments where reservation_id=%s', rid)['n'] == 1
    assert user.post(f'/reservations/{rid}/join', json={'input_device': 'gamepad'}).status_code == 200


@pytest.mark.parametrize('error', [AdapterError('offline', 'Agente fora do ar.'), RuntimeError('falha inesperada')],
                         ids=['adaptador', 'inesperada'])
def test_falha_do_preparo_em_segundo_plano_mantem_pagamento_e_e_retentada(world, freeze, monkeypatch, caplog, error):
    user, rid, pid = _checkout(world, freeze)
    sim = _ADAPTERS['simulated']
    original = sim.prepare_console

    def fail(ref, game):
        raise error

    monkeypatch.setattr(sim, 'prepare_console', fail)
    response = user.post(f'/payments/simulated/{pid}/notify', json={'outcome': 'approved'})

    assert response.status_code == 200 and response.json()['status'] == 'approved'
    assert _row('select status from payments where id=%s', pid)['status'] == 'approved'
    assert _row('select status from reservations where id=%s', rid)['status'] == 'confirmed'
    prep = _row('select status, last_message, attempt_until from console_preparations where reservation_id=%s', rid)
    assert prep['status'] == 'pending' and prep['attempt_until'] is None
    if isinstance(error, AdapterError):
        assert prep['last_message'] == error.message
    else:
        assert f'Falha ao adiantar a preparação da reserva {rid}' in caplog.text

    monkeypatch.setattr(sim, 'prepare_console', original)
    worker.tick()
    assert _row('select status from console_preparations where reservation_id=%s', rid)['status'] == 'ready'


def test_recusa_nao_agenda_preparo(world, freeze, monkeypatch):
    user, rid, pid = _checkout(world, freeze)
    _, _, calls = _slow_prepare(monkeypatch)
    response = user.post(f'/payments/simulated/{pid}/notify', json={'outcome': 'rejected'})
    assert response.status_code == 200 and response.json()['status'] == 'rejected'
    assert not calls
