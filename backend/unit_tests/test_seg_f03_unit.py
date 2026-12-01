"""Regressões isoladas: nenhum pool ou serviço externo é usado."""
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.core import timeutil
from app.core.deps import Principal
from app.core.errors import AppError
from app.routers import play
from app.services import sessions


def principal(**kw):
    values = dict(user_id='staff', session_id='sid', username='staff', full_name='Equipe',
                  email='staff@example.invalid', status='active', email_verified=True,
                  roles={'admin'}, mfa_enabled=True, mfa_verified=True)
    return Principal(**(values | kw))


@pytest.fixture(autouse=True)
def clock():
    timeutil.set_now(datetime(2026, 12, 1, tzinfo=timezone.utc))
    yield
    timeutil.set_now(None)


class ReachedAuthorizedCode(Exception):
    pass


@pytest.mark.parametrize('route,menu,path,role', [
    ('reservation', 'reservas', '/admin/reservations', 'operator'),
    ('payment', 'financeiro', '/admin/payments', 'admin'),
    ('ticket', 'suporte', '/admin/support/tickets/{tid}', 'operator'),
    ('reply', 'suporte', '/admin/support/tickets/{tid}/messages', 'operator'),
    ('session', 'sessoes', '/admin/sessions', 'operator'),
])
@pytest.mark.parametrize('mode', ['no_mfa', 'no_factor', 'menu_denied', 'action_denied',
                                  'role_denied', 'client', 'authorized', 'owner', 'config_mfa_off'])
def test_f03_every_object_path(monkeypatch, route, menu, path, role, mode):
    p = principal()
    if mode == 'no_mfa': p.mfa_verified = False
    if mode == 'no_factor': p.mfa_enabled = False
    if mode == 'config_mfa_off':
        monkeypatch.setattr(play.settings, 'require_admin_mfa', False)
        p.mfa_verified = False
    if mode == 'menu_denied': p.permissions = {f'menu:{menu}': False}
    if mode == 'action_denied': p.permissions = {f'action:{"POST" if route == "reply" else "GET"}:{path}': False}
    if mode == 'role_denied': p.permissions = {f'level:{role}': False}
    if mode in ('client', 'owner'): p.roles = {'client'}
    if mode == 'owner': p.mfa_enabled = p.mfa_verified = False
    row = dict(user_id=p.user_id if mode == 'owner' else 'other', hidden_by_user_at=None, console_id='console')
    @contextmanager
    def tx(): yield SimpleNamespace(execute=lambda *a: SimpleNamespace(fetchone=lambda: row))
    def reached(*a, **kw): raise ReachedAuthorizedCode()
    monkeypatch.setattr(play, 'tx', tx)
    monkeypatch.setattr(sessions, 'tx', tx)
    monkeypatch.setattr(play, 'one', lambda *a: dict(row))
    monkeypatch.setattr(play, '_reservation_view', reached)
    monkeypatch.setattr(play, 'jsonable', reached)
    monkeypatch.setattr(play.support, 'ticket_messages', reached)
    monkeypatch.setattr(play.support, 'reply', reached)
    monkeypatch.setattr(sessions, 'console_ref', reached)
    calls = dict(reservation=lambda: play.get_reservation('rid', p), payment=lambda: play.payment_status('pid', p),
                 ticket=lambda: play.ticket('tid', p), reply=lambda: play.reply('tid', SimpleNamespace(body='Resposta'), p),
                 session=lambda: sessions.session_state(p, 'sid'))
    if mode in ('authorized', 'owner'):
        with pytest.raises(ReachedAuthorizedCode): calls[route]()
    else:
        with pytest.raises(AppError) as exc: calls[route]()
        assert exc.value.status in (403, 404)
