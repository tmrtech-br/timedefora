"""Card #333: cofre PSN cifrado por outro usuário Windows não trava o agente. Somente dados falsos."""
import base64
import os
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from consoleagent.psn_routes import create_psn_router
from remoteplay.psn import accounts
from remoteplay.psn.accounts import MAGIC, RELOGIN_MESSAGE, AccountError, PsnAccountStore
from remoteplay.psn.secrets import DpapiError, DpapiKeyError

AUTH = {'authorization': 'Bearer token-falso'}


class Protector:
    """Simula o DPAPI: cada "usuário" só abre o que ele mesmo cifrou."""

    def __init__(self, user=b'novo:', failure=None):
        self.user, self.failure = user, failure

    def encrypt(self, value):
        return self.user + value

    def decrypt(self, value):
        if self.failure:
            raise self.failure
        if not value.startswith(self.user):
            raise DpapiKeyError('outro usuário')
        return value[len(self.user):]


def old_vault(path):
    PsnAccountStore(path, Protector(b'antigo:')).upsert('a', 'Conta falsa', status='linked')
    return path.read_bytes()


def aside(path):
    return list(path.parent.glob(path.name + '.ilegivel-*'))


def test_unreadable_vault_is_preserved_and_store_starts_empty(tmp_path):
    path = tmp_path / 'vault'
    original = old_vault(path)
    store = PsnAccountStore(path, Protector())
    assert store.get('a') is None and not path.exists()
    assert [p.read_bytes() for p in aside(path)] == [original]
    assert store.missing_message('padrão') == RELOGIN_MESSAGE
    store.upsert('a', 'Conta falsa', status='linked')
    assert PsnAccountStore(path, Protector()).get('a')['status'] == 'linked'
    assert [p.read_bytes() for p in aside(path)] == [original]


def test_second_unreadable_vault_does_not_overwrite_the_first(tmp_path):
    path = tmp_path / 'vault'
    old_vault(path)
    PsnAccountStore(path, Protector())
    old_vault(path)
    PsnAccountStore(path, Protector())
    assert len(aside(path)) == 2


def test_race_moving_a_new_vault_gives_it_back(tmp_path, monkeypatch):
    path = tmp_path / 'vault'
    old = old_vault(path)
    store = PsnAccountStore.__new__(PsnAccountStore)
    store.path = path
    novo = b'cofre-novo-valido'
    real_rename = os.rename
    def swap_then_rename(src, dst):
        if Path(src) == path:     # outro processo grava o login novo logo antes do rename
            path.write_bytes(novo)
        return real_rename(src, dst)
    monkeypatch.setattr(accounts.os, 'rename', swap_then_rename)
    with pytest.raises(AccountError):
        store._set_aside(store._stat(), old)
    monkeypatch.undo()
    assert path.read_bytes() == novo and aside(path) == []


def test_missing_message_only_while_vault_is_empty(tmp_path):
    path = tmp_path / 'vault'
    old_vault(path)
    store = PsnAccountStore(path, Protector())
    assert store.missing_message('padrão') == RELOGIN_MESSAGE
    store.upsert('a', 'Conta falsa', status='linked')
    assert store.missing_message('padrão') == 'padrão'


@pytest.mark.parametrize('failure', [DpapiError('passageira'), OSError('E/S'), MemoryError()])
def test_transient_failure_keeps_vault_in_place(tmp_path, failure):
    path = tmp_path / 'vault'
    original = old_vault(path)
    with pytest.raises(AccountError):
        PsnAccountStore(path, Protector(b'antigo:', failure))
    assert path.read_bytes() == original and not aside(path)


@pytest.mark.parametrize('content', [b'texto em claro', MAGIC + b'@@nao-base64'])
def test_damaged_file_is_not_moved(tmp_path, content):
    path = tmp_path / 'vault'
    path.write_bytes(content)
    with pytest.raises(AccountError):
        PsnAccountStore(path, Protector())
    assert path.read_bytes() == content and not aside(path)


def test_locked_read_is_retried_and_never_overwritten(tmp_path, monkeypatch):
    path = tmp_path / 'vault'
    writer = PsnAccountStore(path, Protector())
    writer.upsert('a', 'Conta falsa')
    reader = PsnAccountStore(path, Protector())
    writer.upsert('b', 'Outra falsa')
    os.utime(path, ns=(1, 1))
    real = Path.read_bytes
    monkeypatch.setattr(Path, 'read_bytes', lambda self: (_ for _ in ()).throw(PermissionError('travado')))
    for _ in range(2):                      # a segunda chamada não pode usar a cópia antiga
        with pytest.raises(AccountError):
            reader.upsert('c', 'Terceira')
    monkeypatch.setattr(Path, 'read_bytes', real)
    assert reader.get('b') and not aside(path)


def test_failed_rename_does_not_continue_empty(tmp_path, monkeypatch):
    path = tmp_path / 'vault'
    original = old_vault(path)

    def locked(*_):
        raise PermissionError('travado')
    monkeypatch.setattr(accounts.os, 'rename', locked)
    with pytest.raises(AccountError):
        PsnAccountStore(path, Protector())
    assert path.read_bytes() == original


def client(tmp_path):
    app = FastAPI()
    app.include_router(create_psn_router('token-falso', tmp_path / 'vault', Protector()))
    return TestClient(app)


def test_routes_report_new_login_and_revocations_succeed(tmp_path):
    remote, ps_app = tmp_path / 'vault', tmp_path / 'vault.app'
    old_vault(remote)
    old_vault(ps_app)
    api = client(tmp_path)
    base = f'/v1/psn/accounts/{uuid4()}'

    for response in (api.get(base, headers=AUTH), api.post(base + '/test', headers=AUTH),
                     api.post(base + '/devices', headers=AUTH)):
        assert response.status_code in (404, 422)
        assert response.json()['message'] == RELOGIN_MESSAGE
    revoked = api.post(base + '/app-link/revoke', headers=AUTH, json={'vault_ref': str(uuid4())})
    assert revoked.status_code == 200 and revoked.json() == {'ok': True}
    assert api.post(base + '/disable', headers=AUTH).json()['ok'] is True
    assert api.delete(base, headers=AUTH).json() == {'ok': True}
    assert len(aside(remote)) == 1 and len(aside(ps_app)) == 1


@pytest.mark.skipif(os.name != 'nt', reason='DPAPI real requer Windows')
def test_real_dpapi_unknown_master_key_is_classified_as_unreadable(tmp_path):
    from remoteplay.psn.secrets import WindowsDpapi
    dpapi = WindowsDpapi()
    blob = bytearray(dpapi.encrypt(b'{}'))
    blob[24] ^= 0xFF                        # GUID da chave-mestra: como um blob de outro usuário/PC
    with pytest.raises(DpapiKeyError):
        dpapi.decrypt(bytes(blob))
    path = tmp_path / 'vault'
    path.write_bytes(MAGIC + base64.b64encode(bytes(blob)))
    assert PsnAccountStore(path).get('a') is None
    assert len(aside(path)) == 1
