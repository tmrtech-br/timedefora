import json
import os
from pathlib import Path
import subprocess
from unittest.mock import Mock

import pytest

from installer import engine
from installer.engine import Installer, Runner, Settings
from installer.files import BackupError, remap_text, verify_manifest, write_manifest
from installer.vault import VaultError, protect_secret, read_secret, seal, unseal

PASSWORD = 'Senha-publica-teste-331'
DATA = {'db-password.dpapi': 'apenas-vetor-público-ç-🔑', 'tunnel-token.dpapi': 'não-é-credencial'}
FIXTURES = Path(__file__).parent / 'fixtures'


def powershell(script, *args):
    subprocess.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-File', str(script), *map(str, args)],
                   check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def test_vault_roundtrip():
    assert unseal(seal(DATA, PASSWORD), PASSWORD) == DATA
    assert seal(DATA, PASSWORD) != seal(DATA, PASSWORD)


def test_wrong_password():
    with pytest.raises(VaultError, match='Senha errada'):
        unseal(seal(DATA, PASSWORD), PASSWORD + '!')


@pytest.mark.parametrize('index', [5, 36, 37, 53, 70, -1])
def test_tampering(index):
    blob = bytearray(seal(DATA, PASSWORD))
    blob[index] ^= 1
    with pytest.raises(VaultError):
        unseal(bytes(blob), PASSWORD)


@pytest.mark.parametrize('blob', [b'', b'TDFV1', b'garbage' * 30])
def test_invalid_vault(blob):
    with pytest.raises(VaultError):
        unseal(blob, PASSWORD)


def test_password_length_and_path_injection():
    with pytest.raises(VaultError):
        seal(DATA, 'short')
    with pytest.raises(VaultError):
        seal({'../iniciar.ps1': 'bad'}, PASSWORD)


def test_powershell_public_vector():
    blob = bytes.fromhex((FIXTURES / 'powershell-vector.hex').read_text().strip())
    assert unseal(blob, PASSWORD) == DATA


@pytest.mark.skipif(os.name != 'nt', reason='Interoperabilidade real requer Windows PowerShell')
def test_bidirectional_powershell_and_dpapi(tmp_path):
    source = tmp_path / 'data.json'
    source.write_text(json.dumps(DATA, ensure_ascii=False), encoding='utf-8-sig')
    pyvault, psvault = tmp_path / 'python.vault', tmp_path / 'powershell.vault'
    pyvault.write_bytes(seal(DATA, PASSWORD))
    dpfile = tmp_path / 'secret.dpapi'
    dpfile.write_text(protect_secret(DATA['db-password.dpapi']), encoding='ascii')
    script = tmp_path / 'interop.ps1'
    script.write_text('''param($Reference, $Source, $PythonVault, $PsVault, $DpFile)
$ErrorActionPreference = 'Stop'
. $Reference
$password = 'Senha-publica-teste-331'
$json = Get-Content -LiteralPath $Source -Raw -Encoding UTF8
Protect-Cofre $json $password $PsVault
$data = Unprotect-Cofre $PythonVault $password | ConvertFrom-Json
$expected = $json | ConvertFrom-Json
if ($data.'db-password.dpapi' -cne $expected.'db-password.dpapi') { throw 'Python -> PS falhou' }
if ((ConvertFrom-DpapiFile $DpFile) -cne $expected.'db-password.dpapi') { throw 'DPAPI -> PS falhou' }
ConvertTo-SecureString $expected.'tunnel-token.dpapi' -AsPlainText -Force | ConvertFrom-SecureString | Set-Content -LiteralPath $DpFile -Encoding ASCII
''', encoding='utf-8-sig')
    powershell(script, FIXTURES / 'Cofre.ps1', source, pyvault, psvault, dpfile)
    assert unseal(psvault.read_bytes(), PASSWORD) == DATA
    assert read_secret(dpfile) == DATA['tunnel-token.dpapi']


def test_manifest_roundtrip_and_tamper(tmp_path):
    (tmp_path / 'arquivo.txt').write_text('conteúdo')
    write_manifest(tmp_path)
    verify_manifest(tmp_path)
    (tmp_path / 'arquivo.txt').write_text('alterado')
    with pytest.raises(BackupError):
        verify_manifest(tmp_path)


def test_manifest_extra_missing_duplicate_and_escape(tmp_path):
    f = tmp_path / 'a.txt'
    f.write_text('a')
    write_manifest(tmp_path)
    manifest = tmp_path / 'MANIFESTO.sha256'
    good = manifest.read_text(encoding='utf-8-sig')
    (tmp_path / 'extra.ps1').write_text('bad')
    with pytest.raises(BackupError):
        verify_manifest(tmp_path)
    (tmp_path / 'extra.ps1').unlink()
    manifest.write_text(good + good)
    with pytest.raises(BackupError):
        verify_manifest(tmp_path)
    for relative in ('../outside', r'C:\outside', r'\outside', 'a:stream'):
        manifest.write_text('0' * 64 + '  ' + relative)
        with pytest.raises(BackupError):
            verify_manifest(tmp_path)
    manifest.write_text(good)
    f.unlink()
    with pytest.raises(BackupError):
        verify_manifest(tmp_path)


def test_manifest_required(tmp_path):
    with pytest.raises(BackupError):
        verify_manifest(tmp_path)


def test_nested_manifest_is_also_protected(tmp_path):
    nested = tmp_path / 'sub'
    nested.mkdir()
    file = nested / 'MANIFESTO.sha256'
    file.write_text('conteúdo também verificado')
    write_manifest(tmp_path)
    verify_manifest(tmp_path)
    file.write_text('alterado')
    with pytest.raises(BackupError):
        verify_manifest(tmp_path)


def test_remap_json_escaping_and_boundaries():
    old, new = r'C:\Users\antigo', r'D:\Pessoas\João'
    text = json.dumps({'path': old + r'\AppData', 'other': old + 'Outro'})
    value = json.loads(remap_text(text, [(old, new)], True))
    assert value == {'path': new + r'\AppData', 'other': old + 'Outro'}
    assert remap_text('c:\\users\\ANTIGO\\a', [(old, new)]) == new + r'\a'
    assert remap_text(old, [(old, old + r'\novo'), (old + r'\novo', 'ERRADO')]) == old + r'\novo'


def test_runner_stops_at_failure_and_retry_skips_completed():
    first, failing, last = Mock(), Mock(side_effect=[engine.StageError('Falhou'), None]), Mock()
    runner = Runner([('first', first), ('failing', failing), ('last', last)])
    notify = Mock()
    assert runner.run(notify) is False
    first.assert_called_once()
    last.assert_not_called()
    assert runner.completed == 1
    assert runner.run(notify) is True
    assert runner.completed == 3
    first.assert_called_once()
    last.assert_called_once()
    assert runner.run(notify) is True
    last.assert_called_once()


def test_runner_never_displays_external_secrets():
    notify = Mock()
    runner = Runner([('secrets', Mock(side_effect=ValueError('SUPER_SECRET_SENTINEL')))])
    assert not runner.run(notify)
    assert 'SUPER_SECRET_SENTINEL' not in str(notify.call_args_list)


def settings(tmp_path, mode='restore'):
    return Settings(tmp_path / 'backup', tmp_path / 'root', PASSWORD, mode,
                    tmp_path / 'user', tmp_path / 'local', tmp_path / 'roaming')


def test_order_and_save_mode(tmp_path):
    install = Installer(settings(tmp_path))
    assert [action.__name__ for _, action in install.steps()] == [
        'preflight', 'restore', 'secrets', 'paths', 'tools', 'clone', 'psn_logins', 'environments', 'power',
        'startup', 'start', 'health']
    assert [action.__name__ for _, action in Installer(settings(tmp_path, 'save')).steps()] == ['preflight', 'save']


def test_clone_idempotent_no_pull(tmp_path, monkeypatch):
    install = Installer(settings(tmp_path))
    (install.s.repo / '.git').mkdir(parents=True)
    run = Mock()
    monkeypatch.setattr(engine, 'command', run)
    install.clone()
    assert run.call_count == 1
    assert run.call_args.args[0][-1] == '--is-inside-work-tree'


def test_robocopy_exit_codes_and_no_mirror(tmp_path, monkeypatch):
    source = tmp_path / 'source'
    source.mkdir()
    run = Mock()
    monkeypatch.setattr(engine, 'command', run)
    engine.copy_tree(source, tmp_path / 'target')
    assert run.call_args.args[1] == tuple(range(8))
    assert '/MIR' not in run.call_args.args[0]


def test_command_redacts_output(monkeypatch):
    run = Mock(return_value=Mock(returncode=8))
    monkeypatch.setattr(engine.subprocess, 'run', run)
    with pytest.raises(engine.StageError, match='código 8'):
        engine.command(['fake', 'SECRET'])
    assert run.call_args.kwargs['stdout'] == subprocess.DEVNULL
    assert run.call_args.kwargs['stderr'] == subprocess.DEVNULL


def test_secrets_reject_incomplete_before_writing(tmp_path):
    install = Installer(settings(tmp_path))
    install.s.backup.mkdir()
    (install.s.backup / 'segredos.tdfvault').write_bytes(seal(DATA, PASSWORD))
    with pytest.raises(engine.StageError):
        install.secrets()
    assert not install.s.tdf.exists()


def test_ui_no_install_on_start(monkeypatch):
    os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
    from PySide6.QtWidgets import QApplication
    from installer.app import STYLE, Window
    app = QApplication.instance() or QApplication([])
    app.setStyleSheet(STYLE)
    run = Mock()
    monkeypatch.setattr(engine.Runner, 'run', run)
    window = Window()
    window.choose('save')
    assert window.confirm.isVisibleTo(window.pages.widget(1))
    window.begin()
    assert window.runner is None
    run.assert_not_called()
    window.close()


def test_preflight_rejects_wrong_password_before_restore(tmp_path, monkeypatch):
    install = Installer(settings(tmp_path))
    install.s.backup.mkdir()
    (install.s.backup / 'segredos.tdfvault').write_bytes(seal(DATA, PASSWORD + '!'))
    write_manifest(install.s.backup)
    monkeypatch.setattr(engine, 'no_orca', Mock())
    copy = Mock()
    monkeypatch.setattr(engine, 'copy_tree', copy)
    runner = Runner(install.steps())
    assert not runner.run(Mock())
    copy.assert_not_called()
    assert not install.s.tdf.exists()


def test_secrets_idempotent_and_names_stay_in_target(tmp_path, monkeypatch):
    install = Installer(settings(tmp_path))
    install.s.backup.mkdir()
    values = {name + '.dpapi': 'public-test' for name in ('db-password', 'api-app-secret', 'deletion-hmac-key', 'tunnel-token')}
    (install.s.backup / 'segredos.tdfvault').write_bytes(seal(values, PASSWORD))
    monkeypatch.setattr(engine, 'protect_secret', lambda value: 'encrypted-public-test')
    install.secrets()
    install.secrets()
    assert {p.name for p in install.s.tdf.iterdir()} == set(values)
    assert all(p.read_text() == 'encrypted-public-test' for p in install.s.tdf.iterdir())


def test_save_uses_legacy_layout_and_manifest_is_final(tmp_path, monkeypatch):
    install = Installer(settings(tmp_path, 'save'))
    install.s.tdf.mkdir(parents=True)
    (install.s.tdf / 'db-password.dpapi').write_text('public-test')
    monkeypatch.setattr(engine, 'no_orca', Mock())
    copy = Mock()
    monkeypatch.setattr(engine, 'copy_tree', copy)
    monkeypatch.setattr(engine, 'command', Mock())
    monkeypatch.setattr(engine, 'read_secret', lambda p: 'public-test')
    install.save()
    verify_manifest(install.s.backup)
    assert unseal((install.s.backup / 'segredos.tdfvault').read_bytes(), PASSWORD) == {'db-password.dpapi': 'public-test'}
    calls = [str(call.args[1].relative_to(install.s.backup)) for call in copy.call_args_list]
    assert 'Timedefora' in calls and 'orca-roaming' in calls and 'dot-orca' in calls
    tdf_excluded = copy.call_args_list[0].args[2]
    assert 'media' not in tdf_excluded
    assert '*.dpapi' in copy.call_args_list[0].args[3]


def test_remap_tree_preserves_utf16_and_valid_json(tmp_path):
    from installer.files import remap_tree
    script = tmp_path / 'iniciar.ps1'
    script.write_text(r"$p = 'E:\Antigo\locaplay'", encoding='utf-16')
    cfg = tmp_path / 'config.json'
    cfg.write_text(json.dumps({'p': r'C:\Users\Antes\config'}), encoding='utf-8')
    remap_tree(tmp_path, [(r'E:\Antigo', r'D:\Novo'), (r'C:\Users\Antes', r'C:\Users\Depois')])
    assert r'D:\Novo\locaplay' in script.read_text(encoding='utf-16')
    assert json.loads(cfg.read_text(encoding='utf-8-sig'))['p'] == r'C:\Users\Depois\config'


def test_junction_or_symlink_rejected(tmp_path):
    from installer.files import inventory
    target = tmp_path / 'target'
    target.mkdir()
    link = tmp_path / 'link'
    # mklink /J não precisa do privilégio de criação de symlinks no Windows.
    if os.name == 'nt':
        subprocess.run(['cmd', '/c', 'mklink', '/J', str(link), str(target)],
                       check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    else:
        link.symlink_to(target, target_is_directory=True)
    try:
        with pytest.raises(BackupError):
            inventory(tmp_path)
    finally:
        if os.name == 'nt':
            link.rmdir()
        else:
            link.unlink()


@pytest.mark.parametrize('extension', ['.ps1', '.cmd', '.bat', '.json'])
@pytest.mark.parametrize('bom,encoding', [(b'', 'utf-8'), (b'\xef\xbb\xbf', 'utf-8'),
    (b'\xff\xfe', 'utf-16-le'), (b'\xfe\xff', 'utf-16-be')])
@pytest.mark.parametrize('newline', ['\r\n', '\n'])
def test_remap_preserves_exact_bytes(tmp_path, extension, bom, encoding, newline):
    from installer.files import remap_tree
    old, new = r'C:\Users\Antigo', r'D:\Users\Novo'
    if extension == '.json':
        text = '{' + newline + '  "unchanged" : "a\\u00e7ao",' + newline + '  "path": ' + json.dumps(old) + newline + '}' + newline
        expected = text.replace(json.dumps(old), json.dumps(new))
    else:
        text = '@echo off' + newline + 'cd ' + old + newline + 'rem linha intacta' + newline
        expected = text.replace(old, new)
    path = tmp_path / ('config' + extension)
    path.write_bytes(bom + text.encode(encoding))
    remap_tree(tmp_path, [(old, new)])
    assert path.read_bytes() == bom + expected.encode(encoding)
    before = path.read_bytes()
    remap_tree(tmp_path, [(old, new)])
    assert path.read_bytes() == before


@pytest.mark.parametrize('suffix', [',', ')', '(', '`', ']', '}', ';'])
def test_remap_path_before_punctuation(suffix):
    old, new = r'C:\Users\Antigo', r'D:\Users\Novo'
    assert remap_text(old + suffix, [(old, new)]) == new + suffix
    for continuation in ['Outro', '_2', '-2', '.bak', 'á']:
        assert remap_text(old + continuation, [(old, new)]) == old + continuation


def test_restore_uses_exclude_older_but_save_does_not(tmp_path, monkeypatch):
    source = tmp_path / 'source'
    source.mkdir()
    run = Mock()
    monkeypatch.setattr(engine, 'command', run)
    engine.copy_tree(source, tmp_path / 'target', preserve_newer=True)
    assert '/XO' in run.call_args.args[0]
    engine.copy_tree(source, tmp_path / 'target')
    assert '/XO' not in run.call_args.args[0]


def test_restore_applies_preserve_newer_to_every_tree(tmp_path, monkeypatch):
    install = Installer(settings(tmp_path))
    monkeypatch.setattr(engine, 'verify_manifest', Mock())
    monkeypatch.setattr(engine, 'no_orca', Mock())
    copy = Mock()
    monkeypatch.setattr(engine, 'copy_tree', copy)
    install.restore()
    assert copy.call_count == 9
    assert all(call.kwargs == {'preserve_newer': True} for call in copy.call_args_list)


@pytest.mark.parametrize('target_newer', [True, False])
def test_restore_single_file_preserves_newer_destination(tmp_path, target_newer):
    source, target = tmp_path / 'source', tmp_path / 'target'
    source.write_bytes(b'backup')
    target.write_bytes(b'local')
    os.utime(source, ns=(2_000_000_000, 2_000_000_000))
    os.utime(target, ns=(3_000_000_000 if target_newer else 1_000_000_000,) * 2)
    engine.restore_file(source, target)
    assert target.read_bytes() == (b'local' if target_newer else b'backup')


@pytest.mark.skipif(os.name != 'nt', reason='Robocopy real requer Windows')
def test_robocopy_preserves_newer_file_in_temporary_directory(tmp_path):
    source, target = tmp_path / 'source', tmp_path / 'target'
    source.mkdir()
    target.mkdir()
    for name, newer in [('newer.txt', True), ('older.txt', False)]:
        (source / name).write_bytes(b'backup')
        (target / name).write_bytes(b'local')
        os.utime(source / name, (1_600_000_000,) * 2)
        os.utime(target / name, ((1_700_000_000 if newer else 1_500_000_000),) * 2)
    engine.copy_tree(source, target, preserve_newer=True)
    assert (target / 'newer.txt').read_bytes() == b'local'
    assert (target / 'older.txt').read_bytes() == b'backup'
