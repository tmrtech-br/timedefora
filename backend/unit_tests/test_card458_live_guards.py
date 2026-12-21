from types import SimpleNamespace

import pytest

from app.core.errors import AppError
from app.routers import admin


@pytest.mark.parametrize('enabled,verified', [(False, False), (True, False), (False, True)])
def test_live_setting_always_requires_enabled_and_verified_mfa(monkeypatch, enabled, verified):
    monkeypatch.setattr(admin, 'is_allowed', lambda *args: True)
    principal = SimpleNamespace(has=lambda role: True, permissions={}, mfa_enabled=enabled, mfa_verified=verified)
    with pytest.raises(AppError) as error:
        admin.put_setting('payments_live', admin.SettingIn(value=True, reason='ativação autorizada'), principal)
    assert error.value.status == 403


def test_live_setting_requires_reason(monkeypatch):
    monkeypatch.setattr(admin, 'is_allowed', lambda *args: True)
    principal = SimpleNamespace(has=lambda role: True, permissions={}, mfa_enabled=True, mfa_verified=True)
    with pytest.raises(AppError) as error:
        admin.put_setting('payments_live', admin.SettingIn(value=True, reason='abc'), principal)
    assert error.value.status == 422


def test_live_setting_requires_superadmin(monkeypatch):
    monkeypatch.setattr(admin, 'is_allowed', lambda *args: True)
    principal = SimpleNamespace(has=lambda role: role != 'superadmin', permissions={}, mfa_enabled=True, mfa_verified=True)
    with pytest.raises(AppError) as error:
        admin.put_setting('payments_live', admin.SettingIn(value=True, reason='ativação autorizada'), principal)
    assert error.value.status == 403
