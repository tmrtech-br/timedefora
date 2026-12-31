from contextlib import contextmanager
from types import SimpleNamespace
from uuid import UUID

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from app.core import db, deps
from app.core.errors import AppError
from app.routers import admin


def test_owner_gate_recovery_release_require_superadmin_and_are_audited(monkeypatch):
    console_id = UUID('00000000-0000-0000-0000-000000000123')
    reason = 'Verificação operacional concluída'
    audit, actors, dispatched = [], [], []

    class Result:
        def __init__(self, row=None, rows=()):
            self.row, self.rows = row, rows
        def fetchone(self):
            return self.row
        def fetchall(self):
            return self.rows

    class Connection:
        def execute(self, sql, params=()):
            if 'select id,physical_device_id' in sql:
                return Result(rows=[{'id': console_id, 'physical_device_id': 'physical', 'owner_user_id': 'owner'}])
            if 'select id from consoles' in sql:
                return Result(rows=[{'id': console_id}])
            if 'update multiplayer_session_gates' in sql:
                return Result(row={'generation': 8})
            if 'insert into multiplayer_session_gates' in sql:
                return Result(row={'generation': 0})
            return Result()

    @contextmanager
    def tx(actor=None):
        actors.append(actor)
        yield Connection()

    def one(_conn, sql, _params):
        if 'owner_user_id from consoles' in sql:
            return {'owner_user_id': 'owner'}
        if 'select id from consoles' in sql:
            return {'id': console_id}
        return None

    def record(_conn, action, _table, record_id, **kwargs):
        audit.append((action, record_id, kwargs))

    ref = SimpleNamespace(platform_code='PS5', method='remote_play_native', owner_user_id='owner',
                          settings={'network_route': 'internet_psn', 'central_exclusion_enabled': True})
    monkeypatch.setattr(admin, 'tx', tx)
    monkeypatch.setattr(admin, 'one', one)
    monkeypatch.setattr(admin, 'console_ref', lambda *_: ref)
    monkeypatch.setattr(admin, 'audit_event', record)
    monkeypatch.setattr(db, 'audit_event', record)
    monkeypatch.setattr(admin.catalog_service, 'invalidate_after_commit', lambda _: None)
    monkeypatch.setattr(admin, 'get_adapter', lambda _: SimpleNamespace(
        connect=lambda target: dispatched.append(target) or SimpleNamespace(ok=True, data={})))

    application = FastAPI()
    application.include_router(admin.router)
    @application.exception_handler(AppError)
    async def app_error(_request: Request, exc: AppError):
        return JSONResponse(status_code=exc.status, content={'code': exc.code})

    def principal(role):
        return deps.Principal(user_id='staff-id', session_id='s', username='staff', full_name='Staff',
                              email='staff@example.invalid', status='active', email_verified=True,
                              roles={role}, mfa_enabled=True, mfa_verified=True)

    with TestClient(application) as client:
        application.dependency_overrides[deps.current_user] = lambda: principal('admin')
        for action in ('release', 'recover', 'enroll'):
            response = client.post(f'/admin/consoles/{console_id}/multiplayer-gate/{action}', json={'reason': reason})
            assert response.status_code == 403
        assert not actors and not audit and not dispatched

        application.dependency_overrides[deps.current_user] = lambda: principal('superadmin')
        for action in ('release', 'recover'):
            response = client.post(f'/admin/consoles/{console_id}/multiplayer-gate/{action}', json={'reason': 'curta'})
            assert response.status_code == 422
        assert not actors and not audit and not dispatched
        for action in ('release', 'recover'):
            response = client.post(f'/admin/consoles/{console_id}/multiplayer-gate/{action}', json={'reason': reason})
            assert response.status_code == 200, response.text
        assert all(actor == 'staff-id' for actor in actors)
        assert [event[0] for event in audit] == ['console.multiplayer_gate_released',
            'console.multiplayer_gate_recovery_requested', 'console.multiplayer_gate_recovery_result']
        assert all(event[1] == console_id and event[2]['reason'] == reason for event in audit)
        assert dispatched == [ref]

        response = client.post(f'/admin/consoles/{console_id}/multiplayer-gate/enroll', json={'reason': reason})
        assert response.status_code == 200, response.text
        assert audit[-1][0] == 'console.multiplayer_gate_enrolled'
        assert audit[-1][2]['reason'] == reason
