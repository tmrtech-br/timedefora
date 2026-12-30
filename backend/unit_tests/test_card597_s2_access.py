from contextlib import nullcontext

import pytest

from app.core.deps import Principal
from app.core.errors import AppError
from app.routers import streamer_portal


def principal(roles=()):
    return Principal(user_id='user', session_id='session', username='user', full_name='User',
                     email='test@example.invalid', status='active', email_verified=True, roles=set(roles))


def test_linked_streamer_checks_current_terms_for_owner(monkeypatch):
    monkeypatch.setattr(streamer_portal, 'tx', lambda: nullcontext(object()))
    monkeypatch.setattr(streamer_portal.streamer_terms, 'promote', lambda conn: None)
    monkeypatch.setattr(streamer_portal.streamer_link, 'linked', lambda conn, user: {'id': 'mine', 'status': 'active'})
    monkeypatch.setattr(streamer_portal, 'one', lambda *args: None)
    with pytest.raises(AppError) as exc:
        streamer_portal.linked_streamer(principal(('owner',)))
    assert exc.value.status == 403
    assert exc.value.code == 'streamer_terms_required'


def test_linked_streamer_rejects_staff_and_unlinked(monkeypatch):
    monkeypatch.setattr(streamer_portal, 'tx', lambda: nullcontext(object()))
    monkeypatch.setattr(streamer_portal.streamer_terms, 'promote', lambda conn: None)
    monkeypatch.setattr(streamer_portal.streamer_link, 'linked', lambda conn, user: None)
    for roles, expected in [(('operator',), 'staff_not_allowed'), ((), 'streamer_not_linked')]:
        with pytest.raises(AppError) as exc:
            streamer_portal.linked_streamer(principal(roles))
        assert exc.value.code == expected


def test_linked_streamer_uses_session_identity(monkeypatch):
    monkeypatch.setattr(streamer_portal, 'tx', lambda: nullcontext(object()))
    monkeypatch.setattr(streamer_portal.streamer_terms, 'promote', lambda conn: None)
    monkeypatch.setattr(streamer_portal.streamer_link, 'linked',
                        lambda conn, user: {'id': user + '-streamer', 'status': 'active'})
    monkeypatch.setattr(streamer_portal, 'one', lambda *args: {'accepted': 1})
    p = principal()
    assert streamer_portal.linked_streamer(p) == (p, {'id': 'user-streamer', 'status': 'active'})
