"""Card #333: logins PSN viajam no cofre por senha e voltam cifrados para o usuário novo. Dados falsos."""
import base64
import json
import os
from pathlib import Path
import sys
from unittest.mock import Mock

import pytest

from installer import engine, psn
from installer.engine import Installer, Settings
from installer.vault import DpapiKeyError, VaultError, dpapi, protect_secret, seal, unseal
from installer.files import verify_manifest

PASSWORD = 'Senha-publica-teste-333'
SECRET = 'refresh-token-FALSO-333'
ACCOUNTS = {'a': {'id': 'a', 'label': 'Conta falsa ç', 'refresh_token': SECRET}}
ESSENTIAL = {name + '.dpapi': 'public-test' for name in
             ('db-password', 'api-app-secret', 'deletion-hmac-key', 'tunnel-token')}
windows = pytest.mark.skipif(os.name != 'nt', reason='DPAPI requer Windows')


def write(repo, filename, accounts, foreign=False):
    blob = bytearray(dpapi(json.dumps(accounts, ensure_ascii=False).encode('utf-8')))
    if foreign:
        blob[24] ^= 0xFF                    # GUID da chave-mestra desconhecido: outro usuário/PC
    path = psn.data_dir(repo) / filename
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(psn.MAGIC + base64.b64encode(bytes(blob)))
    return path


def settings(tmp_path, mode):
    return Settings(tmp_path / 'backup', tmp_path / mode, PASSWORD, mode,
                    tmp_path / 'user', tmp_path / f'local-{mode}', tmp_path / 'roaming')


def assert_no_plaintext(root):
    for path in root.rglob('*'):
        if path.is_file():
            assert SECRET.encode() not in path.read_bytes(), path.name


@windows
def test_save_then_restore_reencrypts_without_plaintext(tmp_path, monkeypatch):
    save = Installer(settings(tmp_path, 'save'))
    save.s.tdf.mkdir(parents=True)
    (save.s.tdf / 'db-password.dpapi').write_text(protect_secret('public-test'), encoding='ascii')
    for filename in psn.FILES.values():
        write(save.s.repo, filename, ACCOUNTS)
    monkeypatch.setattr(engine, 'no_orca', Mock())
    monkeypatch.setattr(engine, 'command', Mock())
    save.save()
    verify_manifest(save.s.backup)
    assert_no_plaintext(tmp_path)
    values = unseal((save.s.backup / 'segredos.tdfvault').read_bytes(), PASSWORD)
    assert set(psn.FILES) <= set(values) and not save.s.warnings

    restore = Installer(settings(tmp_path, 'restore'))
    restore.s.backup.mkdir(exist_ok=True)
    (restore.s.backup / 'segredos.tdfvault').write_bytes(seal({**values, **ESSENTIAL}, PASSWORD))
    monkeypatch.setattr(engine, 'protect_secret', lambda value: 'encrypted-public-test')
    restore.secrets()
    assert not set(psn.FILES) & {p.name for p in restore.s.tdf.iterdir()}
    restore.psn_logins()
    restore.psn_logins()
    for filename in psn.FILES.values():
        assert psn._open(psn.data_dir(restore.s.repo) / filename) == ACCOUNTS
    assert_no_plaintext(tmp_path)

    # O agente abre o arquivo recriado.
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / 'agent'))
    from remoteplay.psn.accounts import PsnAccountStore
    store = PsnAccountStore(psn.data_dir(restore.s.repo) / 'psn_accounts.json.dpapi')
    assert store.get('a') == ACCOUNTS['a']


@windows
def test_old_vault_without_psn_restores_normally_with_warning(tmp_path):
    install = Installer(settings(tmp_path, 'restore'))
    install.s.backup.mkdir()
    (install.s.backup / 'segredos.tdfvault').write_bytes(seal(ESSENTIAL, PASSWORD))
    install.psn_logins()
    assert not psn.data_dir(install.s.repo).exists()
    assert 'login Sony' in install.s.warnings[0]


@windows
def test_restore_keeps_local_login_and_preserves_unreadable_file(tmp_path):
    repo = tmp_path / 'repo'
    values = {'psn-agent-accounts.dpapi': json.dumps({'a': {'label': 'backup'}, 'b': {'label': 'backup'}}),
              'psn-agent-app-accounts.dpapi': json.dumps(ACCOUNTS)}
    write(repo, 'psn_accounts.json.dpapi', {'a': {'label': 'local'}})
    foreign = write(repo, 'psn_app_accounts.json.dpapi', {}, foreign=True)
    original = foreign.read_bytes()
    psn.restore(repo, values)
    assert psn._open(psn.data_dir(repo) / 'psn_accounts.json.dpapi') == {
        'a': {'label': 'local'}, 'b': {'label': 'backup'}}
    assert psn._open(foreign) == ACCOUNTS
    assert [p.read_bytes() for p in foreign.parent.glob(foreign.name + '.ilegivel-*')] == [original]


@windows
def test_export_reports_unreadable_without_touching_it(tmp_path):
    repo = tmp_path / 'repo'
    path = write(repo, 'psn_accounts.json.dpapi', ACCOUNTS, foreign=True)
    before = path.read_bytes()
    with pytest.raises(DpapiKeyError):
        psn._open(path)
    assert psn.export(repo) == ({}, ['psn_accounts.json.dpapi'])
    assert path.read_bytes() == before


def test_export_fails_on_damaged_file(tmp_path):
    path = psn.data_dir(tmp_path) / 'psn_accounts.json.dpapi'
    path.parent.mkdir(parents=True)
    path.write_bytes(b'lixo')
    with pytest.raises(VaultError):
        psn.export(tmp_path)


def test_remote_play_tools_install_only_missing_and_never_block(tmp_path, monkeypatch):
    install = Installer(settings(tmp_path, 'restore'))
    run = Mock(side_effect=engine.StageError('falhou'))
    monkeypatch.setattr(engine, 'command', run)
    monkeypatch.setattr(engine, 'REMOTE_PLAY_TOOLS',
                        (('Ja.Instalado', lambda: True), ('Falta.Pacote', lambda: False)))
    install.remote_play_tools()
    install.remote_play_tools()
    assert [call.args[0][3] for call in run.call_args_list] == ['Falta.Pacote', 'Falta.Pacote']
    assert len(install.s.warnings) == 1 and 'Falta.Pacote' in install.s.warnings[0]


def test_required_package_ids():
    assert [package for package, _ in engine.REMOTE_PLAY_TOOLS] == [
        'StreetPea.chiaki-ng', 'PlayStation.PSRemotePlay', 'ViGEm.ViGEmBus']
