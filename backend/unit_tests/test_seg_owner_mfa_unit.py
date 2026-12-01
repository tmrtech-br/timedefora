"""Visão do proprietário pelo superadmin exige MFA mesmo fora do painel."""
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4
import sys

import pytest
from starlette.requests import Request

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.core.deps import Principal
from app.core.errors import AppError
from app.routers import owner


@pytest.mark.parametrize('enabled,verified,method,roles,expected', [
    (False, False, 'GET', {'superadmin'}, 'mfa_setup_required'),
    (True, False, 'GET', {'superadmin'}, 'mfa_required'),
    (False, True, 'GET', {'superadmin'}, 'mfa_setup_required'),
    (True, True, 'GET', {'superadmin'}, None),
    (True, True, 'POST', {'superadmin'}, 'forbidden'),
    (False, False, 'GET', {'owner'}, None),
    (False, False, 'POST', {'owner'}, None),
])
def test_owner_view_requires_central_mfa(monkeypatch, enabled, verified, method, roles, expected):
    from app.config import settings
    monkeypatch.setattr(settings, 'require_admin_mfa', False)
    p = Principal('user', 'sid', 'user', 'Pessoa Teste', 'user@example.invalid',
                  'active', True, roles=roles, mfa_enabled=enabled, mfa_verified=verified)
    target = uuid4()
    request = Request(dict(type='http', method=method, path='/owner/consoles',
                           headers=[(b'x-view-owner', str(target).encode())],
                           route=SimpleNamespace(path='/owner/consoles')))
    reads = []
    @contextmanager
    def tx(): yield object()
    def one(*args):
        reads.append(True)
        return {'exists': True}
    monkeypatch.setattr(owner, 'tx', tx)
    monkeypatch.setattr(owner, 'one', one)
    if expected:
        with pytest.raises(AppError) as exc:
            owner.invited_owner(request, p)
        assert exc.value.code == expected
        assert not reads  # Negativa antes de consultar os dados do proprietário.
    else:
        result = owner.invited_owner(request, p)
        if 'superadmin' in roles:
            assert result.user_id == str(target) and result.roles == {'owner'}
            assert request.state.owner_view_by_staff is True
        else:
            assert result is p and not reads
