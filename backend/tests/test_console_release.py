"""Testes do endpoint POST /admin/consoles/{cid}/release (MEL-0073)."""
from uuid import uuid4

import pytest

from app.core import timeutil
from app.core.db import insert, one, tx
from app.gamebridge.contract import AdapterError, AdapterResult
from app.gamebridge.registry import _ADAPTERS
from app.services import sessions
from conftest import admin_api, at, login, make_user, pay, reserve


def _audit_for_release(console_id):
    with tx() as conn:
        return one(
            conn,
            """select actor_user_id, reason, details
               from audit_logs
               where action='console.released' and table_name='consoles' and record_id=%s
               order by id desc limit 1""",
            (str(console_id),),
        )


def _console_for_platform(world, platform_code: str):
    if platform_code == 'PS5':
        return world['console']
    now = timeutil.now()
    with tx() as conn:
        plat = one(conn, 'select id from platforms where code=%s', (platform_code,))
        assert plat is not None
        console = insert(
            conn,
            'consoles',
            {
                'code': f'{platform_code}-01',
                'name': f'{platform_code} nº 01',
                'platform_id': plat['id'],
                'status': 'online',
                'agent_id': world['agent']['id'],
            },
        )
        insert(
            conn,
            'console_connection_configs',
            {
                'console_id': console['id'],
                'method': 'simulated',
                'agent_id': world['agent']['id'],
                'connection_status': 'online',
                'video_validated_at': now,
                'audio_validated_at': now,
                'control_validated_at': now,
                'heartbeat_validated_at': now,
                'validated_at': now,
            },
        )
        conn.execute('update consoles set is_published=true where id=%s', (console['id'],))
        return console


@pytest.mark.parametrize('platform_code', ['PS4', 'PS5'])
def test_release_console_success(world, monkeypatch, platform_code):
    console = _console_for_platform(world, platform_code)
    api, chefe = admin_api('super_release', role='superadmin')
    called = []
    adapter = _ADAPTERS['simulated']
    orig_disconnect = adapter.disconnect

    def spy_disconnect(ref):
        called.append(ref.console_id)
        return orig_disconnect(ref)

    monkeypatch.setattr(adapter, 'disconnect', spy_disconnect)
    reason = f'Console {platform_code} travado após queda de energia'
    res = api.post(f"/admin/consoles/{console['id']}/release", json={'reason': reason})
    assert res.status_code == 200, res.text
    assert res.json()['ok'] is True
    assert called == [str(console['id'])]

    audit = _audit_for_release(console['id'])
    assert audit is not None
    assert str(audit['actor_user_id']) == str(chefe['id'])
    assert audit['reason'] == reason
    assert audit['details']['result'] == 'ok'
    assert audit['details']['actor_user_id'] == str(chefe['id'])


@pytest.mark.parametrize('role', ['admin', 'operator'])
def test_release_console_forbidden_for_staff_below_superadmin(world, role):
    api, _ = admin_api(f'user_{role}', role=role)
    res = api.post(
        f"/admin/consoles/{world['console']['id']}/release",
        json={'reason': 'Tentativa sem permissão de superadmin'},
    )
    assert res.status_code == 403


def test_release_console_forbidden_for_owner_and_client(world):
    owner = make_user('proprietario_console')
    with tx() as conn:
        conn.execute('update consoles set owner_user_id=%s where id=%s', (owner['id'], world['console']['id']))
    owner_api = login(owner)
    res = owner_api.post(
        f"/admin/consoles/{world['console']['id']}/release",
        json={'reason': 'Proprietário tentando liberar console'},
    )
    assert res.status_code == 403


def test_release_console_active_session_returns_409(world, freeze):
    player = make_user('jogador_ativo')
    player_api = login(player)
    r = reserve(player_api, world, 10, mode='scheduled', start_at=at(2, 8))
    assert r.status_code == 201, r.text
    res_id = r.json()['id']
    assert pay(player_api, res_id).status_code == 200

    freeze(at(2, 8, 1))
    with tx() as conn:
        row = one(conn, 'select * from reservations where id=%s', (res_id,))
        sessions.prepare_session(conn, row)

    api, _ = admin_api('super_busy', role='superadmin')
    res = api.post(
        f"/admin/consoles/{world['console']['id']}/release",
        json={'reason': 'Tentativa durante sessão de jogo em andamento'},
    )
    assert res.status_code == 409, res.text
    assert res.json()['code'] == 'active_session'


def test_release_console_agent_unavailable_returns_error_and_audits(world, monkeypatch):
    api, chefe = admin_api('super_offline', role='superadmin')
    adapter = _ADAPTERS['simulated']

    def fail_disconnect(ref):
        raise AdapterError('agent_unreachable', 'Agente indisponível no momento.')

    monkeypatch.setattr(adapter, 'disconnect', fail_disconnect)
    reason = 'Agente offline durante tentativa de liberação'
    res = api.post(f"/admin/consoles/{world['console']['id']}/release", json={'reason': reason})
    assert res.status_code == 502, res.text
    assert res.json()['code'] == 'agent_unreachable'

    audit = _audit_for_release(world['console']['id'])
    assert audit is not None
    assert str(audit['actor_user_id']) == str(chefe['id'])
    assert audit['reason'] == reason
    assert audit['details']['result'] == 'failed'
    assert audit['details']['error_code'] == 'agent_unreachable'


def test_release_console_not_ok_result_returns_error_and_audits(world, monkeypatch):
    api, chefe = admin_api('super_not_ok', role='superadmin')
    adapter = _ADAPTERS['simulated']
    monkeypatch.setattr(
        adapter,
        'disconnect',
        lambda ref: AdapterResult(ok=False, simulated=False, message='O agente recusou o encerramento.'),
    )
    reason = 'Agente retornou resultado negativo na liberação'
    res = api.post(f"/admin/consoles/{world['console']['id']}/release", json={'reason': reason})
    assert res.status_code == 502, res.text
    assert res.json()['code'] == 'release_failed'

    audit = _audit_for_release(world['console']['id'])
    assert audit is not None
    assert str(audit['actor_user_id']) == str(chefe['id'])
    assert audit['reason'] == reason
    assert audit['details']['result'] == 'failed'


@pytest.mark.parametrize('payload', [{}, {'reason': 'curto'}, {'reason': '          '}, {'reason': 'x' * 501}])
def test_release_console_requires_valid_reason(world, payload):
    api, _ = admin_api('super_reason', role='superadmin')
    res = api.post(f"/admin/consoles/{world['console']['id']}/release", json=payload)
    assert res.status_code == 422


def test_release_console_not_found(world):
    api, _ = admin_api('super_nf', role='superadmin')
    res = api.post(f'/admin/consoles/{uuid4()}/release', json={'reason': 'Console inexistente no cadastro'})
    assert res.status_code == 404
