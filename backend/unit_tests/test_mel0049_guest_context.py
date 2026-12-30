from types import SimpleNamespace

import pytest

from app.core.errors import AppError
from app.services import multiplayer


def ref():
    return SimpleNamespace(platform_code='PS5', method='remote_play_native',
                           settings={'network_route': 'internet_psn', 'central_exclusion_enabled': True})


def reservation():
    return {'player_count': 2, 'user_id': 'u', 'game_id': 'g', 'console_id': 'c'}


def test_guest_context_only_for_authorized_valid_configuration(monkeypatch):
    monkeypatch.setattr(multiplayer, 'require_access', lambda *args: None)
    validated = []
    monkeypatch.setattr(multiplayer, 'validate_guest', lambda *args, **kwargs: validated.append((args, kwargs)))
    row = {'multiplayer_sale_enabled': True, 'multiplayer_primary_suspended': False,
           'multiplayer_primary_needs_review': False, 'guest_psn_account_id': 'id',
           'decision': 'approved', 'account_id': '000123', 'agent_id': 'agent'}
    monkeypatch.setattr(multiplayer, 'one', lambda *args: row)
    assert multiplayer.prepare_guest_context(object(), reservation(), ref()) == {
        'player_count': 2, 'guest_account_id': '123'}
    assert validated[0][1]['agent_id'] == 'agent'
    for field, value in [('multiplayer_sale_enabled', False), ('decision', 'rejected'),
                         ('multiplayer_primary_suspended', True)]:
        with monkeypatch.context() as context:
            context.setattr(multiplayer, 'one', lambda *args: {**row, field: value})
            with pytest.raises(AppError):
                multiplayer.prepare_guest_context(object(), reservation(), ref())


def test_solo_does_not_read_guest_account(monkeypatch):
    monkeypatch.setattr(multiplayer, 'one', lambda *args: pytest.fail('não consultar conta B'))
    assert multiplayer.prepare_guest_context(object(), {'player_count': 1}, ref()) is None
