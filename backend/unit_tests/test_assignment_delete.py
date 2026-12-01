"""Exclusão administrativa preserva o vínculo e serializa com reservas."""
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
import sys

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.core.deps import Principal
from app.core.errors import AppError
from app.routers import admin


@pytest.fixture
def deletion(monkeypatch):
    calls, audits = [], []
    state = dict(reservation=False, session=False, preparation=False, missing=False)
    assignment = dict(id='assignment', console_id='console', game_id='game', status='active')

    class Connection:
        def execute(self, sql, params=None):
            calls.append((sql, params))
            if sql.startswith('update console_game_assignments'):
                assignment['status'] = 'cancelled'
            return self

        def fetchone(self):
            sql = calls[-1][0]
            if 'from console_game_assignments' in sql:
                return None if state['missing'] else assignment.copy()
            if 'from game_sessions' in sql:
                return {'id': 'session'} if state['session'] else None
            if 'from console_preparations' in sql:
                return {'id': 'preparation'} if state['preparation'] else None
            if 'from reservations' in sql:
                return {'id': 'reservation'} if state['reservation'] else None
            return {'id': 'console'}

    @contextmanager
    def transaction():
        yield Connection()

    monkeypatch.setattr(admin, 'tx', transaction)
    monkeypatch.setattr(admin, 'audit_event', lambda *a, **kw: audits.append((a, kw)))
    return SimpleNamespace(calls=calls, audits=audits, state=state, assignment=assignment)


def remove():
    return admin.delete_assignment('assignment', admin.DeleteIn(reason='Exclusão do vínculo'),
                                   SimpleNamespace(user_id='admin'))


def test_delete_unused_is_soft_and_audited(deletion):
    assert remove() == {'ok': True}
    assert deletion.assignment['status'] == 'cancelled'
    assert len(deletion.audits) == 1
    assert deletion.audits[0][0][1:4] == ('assignment.cancelled', 'console_game_assignments', 'assignment')
    writes = [sql for sql, _ in deletion.calls if sql.startswith(('update ', 'delete ', 'insert '))]
    assert len(writes) == 1 and writes[0].startswith('update console_game_assignments')


@pytest.mark.parametrize(('usage', 'code'), [
    ('reservation', 'assignment_has_reservations'),
    ('session', 'assignment_has_session'),
    ('preparation', 'assignment_has_preparation'),
])
def test_delete_refuses_usage_without_writes(deletion, usage, code):
    deletion.state[usage] = True
    with pytest.raises(AppError) as error:
        remove()
    assert error.value.status == 409 and error.value.code == code
    assert deletion.assignment['status'] == 'active'
    assert not deletion.audits


def test_locks_console_before_assignment_and_usage_checks(deletion):
    remove()
    queries = [sql for sql, _ in deletion.calls]
    console_lock = next(i for i, sql in enumerate(queries) if 'from consoles' in sql and 'for update' in sql)
    assignment_lock = next(i for i, sql in enumerate(queries) if 'from console_game_assignments' in sql and 'for update' in sql)
    usage = next(i for i, sql in enumerate(queries) if 'from reservations' in sql)
    assert console_lock < assignment_lock < usage


def test_missing_assignment(deletion):
    deletion.state['missing'] = True
    with pytest.raises(AppError) as error:
        remove()
    assert error.value.status == 404
    assert not deletion.audits


@pytest.mark.parametrize('roles', [set(), {'client'}, {'operator'}])
def test_delete_requires_admin_before_transaction(deletion, roles):
    app = FastAPI()
    app.include_router(admin.router)
    from app.core.deps import current_user
    app.dependency_overrides[current_user] = lambda: Principal(
        user_id='user', session_id='session', username='test', full_name='Test', email='test@example.test',
        status='active', email_verified=True, roles=roles)

    @app.exception_handler(AppError)
    async def handle_error(request, error):
        from fastapi.responses import JSONResponse
        return JSONResponse({'code': error.code}, status_code=error.status)

    response = TestClient(app).request('DELETE', '/admin/assignments/00000000-0000-0000-0000-000000000001',
                                       json={'reason': 'Exclusão do vínculo'})
    assert response.status_code == 403
    assert not deletion.calls
