"""Testes unitários do registro de requisições lentas (>= 1s) no middleware HTTP."""
import logging

from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from app import main


def _setup_clock(monkeypatch):
    ticks = {'now': 100.0}
    monkeypatch.setattr(main, 'monotonic', lambda: ticks['now'])
    return ticks


def _add_route(monkeypatch, path: str, endpoint, methods=('GET',)):
    route = APIRoute(path, endpoint, methods=list(methods))
    monkeypatch.setattr(main.app.router, 'routes', [*main.app.router.routes, route])


def test_logs_warning_for_slow_request_without_sensitive_data(monkeypatch, caplog):
    ticks = _setup_clock(monkeypatch)
    monkeypatch.setattr(main, '_maintenance_status', lambda: None)

    def slow_game(id: str):
        ticks['now'] += 1.25
        return {'ok': True}

    _add_route(monkeypatch, '/__slow_test/games/{id}', slow_game)
    client = TestClient(main.app)

    with caplog.at_level(logging.WARNING, logger='locaplay'):
        resp = client.get(
            '/__slow_test/games/jogo-secreto-999?token=segredo&page=2',
            headers={
                'X-Forwarded-For': '203.0.113.9',
                'Authorization': 'Bearer super-secreto',
                'X-Request-ID': 'req-id-secreto',
            },
        )

    assert resp.status_code == 200
    warnings = [r for r in caplog.records if r.name == 'locaplay' and r.levelno == logging.WARNING]
    assert len(warnings) == 1
    msg = warnings[0].getMessage()
    assert 'GET' in msg
    assert '/__slow_test/games/{id}' in msg
    assert '200' in msg
    assert '1250' in msg
    for forbidden in ('jogo-secreto-999', 'token', 'segredo', 'page=2', '203.0.113.9', 'Bearer', 'super-secreto', 'req-id-secreto'):
        assert forbidden not in msg


def test_logs_warning_at_exact_one_second_threshold(monkeypatch, caplog):
    ticks = _setup_clock(monkeypatch)
    monkeypatch.setattr(main, '_maintenance_status', lambda: None)

    def boundary():
        ticks['now'] += 1.0
        return {'ok': True}

    _add_route(monkeypatch, '/__slow_test/boundary', boundary)
    client = TestClient(main.app)

    with caplog.at_level(logging.WARNING, logger='locaplay'):
        resp = client.get('/__slow_test/boundary')

    assert resp.status_code == 200
    warnings = [r for r in caplog.records if r.name == 'locaplay' and r.levelno == logging.WARNING]
    assert len(warnings) == 1
    msg = warnings[0].getMessage()
    assert '/__slow_test/boundary' in msg
    assert '1000' in msg


def test_does_not_log_warning_below_one_second(monkeypatch, caplog):
    ticks = _setup_clock(monkeypatch)
    monkeypatch.setattr(main, '_maintenance_status', lambda: None)

    def fast():
        ticks['now'] += 0.999
        return {'ok': True}

    _add_route(monkeypatch, '/__slow_test/fast', fast)
    client = TestClient(main.app)

    with caplog.at_level(logging.WARNING, logger='locaplay'):
        resp = client.get('/__slow_test/fast')

    assert resp.status_code == 200
    warnings = [r for r in caplog.records if r.name == 'locaplay' and r.levelno == logging.WARNING]
    assert warnings == []


def test_logs_unmatched_route_without_real_url(monkeypatch, caplog):
    ticks = _setup_clock(monkeypatch)

    def slow_maintenance_check():
        ticks['now'] += 1.5
        return None

    monkeypatch.setattr(main, '_maintenance_status', slow_maintenance_check)
    client = TestClient(main.app)

    with caplog.at_level(logging.WARNING, logger='locaplay'):
        resp = client.get('/__nao_existe/identificador-123?secret=1')

    assert resp.status_code == 404
    warnings = [r for r in caplog.records if r.name == 'locaplay' and r.levelno == logging.WARNING]
    assert len(warnings) == 1
    msg = warnings[0].getMessage()
    assert '<unmatched>' in msg
    assert '404' in msg
    assert '1500' in msg
    assert '__nao_existe' not in msg
    assert 'identificador-123' not in msg
    assert 'secret' not in msg


def test_logs_warning_when_handler_raises_500(monkeypatch, caplog):
    ticks = _setup_clock(monkeypatch)
    monkeypatch.setattr(main, '_maintenance_status', lambda: None)

    def failing(id: str):
        ticks['now'] += 1.1
        raise RuntimeError('boom')

    _add_route(monkeypatch, '/__slow_test/fail/{id}', failing, methods=('POST',))
    client = TestClient(main.app, raise_server_exceptions=False)

    with caplog.at_level(logging.WARNING, logger='locaplay'):
        resp = client.post('/__slow_test/fail/abc-123', json={'cpf': '000'})

    assert resp.status_code == 500
    warnings = [r for r in caplog.records if r.name == 'locaplay' and r.levelno == logging.WARNING]
    assert len(warnings) == 1
    msg = warnings[0].getMessage()
    assert 'POST' in msg
    assert '/__slow_test/fail/{id}' in msg
    assert '500' in msg
    assert '1100' in msg
    assert 'abc-123' not in msg
    assert '000' not in msg
