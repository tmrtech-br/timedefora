"""Card #439: .dpapi mais novo, mensagem Orca Full, relatório de preservados, .config/orca e chiaki-ng.

Somente pastas temporárias, dados falsos e registro em memória (nunca toca arquivos ou registro reais).
"""
from datetime import datetime
import base64
import json
import os
from pathlib import Path
from unittest.mock import Mock

import pytest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PySide6.QtWidgets import QApplication

from installer import app as ui, engine, pack, system
from installer.engine import ESSENTIAL, Installer, StageError
from installer.files import write_manifest
from installer.vault import dpapi, protect_secret, read_secret, seal
from test_backup_modes import PASSWORD, SECRET, isolated, machine, put, restore, save, source  # noqa: F401

pytestmark = pytest.mark.skipif(os.name != 'nt', reason='DPAPI, robocopy e Windows')


class FakeWinReg:
    """Simulação em memória do módulo winreg: nenhum teste toca o registro real do Windows."""
    HKEY_CURRENT_USER = object()
    KEY_READ = 1
    KEY_SET_VALUE = 2
    REG_NONE = 0
    REG_SZ = 1
    REG_EXPAND_SZ = 2
    REG_BINARY = 3
    REG_DWORD = 4
    REG_MULTI_SZ = 7
    REG_QWORD = 11

    class _Handle:
        def __init__(self, path):
            self.path = path

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    def __init__(self, initial=None):
        self.tree = initial or {}

    def _node(self, subkey, create=False):
        parts = [p for p in subkey.split('\\') if p]
        node = self.tree
        for part in parts:
            children = node.setdefault('subkeys', {})
            if part not in children:
                if not create:
                    raise FileNotFoundError(subkey)
                children[part] = {'values': {}, 'subkeys': {}}
            node = children[part]
        return node

    def OpenKey(self, root, subkey, reserved=0, access=0):
        self._node(subkey, create=False)
        return self._Handle(subkey)

    def CreateKeyEx(self, root, subkey, reserved=0, access=0):
        self._node(subkey, create=True)
        return self._Handle(subkey)

    def QueryInfoKey(self, handle):
        node = self._node(handle.path)
        return len(node.get('subkeys', {})), len(node.get('values', {})), 0

    def EnumKey(self, handle, index):
        return list(self._node(handle.path).get('subkeys', {}))[index]

    def EnumValue(self, handle, index):
        name, (value, kind) = list(self._node(handle.path).get('values', {}).items())[index]
        return name, value, kind

    def QueryValueEx(self, handle, name):
        values = self._node(handle.path).get('values', {})
        if name not in values:
            raise FileNotFoundError(name)
        return values[name]

    def SetValueEx(self, handle, name, reserved, kind, value):
        self._node(handle.path).setdefault('values', {})[name] = (value, kind)


# ---- (1) .dpapi mais novo que o backup

def test_newer_dpapi_is_preserved_by_default_in_tdfbackup(tmp_path):
    s = save(tmp_path)
    target = machine(tmp_path, 'novo', 'restore')
    target.backup = s.result
    newer_hex = put(target.tdf / 'db-password.dpapi', protect_secret('segredo-NOVO-local'))
    os.utime(newer_hex, (4_000_000_000,) * 2)
    newer_bin = put(target.tdf / 'ps4-second-screen/credencial.dpapi', dpapi(b'cred-NOVA-local'))
    os.utime(newer_bin, (4_000_000_000,) * 2)
    older_hex = put(target.tdf / 'tunnel-token.dpapi', protect_secret('segredo-VELHO-local'))
    os.utime(older_hex, (1_000_000_000,) * 2)

    installer = Installer(target)
    counts, _ = installer.preview()
    assert counts['segredos_mais_novos'] == 2
    assert counts['substituidos'] == 1
    assert counts['preservados'] == 2
    assert set(installer.newer_secrets) == {'tdf/db-password.dpapi', 'tdf/ps4-second-screen/credencial.dpapi'}

    target.confirmed = True
    installer.preflight()
    restore(installer)

    assert read_secret(newer_hex) == 'segredo-NOVO-local'
    assert dpapi(newer_bin.read_bytes(), False) == b'cred-NOVA-local'
    assert read_secret(older_hex) == SECRET
    assert {'tdf/db-password.dpapi', 'tdf/ps4-second-screen/credencial.dpapi'} <= set(target.preserved_newer)


def test_newer_dpapi_requires_explicit_confirmation_to_overwrite(tmp_path):
    s = save(tmp_path)
    target = machine(tmp_path, 'novo', 'restore')
    target.backup = s.result
    newer = put(target.tdf / 'db-password.dpapi', protect_secret('segredo-NOVO-local'))
    os.utime(newer, (4_000_000_000,) * 2)

    installer = Installer(target)
    target.overwrite_newer_secrets = True
    with pytest.raises(StageError, match='Confirme'):
        installer.preflight()
    with pytest.raises(StageError, match='Confirme explicitamente'):
        installer.secrets()
    assert read_secret(newer) == 'segredo-NOVO-local'

    target.confirmed = True
    installer.preflight()
    restore(installer)
    assert read_secret(newer) == SECRET


def test_old_tdfbackup_without_per_secret_mtime_still_protects_newer_dpapi(tmp_path):
    """Backup gerado antes do card #439 (sem mtime por segredo) usa a data do cabeçalho."""
    backup = tmp_path / 'antigo.tdfbackup'
    header = {'mode': 'sistema', 'created': '2026-01-10T10:00:00', 'files': 4, 'bytes': 16}
    meta = {'user': r'C:\Users\velho', 'root': r'E:\Velho', 'env': {}, 'tasks': []}
    dpapi_payload = {name: {'format': 'hex', 'data': base64.b64encode(SECRET.encode('utf-16-le')).decode('ascii')}
                     for name in ESSENTIAL}
    with pack.PackWriter(backup, PASSWORD, header) as writer:
        writer.add_bytes('_meta/meta.json', json.dumps(meta).encode('utf-8'))
        writer.add_bytes('_meta/segredos.json', json.dumps({'dpapi': dpapi_payload, 'psn': {}}).encode('utf-8'))
        for name in engine.REQUIRED:
            writer.add_bytes(name, b'x')

    target = machine(tmp_path, 'novo', 'restore')
    target.backup = backup
    newer = put(target.tdf / 'api-app-secret.dpapi', protect_secret('chave-atual-deste-pc'))
    os.utime(newer, (4_000_000_000,) * 2)

    installer = Installer(target)
    counts, _ = installer.preview()
    assert counts['segredos_mais_novos'] == 1
    assert installer.newer_secrets == ['tdf/api-app-secret.dpapi']
    target.confirmed = True
    installer.secrets()
    assert read_secret(newer) == 'chave-atual-deste-pc'
    assert 'tdf/api-app-secret.dpapi' in target.preserved_newer


def test_legacy_folder_newer_dpapi_is_preserved_unless_explicitly_confirmed(tmp_path):
    target = machine(tmp_path, 'novo', 'restore')
    target.backup = tmp_path / 'pasta-antiga'
    target.backup.mkdir()
    values = {name: SECRET for name in ESSENTIAL}
    vault_path = target.backup / 'segredos.tdfvault'
    vault_path.write_bytes(seal(values, PASSWORD))
    os.utime(vault_path, (1_600_000_000,) * 2)

    newer = put(target.tdf / 'db-password.dpapi', protect_secret('senha-local-mais-nova'))
    os.utime(newer, (1_700_000_000,) * 2)

    installer = Installer(target)
    installer.preview_folder()
    assert installer.newer_secrets == ['tdf/db-password.dpapi']

    target.confirmed = True
    installer.secrets()
    assert read_secret(newer) == 'senha-local-mais-nova'
    assert 'tdf/db-password.dpapi' in target.preserved_newer
    assert read_secret(target.tdf / 'tunnel-token.dpapi') == SECRET

    target.overwrite_newer_secrets = True
    installer.secrets()
    assert read_secret(newer) == SECRET


def test_legacy_folder_with_refreshed_vault_mtime_still_protects_existing_dpapi(tmp_path):
    """Pasta antiga copiada sem preservar datas: mtime do cofre mais novo não pode sobrescrever .dpapi local."""
    target = machine(tmp_path, 'novo', 'restore')
    target.backup = tmp_path / 'pasta-antiga-copiada'
    target.backup.mkdir()
    vault_path = target.backup / 'segredos.tdfvault'
    vault_path.write_bytes(seal({name: SECRET for name in ESSENTIAL}, PASSWORD))
    os.utime(vault_path, (2_000_000_000,) * 2)

    local_secret = put(target.tdf / 'db-password.dpapi', protect_secret('trocado-ha-1h'))
    os.utime(local_secret, (2_000_000_000 - 3600,) * 2)

    installer = Installer(target)
    installer.preview_folder()
    assert 'tdf/db-password.dpapi' in installer.newer_secrets

    target.confirmed = True
    installer.secrets()
    assert read_secret(local_secret) == 'trocado-ha-1h'
    assert 'tdf/db-password.dpapi' in target.preserved_newer

    target.overwrite_newer_secrets = True
    installer.secrets()
    assert read_secret(local_secret) == SECRET


def test_pr562_backup_timezone_mismatch_does_not_overwrite_newer_dpapi(tmp_path, monkeypatch):
    """Backup do PR 562 (created sem fuso, sem mtime por segredo) restaurado noutro fuso (ex.: UTC-3 -> UTC-8)."""
    backup = tmp_path / 'pr562-fuso.tdfbackup'
    backup_utc = 1_760_000_000
    # Simula created naive gravado num fuso 5 h à frente do PC que restaura (ex.: UTC-3 lido em UTC-8).
    naive_created_5h_ahead = datetime.fromtimestamp(backup_utc + 5 * 3600).strftime('%Y-%m-%dT%H:%M:%S')
    header = {'mode': 'sistema', 'created': naive_created_5h_ahead, 'files': 4, 'bytes': 16}
    meta = {'user': r'C:\Users\velho', 'root': r'E:\Velho', 'env': {}, 'tasks': []}
    dpapi_payload = {name: {'format': 'hex', 'data': base64.b64encode(SECRET.encode('utf-16-le')).decode('ascii')}
                     for name in ESSENTIAL}
    monkeypatch.setattr(pack.time, 'time', lambda: backup_utc)
    with pack.PackWriter(backup, PASSWORD, header) as writer:
        writer.add_bytes('_meta/meta.json', json.dumps(meta).encode('utf-8'))
        writer.add_bytes('_meta/segredos.json', json.dumps({'dpapi': dpapi_payload, 'psn': {}}).encode('utf-8'))
        for name in engine.REQUIRED:
            writer.add_bytes(name, b'x')

    target = machine(tmp_path, 'novo', 'restore')
    target.backup = backup
    rotated = put(target.tdf / 'api-app-secret.dpapi', protect_secret('chave-trocada-2h-depois'))
    os.utime(rotated, (backup_utc + 2 * 3600,) * 2)

    installer = Installer(target)
    counts, _ = installer.preview()
    assert counts['segredos_mais_novos'] == 1
    assert 'tdf/api-app-secret.dpapi' in installer.newer_secrets
    target.confirmed = True
    installer.secrets()
    assert read_secret(rotated) == 'chave-trocada-2h-depois'


def test_backup_without_unambiguous_utc_timestamp_protects_existing_dpapi(tmp_path, monkeypatch):
    """Na dúvida (created sem fuso e sem mtime UTC no tar), não sobrescreve .dpapi existente sem confirmação."""
    backup = tmp_path / 'sem-data-utc.tdfbackup'
    header = {'mode': 'sistema', 'created': '2099-01-01T10:00:00', 'files': 4, 'bytes': 16}
    meta = {'user': r'C:\Users\velho', 'root': r'E:\Velho', 'env': {}, 'tasks': []}
    dpapi_payload = {name: {'format': 'hex', 'data': base64.b64encode(SECRET.encode('utf-16-le')).decode('ascii')}
                     for name in ESSENTIAL}
    monkeypatch.setattr(pack.time, 'time', lambda: 0)
    with pack.PackWriter(backup, PASSWORD, header) as writer:
        writer.add_bytes('_meta/meta.json', json.dumps(meta).encode('utf-8'))
        writer.add_bytes('_meta/segredos.json', json.dumps({'dpapi': dpapi_payload, 'psn': {}}).encode('utf-8'))
        for name in engine.REQUIRED:
            writer.add_bytes(name, b'x')

    target = machine(tmp_path, 'novo', 'restore')
    target.backup = backup
    existing = put(target.tdf / 'db-password.dpapi', protect_secret('segredo-local-incerto'))
    os.utime(existing, (1_700_000_000,) * 2)

    installer = Installer(target)
    counts, _ = installer.preview()
    assert counts['segredos_mais_novos'] == 1
    assert 'tdf/db-password.dpapi' in installer.newer_secrets
    target.confirmed = True
    installer.secrets()
    assert read_secret(existing) == 'segredo-local-incerto'


def test_ui_asks_second_explicit_confirmation_for_newer_dpapi(tmp_path, monkeypatch):
    s = save(tmp_path)
    target = machine(tmp_path, 'novo', 'restore')
    put(target.tdf / 'db-password.dpapi', protect_secret('segredo-NOVO-local'))
    os.utime(target.tdf / 'db-password.dpapi', (4_000_000_000,) * 2)

    application = QApplication.instance() or QApplication([])
    application.setStyleSheet(ui.STYLE)
    monkeypatch.setattr(engine.Runner, 'run', Mock(return_value=True))
    monkeypatch.setattr(engine.Installer, 'inventory', Mock(return_value=([], 0, 0)))

    for second_answer in (False, True):
        window = ui.Window(history_folder=tmp_path / f'hist-{second_answer}')
        try:
            asked = Mock(side_effect=[True, second_answer])
            monkeypatch.setattr(window, 'ask', asked)
            target_settings = machine(tmp_path, 'novo', 'restore')
            target_settings.backup = s.result
            installer = Installer(target_settings)
            result = installer.preview()
            window.task = Mock(wait=Mock(), isRunning=Mock(return_value=False))
            window.previewed(installer, result, '')
            window.operation.wait()
            QApplication.processEvents()
            assert asked.call_count == 2
            assert 'tdf/db-password.dpapi' in asked.call_args_list[0].args[1]
            assert 'tdf/db-password.dpapi' in asked.call_args_list[1].args[1]
            assert 'segredo-NOVO-local' not in asked.call_args_list[0].args[1]
            assert 'segredo-NOVO-local' not in asked.call_args_list[1].args[1]
            assert installer.s.confirmed is True
            assert installer.s.overwrite_newer_secrets is second_answer
        finally:
            window.close()


# ---- (2) Mensagem clara quando o Orca está aberto no modo Full

def test_no_orca_raises_clear_message_when_orca_is_running(monkeypatch):
    monkeypatch.undo()
    monkeypatch.setattr(engine.subprocess, 'run', Mock(return_value=Mock(returncode=9)))
    with pytest.raises(StageError) as exc:
        engine.no_orca()
    message = str(exc.value)
    assert 'Orca está aberto' in message and 'Feche o Orca' in message and 'código 9' not in message

    monkeypatch.setattr(engine.subprocess, 'run', Mock(return_value=Mock(returncode=0)))
    engine.no_orca()

    monkeypatch.setattr(engine.subprocess, 'run', Mock(return_value=Mock(returncode=1)))
    with pytest.raises(StageError, match='código 1'):
        engine.no_orca()


def test_full_preflight_blocks_with_clear_message_when_orca_is_open(tmp_path, monkeypatch):
    s = source(tmp_path, 'full')
    monkeypatch.undo()
    monkeypatch.setattr(engine.subprocess, 'run', Mock(return_value=Mock(returncode=9)))
    with pytest.raises(StageError, match='Orca está aberto'):
        Installer(s).preflight()
    assert not s.backup.exists()


# ---- (3) Relatório lista arquivos mais novos que o backup

def test_report_lists_all_preserved_newer_files_including_late_and_dpapi(tmp_path, monkeypatch):
    s = save(tmp_path)
    target = machine(tmp_path, 'novo', 'restore')
    target.backup = s.result
    for rel, content in ((target.user / '.gitconfig', '[local-mais-novo]'),
                         (target.repo / 'agent/config.json', '{"local": true}'),
                         (target.tdf / 'db-password.dpapi', protect_secret('segredo-local-novo'))):
        path = put(rel, content)
        os.utime(path, (4_000_000_000,) * 2)

    target.confirmed = True
    installer = Installer(target)
    restore(installer)
    monkeypatch.setattr(system, 'responds', Mock(return_value=True))
    monkeypatch.setattr(system, 'firewall_present', Mock(return_value=True))
    installer.check_system()

    report = (target.tdf / 'relatorio-restauracao.txt').read_text(encoding='utf-8-sig')
    assert 'Arquivos mais novos que o backup (mantidos neste PC: 3):' in report
    for expected in ('- agent/config.json', '- git/.gitconfig', '- tdf/db-password.dpapi'):
        assert expected in report
    assert any('mais novos que o backup foram mantidos' in w for w in target.warnings)


def test_legacy_folder_restore_lists_preserved_newer_files_in_report(tmp_path, monkeypatch):
    backup = tmp_path / 'pasta-antiga'
    put(backup / 'Timedefora/Iniciar-Tudo.ps1', 'backup')
    put(backup / 'git-ssh/.gitconfig', '[backup]')
    os.utime(backup / 'Timedefora/Iniciar-Tudo.ps1', (1_600_000_000,) * 2)
    os.utime(backup / 'git-ssh/.gitconfig', (1_600_000_000,) * 2)
    vault_path = backup / 'segredos.tdfvault'
    vault_path.write_bytes(seal({name: SECRET for name in ESSENTIAL}, PASSWORD))
    os.utime(vault_path, (1_600_000_000,) * 2)
    write_manifest(backup)

    target = machine(tmp_path, 'novo', 'restore', 'sistema', confirmed=True)
    target.backup = backup
    for path, content in ((target.tdf / 'Iniciar-Tudo.ps1', 'local'),
                          (target.user / '.gitconfig', '[local]'),
                          (target.tdf / 'db-password.dpapi', protect_secret('local-novo'))):
        put(path, content)
        os.utime(path, (1_700_000_000,) * 2)

    installer = Installer(target)
    installer.restore()
    installer.secrets()
    monkeypatch.setattr(system, 'responds', Mock(return_value=True))
    installer.check_system()

    report = target.report
    assert 'Timedefora/Iniciar-Tudo.ps1' in report
    assert 'git-ssh/.gitconfig' in report
    assert 'tdf/db-password.dpapi' in report


# ---- (4) .config/orca na pasta antiga

def test_legacy_folder_system_mode_excludes_config_orca_with_real_robocopy(tmp_path, monkeypatch):
    backup = tmp_path / 'pasta-antiga'
    put(backup / 'Timedefora/Iniciar-Tudo.ps1', 'ok')
    put(backup / 'git-ssh/.config/gh/hosts.yml', 'host: github')
    put(backup / 'git-ssh/.config/orca/sessao.json', 'orcamento-do-backup')
    write_manifest(backup)

    target = machine(tmp_path, 'novo', 'restore', 'sistema', confirmed=True)
    target.backup = backup
    local_orca = put(target.user / '.config/orca/sessao.json', 'local-intacto')
    os.utime(local_orca, (1_000_000_000,) * 2)

    # Usa o robocopy real apenas sobre pastas temporárias (desfaz só o mock de command).
    monkeypatch.setattr(engine, 'command', engine.command.__wrapped__ if hasattr(engine.command, '__wrapped__')
                        else _real_command)
    Installer(target).restore()

    assert (target.user / '.config/gh/hosts.yml').read_text() == 'host: github'
    assert local_orca.read_text() == 'local-intacto'
    assert not any('orca' in item for item in target.preserved_newer)

    # No modo Full, .config/orca da pasta antiga pode ser restaurado normalmente.
    target_full = machine(tmp_path, 'novo-full', 'restore', 'full', confirmed=True)
    target_full.backup = backup
    Installer(target_full).restore()
    assert (target_full.user / '.config/orca/sessao.json').read_text() == 'orcamento-do-backup'


_real_command = engine.command


# ---- (5) Registro do chiaki-ng (HKCU\Software\Chiaki)

def test_registry_tree_roundtrip_and_preserves_existing_values():
    raw_bytes = '@ByteArray(ab\x00cd)'.encode('utf-16-le')
    reg_source = FakeWinReg()
    with reg_source.CreateKeyEx(reg_source.HKEY_CURRENT_USER, r'Software\Chiaki\Chiaki\registered_hosts\1') as h:
        reg_source.SetValueEx(h, 'rp_regist_key', 0, reg_source.REG_BINARY, raw_bytes)
        reg_source.SetValueEx(h, 'empty_bin', 0, reg_source.REG_BINARY, None)
        reg_source.SetValueEx(h, 'server_nickname', 0, reg_source.REG_SZ, 'PS5-FALSO')
        reg_source.SetValueEx(h, 'target', 0, reg_source.REG_DWORD, 1000000)
        reg_source.SetValueEx(h, 'tags', 0, reg_source.REG_MULTI_SZ, ['a', 'b'])

    exported = system.read_registry_tree(system.CHIAKI_REG_KEY, reg=reg_source)
    serialized = json.loads(json.dumps(exported))
    assert serialized is not None

    reg_clean = FakeWinReg()
    system.write_registry_tree(system.CHIAKI_REG_KEY, serialized, reg=reg_clean)
    assert system.read_registry_tree(system.CHIAKI_REG_KEY, reg=reg_clean) == exported

    # Destino que já tem dados no registro: overwrite=False mantém a árvore local intacta sem mesclar.
    reg_existing = FakeWinReg()
    with reg_existing.CreateKeyEx(reg_existing.HKEY_CURRENT_USER, r'Software\Chiaki\Chiaki\registered_hosts\1') as h:
        reg_existing.SetValueEx(h, 'server_nickname', 0, reg_existing.REG_SZ, 'PS5-LOCAL-NOVO')
    assert system.write_registry_tree(system.CHIAKI_REG_KEY, serialized, reg=reg_existing, overwrite=False) is False
    restored = system.read_registry_tree(system.CHIAKI_REG_KEY, reg=reg_existing)
    host_values = restored['subkeys']['Chiaki']['subkeys']['registered_hosts']['subkeys']['1']['values']
    assert host_values == {'server_nickname': {'type': 1, 'value': 'PS5-LOCAL-NOVO'}}

    # Chave ausente retorna None.
    assert system.read_registry_tree(system.CHIAKI_REG_KEY, reg=FakeWinReg()) is None

    # Estrutura maliciosa/inválida é rejeitada antes de gravar nada.
    reg_guard = FakeWinReg()
    for bad in ({'values': {}, 'subkeys': {'..\\Run': {'values': {}, 'subkeys': {}}}},
                {'values': {'x': {'type': 999, 'value': 'a'}}, 'subkeys': {}},
                {'values': {'x': {'type': 4, 'value': -1}}, 'subkeys': {}},
                {'values': {'x': {'type': 4, 'value': 0x1_0000_0000}}, 'subkeys': {}}):
        with pytest.raises(ValueError):
            system.write_registry_tree(system.CHIAKI_REG_KEY, bad, reg=reg_guard)
    assert reg_guard.tree == {}


def test_chiaki_registry_is_encrypted_in_backup_and_restored_in_system_settings(tmp_path, monkeypatch):
    fake_chiaki = {
        'values': {},
        'subkeys': {
            'Chiaki': {
                'values': {'rp_regist_key': {'type': 1, 'value': 'CHIAKI_KEY_FALSO_439'}},
                'subkeys': {},
            }
        },
    }
    monkeypatch.setattr(system, 'read_chiaki_reg', Mock(return_value=fake_chiaki))
    s = save(tmp_path)
    assert b'CHIAKI_KEY_FALSO_439' not in s.result.read_bytes()

    target = machine(tmp_path, 'novo', 'restore')
    target.backup = s.result
    target.tdf.mkdir(parents=True, exist_ok=True)
    installer = Installer(target)
    installer.load()
    writer = Mock(return_value=True)
    monkeypatch.setattr(system, 'write_chiaki_reg', writer)
    installer.system_settings()
    writer.assert_called_once_with(fake_chiaki)

    # Após gravação bem-sucedida, relatório confirma OK e traz instrução manual.
    monkeypatch.setattr(system, 'responds', Mock(return_value=True))
    monkeypatch.setattr(system, 'chiaki_present', Mock(return_value=True))
    installer.check_system()
    assert '[OK] Registro do chiaki-ng' in target.report
    assert 'pareamento' in target.report

    # Falha ao gravar registro vira aviso sem interromper e marca PENDENTE mesmo se a chave existir.
    monkeypatch.setattr(system, 'write_chiaki_reg', Mock(side_effect=PermissionError('negado')))
    installer.system_settings()
    assert any('chiaki-ng' in warning for warning in target.warnings)
    installer.check_system()
    assert '[PENDENTE] Registro do chiaki-ng' in target.report


def test_chiaki_registry_read_error_marks_backup_partial_while_absent_is_optional(tmp_path, monkeypatch):
    monkeypatch.setattr(system, 'read_chiaki_reg', Mock(return_value=None))
    s_absent = save(tmp_path / 'ausente')
    assert not any('chiaki' in item.lower() for item in s_absent.missing)

    monkeypatch.setattr(system, 'read_chiaki_reg', Mock(side_effect=PermissionError('negado')))
    s_err = save(tmp_path / 'erro')
    assert any('chiaki-ng' in item for item in s_err.missing)


def test_chiaki_qsettings_array_is_not_corrupted_and_report_reflects_preserved_or_failed(tmp_path, monkeypatch):
    """PC com 1 console + backup com 2 não pode gerar size=1 com entrada 2 órfã nem marcar OK após falha."""
    reg_pc = FakeWinReg()
    with reg_pc.CreateKeyEx(reg_pc.HKEY_CURRENT_USER, r'Software\Chiaki\Chiaki\registered_hosts') as h:
        reg_pc.SetValueEx(h, 'size', 0, reg_pc.REG_SZ, '1')
    with reg_pc.CreateKeyEx(reg_pc.HKEY_CURRENT_USER, r'Software\Chiaki\Chiaki\registered_hosts\1') as h:
        reg_pc.SetValueEx(h, 'server_nickname', 0, reg_pc.REG_SZ, 'PS5-PC')

    backup_tree = {
        'values': {},
        'subkeys': {
            'Chiaki': {
                'values': {},
                'subkeys': {
                    'registered_hosts': {
                        'values': {'size': {'type': 1, 'value': '2'}},
                        'subkeys': {
                            '1': {'values': {'server_nickname': {'type': 1, 'value': 'PS5-BKP-1'},
                                             'rp_key': {'type': 1, 'value': 'K1'}}, 'subkeys': {}},
                            '2': {'values': {'server_nickname': {'type': 1, 'value': 'PS5-BKP-2'},
                                             'rp_key': {'type': 1, 'value': 'K2'}}, 'subkeys': {}},
                        },
                    }
                },
            }
        },
    }

    written = system.write_registry_tree(system.CHIAKI_REG_KEY, backup_tree, reg=reg_pc, overwrite=False)
    assert written is False
    after = system.read_registry_tree(system.CHIAKI_REG_KEY, reg=reg_pc)
    hosts = after['subkeys']['Chiaki']['subkeys']['registered_hosts']
    assert hosts['values']['size']['value'] == '1'
    assert list(hosts['subkeys']) == ['1']
    assert hosts['subkeys']['1']['values'] == {'server_nickname': {'type': 1, 'value': 'PS5-PC'}}

    # Relatório não marca OK quando chiaki já existia (mantido sem mesclar) nem quando a gravação falhou.
    monkeypatch.setattr(system, 'read_chiaki_reg', Mock(return_value=backup_tree))
    s = save(tmp_path)
    monkeypatch.setattr(system, 'responds', Mock(return_value=True))
    monkeypatch.setattr(system, 'chiaki_present', Mock(return_value=True))

    target_preserved = machine(tmp_path, 'preservado', 'restore')
    target_preserved.backup = s.result
    target_preserved.tdf.mkdir(parents=True, exist_ok=True)
    inst_preserved = Installer(target_preserved)
    inst_preserved.load()
    monkeypatch.setattr(system, 'write_chiaki_reg', Mock(return_value=False))
    inst_preserved.system_settings()
    inst_preserved.check_system()
    assert '[PENDENTE] Registro do chiaki-ng' in target_preserved.report
    assert 'mantido' in target_preserved.report.lower()
    assert r'HKCU\Software\Chiaki' in target_preserved.preserved_newer

    target_failed = machine(tmp_path, 'falhou', 'restore')
    target_failed.backup = s.result
    target_failed.tdf.mkdir(parents=True, exist_ok=True)
    inst_failed = Installer(target_failed)
    inst_failed.load()
    monkeypatch.setattr(system, 'write_chiaki_reg', Mock(side_effect=PermissionError('negado')))
    inst_failed.system_settings()
    inst_failed.check_system()
    assert '[PENDENTE] Registro do chiaki-ng' in target_failed.report
    assert '[OK] Registro do chiaki-ng' not in target_failed.report
