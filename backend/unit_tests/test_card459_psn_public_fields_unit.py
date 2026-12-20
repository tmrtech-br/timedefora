"""Card 459: garante que nenhum endpoint ou helper de psn_accounts devolve campos de credencial."""
from contextlib import contextmanager
from datetime import datetime, timezone
from unittest.mock import Mock
import uuid

import pytest

from app.routers import owner, psn_accounts

FORBIDDEN_CREDENTIAL_FIELDS = {
    'credentials_enc',
    'access_token',
    'refresh_token',
    'outbound_token_enc',
    'npsso',
    'code_verifier',
    'password_hash',
    'created_by',
    'login_started_at',
    'sony_tested_at',
}


def _full_psn_row(account_id: str, *, agent_id: str | None = None, owner_user_id: str | None = None) -> dict:
    now = datetime(2026, 12, 20, 18, 0, 0, tzinfo=timezone.utc)
    return {
        'id': account_id,
        'agent_id': agent_id,
        'owner_user_id': owner_user_id,
        'label': 'Conta Teste',
        'online_id': 'JogadorPSN',
        'account_id': '1234567890',
        'status': 'linked',
        'last_check_at': now,
        'last_error': '',
        'created_by': str(uuid.uuid4()),
        'created_at': now,
        'updated_at': now,
        'agent_action': None,
        'agent_action_until': None,
        'credentials_enc': 'v1:sentinel-encrypted-blob-never-return',
        'login_started_at': now,
        'sony_tested_at': now,
    }


def _assert_public_only(payload: dict, *, forbidden_values: tuple[str, ...] = ('sentinel-encrypted-blob-never-return',)):
    assert isinstance(payload, dict)
    assert set(payload).issubset(psn_accounts._PUBLIC_ACCOUNT_FIELDS)
    assert not FORBIDDEN_CREDENTIAL_FIELDS.intersection(payload)
    serialized = str(payload)
    for secret in forbidden_values:
        assert secret not in serialized


def test_public_account_strips_non_public_and_credential_fields():
    assert psn_accounts._public_account(None) is None
    row = _full_psn_row(str(uuid.uuid4()), agent_id=str(uuid.uuid4()))
    row['access_token'] = 'tok-acesso-sintetico'
    row['refresh_token'] = 'tok-refresh-sintetico'
    cleaned = psn_accounts._public_account(row)
    _assert_public_only(
        cleaned,
        forbidden_values=('sentinel-encrypted-blob-never-return', 'tok-acesso-sintetico', 'tok-refresh-sintetico'),
    )
    assert cleaned['id'] == row['id']
    assert cleaned['label'] == 'Conta Teste'
    assert cleaned['status'] == 'linked'


def test_create_account_returns_only_public_fields(monkeypatch):
    aid = str(uuid.uuid4())
    agent_id = uuid.uuid4()
    row = _full_psn_row(aid, agent_id=str(agent_id))

    @contextmanager
    def fake_tx(*args, **kwargs):
        yield object()

    monkeypatch.setattr(psn_accounts, 'tx', fake_tx)
    monkeypatch.setattr(psn_accounts, '_agent', lambda conn, ag: {'id': ag})
    monkeypatch.setattr(psn_accounts, 'one', lambda *a, **kw: None)
    monkeypatch.setattr(psn_accounts, 'insert', lambda conn, table, values: dict(row))
    monkeypatch.setattr(psn_accounts, 'audit_event', lambda *a, **kw: None)

    principal = Mock(user_id=str(uuid.uuid4()))
    result = psn_accounts.create_account(
        psn_accounts.NewAccount(label='Conta Teste', agent_id=agent_id),
        principal,
    )
    _assert_public_only(result)
    assert result['id'] == aid
    assert result['label'] == 'Conta Teste'


def test_save_account_change_and_patch_never_return_credentials_enc(monkeypatch):
    aid = uuid.uuid4()
    row = _full_psn_row(str(aid), agent_id=str(uuid.uuid4()))

    @contextmanager
    def fake_tx(*args, **kwargs):
        yield object()

    monkeypatch.setattr(psn_accounts, 'tx', fake_tx)
    monkeypatch.setattr(psn_accounts, '_account', lambda *a, **kw: dict(row))
    monkeypatch.setattr(psn_accounts, 'one', lambda *a, **kw: None)
    monkeypatch.setattr(psn_accounts, 'update', lambda conn, table, rec_id, values: {**row, **values})
    monkeypatch.setattr(psn_accounts, 'audit_event', lambda *a, **kw: None)

    direct = psn_accounts._save_account_change(object(), aid, {'label': 'Novo Rotulo'})
    _assert_public_only(direct)
    assert direct['label'] == 'Novo Rotulo'

    principal = Mock(user_id=str(uuid.uuid4()))
    patched = psn_accounts.change_account(aid, psn_accounts.ChangeAccount(label='Rotulo Editado'), principal)
    _assert_public_only(patched)
    assert patched['label'] == 'Rotulo Editado'


def test_store_server_credentials_persists_encrypted_but_returns_public_only(monkeypatch):
    aid = uuid.uuid4()
    row = _full_psn_row(str(aid), owner_user_id=str(uuid.uuid4()))
    captured = {}

    def fake_update(conn, table, rec_id, values):
        captured.update(values)
        return {**row, **values}

    monkeypatch.setattr(psn_accounts, 'update', fake_update)
    monkeypatch.setattr(psn_accounts.security, 'encrypt', lambda raw: 'v1:cipher-sintetico-guardado')

    result = psn_accounts._store_server_credentials(
        object(),
        aid,
        {'access_token': 'at-sintetico', 'refresh_token': 'rt-sintetico', 'expires_at': 123},
        {'online_id': 'JogadorPSN', 'account_id': '999'},
    )
    assert captured['credentials_enc'] == 'v1:cipher-sintetico-guardado'
    _assert_public_only(
        result,
        forbidden_values=('v1:cipher-sintetico-guardado', 'at-sintetico', 'rt-sintetico'),
    )
    assert result['status'] == 'linked'
    assert result['online_id'] == 'JogadorPSN'


def test_finish_account_login_server_and_agent_branches_return_public_only(monkeypatch):
    aid = uuid.uuid4()
    owner_uid = str(uuid.uuid4())
    now = datetime.now(timezone.utc)
    server_row = _full_psn_row(str(aid), owner_user_id=owner_uid)
    server_row['login_started_at'] = now

    @contextmanager
    def fake_tx(*args, **kwargs):
        yield object()

    monkeypatch.setattr(psn_accounts, 'tx', fake_tx)
    monkeypatch.setattr(psn_accounts, '_account', lambda *a, **kw: dict(server_row))
    monkeypatch.setattr(psn_accounts, 'audit_event', lambda *a, **kw: None)
    monkeypatch.setattr(psn_accounts, 'update', lambda conn, table, rec_id, values: {**server_row, **values})
    monkeypatch.setattr(psn_accounts.security, 'encrypt', lambda raw: 'v1:cipher-server-login')
    monkeypatch.setattr(
        psn_accounts.psn_oauth,
        'login',
        lambda url: (
            {'access_token': 'at-server', 'refresh_token': 'rt-server', 'expires_at': 999},
            {'online_id': 'DonoPSN', 'account_id': '111'},
        ),
    )

    body = psn_accounts.FinishLogin(redirect_url=f'{psn_accounts.psn_oauth.REDIRECT}?code=sintetico')
    server_res = psn_accounts.finish_account_login(aid, body, owner_user_id=owner_uid)
    _assert_public_only(
        server_res,
        forbidden_values=('v1:cipher-server-login', 'sentinel-encrypted-blob-never-return', 'at-server', 'rt-server'),
    )
    assert server_res['status'] == 'linked'
    assert server_res['online_id'] == 'DonoPSN'

    # Caminho do agente (admin, owner_user_id=None): tambem devolve somente campos publicos.
    agent_row = _full_psn_row(str(aid), agent_id=str(uuid.uuid4()))
    monkeypatch.setattr(psn_accounts, '_ready_account', lambda *a, **kw: (dict(agent_row), ('https://agent.invalid', 'tok')))
    monkeypatch.setattr(psn_accounts, '_locked_account', lambda *a, **kw: dict(agent_row))
    monkeypatch.setattr(
        psn_accounts,
        '_send_agent',
        lambda *a, **kw: {'ok': True, 'account': {'online_id': 'AdminPSN', 'account_id': '222'}},
    )
    monkeypatch.setattr(psn_accounts, 'update', lambda conn, table, rec_id, values: {**agent_row, **values})

    agent_res = psn_accounts.finish_account_login(aid, body)
    _assert_public_only(agent_res)
    assert agent_res['status'] == 'linked'
    assert agent_res['online_id'] == 'AdminPSN'


def test_owner_create_account_and_finish_login_never_leak_credentials(monkeypatch):
    aid = str(uuid.uuid4())
    owner_uid = str(uuid.uuid4())
    row = _full_psn_row(aid, owner_user_id=owner_uid)

    @contextmanager
    def fake_tx(*args, **kwargs):
        yield Mock()

    monkeypatch.setattr(owner, 'tx', fake_tx)
    monkeypatch.setattr(owner, 'insert', lambda conn, table, values, returning='*': dict(row))
    monkeypatch.setattr(owner, 'audit_event', lambda *a, **kw: None)
    monkeypatch.setattr(owner, 'prepare_owner_agent', lambda *a, **kw: None)

    principal = Mock(user_id=owner_uid)
    created = owner.create_account(owner.OwnerAccountIn(label='Conta Dono'), principal)
    _assert_public_only(created)

    monkeypatch.setattr(owner.psn_accounts, 'finish_account_login', lambda *a, **kw: psn_accounts._public_account(row))
    finished = owner.finish_login(
        uuid.UUID(aid),
        psn_accounts.FinishLogin(redirect_url=f'{psn_accounts.psn_oauth.REDIRECT}?code=sintetico'),
        principal,
    )
    assert set(finished) == {'id', 'label', 'status', 'online_id'}
    _assert_public_only(finished)
