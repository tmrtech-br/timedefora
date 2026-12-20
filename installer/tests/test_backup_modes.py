"""Card #342: modos Sistema e Full em arquivo único cifrado. Só pastas temporárias e dados falsos."""
import base64
import json
import os
from pathlib import Path
import sys
from unittest.mock import Mock

import pytest

from installer import engine, pack, plan, psn, system
from installer.engine import ESSENTIAL, Installer, Settings, StageError
from installer.files import BackupError
from installer.vault import dpapi, protect_secret, read_secret

PASSWORD = 'Senha-publica-teste-342'
SECRET = 'segredo-FALSO-342'
ACCOUNTS = {'a': {'id': 'a', 'label': 'Conta falsa', 'refresh_token': SECRET}}
pytestmark = pytest.mark.skipif(os.name != 'nt', reason='DPAPI e caminhos do Windows')


@pytest.fixture(autouse=True)
def isolated(monkeypatch):
    """Nada do PC real é consultado nem alterado; KDF curto só para o teste."""
    monkeypatch.setattr(pack, 'ITERATIONS', 1000)
    monkeypatch.setattr(engine, 'command', Mock())
    monkeypatch.setattr(engine, 'no_orca', Mock())
    monkeypatch.setattr(system, 'capture', Mock(return_value=None))
    monkeypatch.setattr(system, 'freeze', Mock(return_value='aiortc==1.17.0\nfastapi==0.115.0\n'))
    monkeypatch.setattr(system, 'task_names', Mock(return_value=['Time de Fora - Iniciar']))
    monkeypatch.setattr(system, 'read_user_env', Mock(return_value={'TDF_X': ['1', 1]}))
    monkeypatch.setattr(system, 'write_user_env', Mock())
    monkeypatch.setattr(system, 'read_chiaki_reg', Mock(return_value=None))
    monkeypatch.setattr(system, 'write_chiaki_reg', Mock(return_value=True))
    monkeypatch.setattr(system, 'chiaki_present', Mock(return_value=False))


def put(path, content='publico'):
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(content, bytes):
        path.write_bytes(content)
    else:
        path.write_text(content, encoding='utf-8')
    return path


def machine(tmp_path, name, mode, scope='sistema', **extra):
    base = tmp_path / name
    (base / 'root').mkdir(parents=True, exist_ok=True)
    return Settings(tmp_path / 'destino', base / 'root', PASSWORD, mode, base / 'user', base / 'user/AppData/Local',
                    base / 'roaming', scope=scope, **extra)


def source(tmp_path, scope='sistema'):
    s = machine(tmp_path, 'origem', 'save', scope)
    for name in ('Iniciar-Tudo.ps1', 'Iniciar-Api.ps1', 'Api-Supervisor.ps1'):
        put(s.tdf / name, f"$repo = '{s.root}\\locaplay'")
    for name in ESSENTIAL:
        put(s.tdf / name, protect_secret(SECRET))
    put(s.tdf / 'ps4-second-screen/credencial.dpapi', dpapi(SECRET.encode()))
    put(s.tdf / 'media/avatar.png', b'PNG-falso')
    put(s.tdf / 'agent-venv/Scripts/python.exe')
    put(s.tdf / 'logs/agente.log')
    put(s.tdf / 'tunnel.log')
    put(s.repo / 'agent/config.json', json.dumps({'ps5_cloud_duid': SECRET, 'dir': str(s.tdf)}))
    put(s.repo / 'agent/config.json.bak-velho', SECRET)
    put(s.repo / 'backend/.env', f'CHAVE={SECRET}')
    accounts = base64.b64encode(dpapi(json.dumps(ACCOUNTS).encode()))
    put(s.repo / 'agent/data/psn_accounts.json.dpapi', psn.MAGIC + accounts)
    put(s.repo / 'agent/data/remoteplay_profiles.json', '{}')
    put(s.user / '.ssh/id_ed25519', SECRET)
    put(s.user / '.gitconfig', '[user]')
    put(s.user / '.claude/memory/MEMORY.md', 'memoria')
    put(s.user / '.claude.json', SECRET)
    put(s.user / '.codex/auth.json', SECRET)
    put(s.user / '.gemini/bin/agy.exe', b'agy')
    put(s.user / '.orca/bots.json')
    put(s.roaming / 'orca/bots/bot.json')
    put(s.roaming / 'orca/Cache/lixo')
    put(s.root / '_orchestrator/state.json')
    put(s.root / 'regressivo/yarn.lock')
    return s


def save(tmp_path, scope='sistema'):
    installer = Installer(source(tmp_path, scope))
    installer.save()
    return installer.s


def names(backup):
    return set(pack.verify(backup, PASSWORD)[1])


def restore(installer):
    installer.load()
    installer.restore()
    installer.secrets()
    installer.paths()
    (installer.s.repo / '.git').mkdir(parents=True, exist_ok=True)   # o clone é mockado
    installer.repo_files()
    installer.psn_logins()


def test_system_backup_excludes_orca_venvs_and_logs(tmp_path):
    s = save(tmp_path)
    found = names(s.result)
    assert {'tdf/media/avatar.png', 'agent/config.json', 'backend/.env', 'agent-data/remoteplay_profiles.json',
            'ssh/id_ed25519', 'git/.gitconfig'} <= found
    assert not [n for n in found if n.startswith(('orca', 'dot-orca', 'claude', 'codex', 'gemini', 'raiz'))]
    assert not [n for n in found if 'venv' in n or n.endswith(('.log', '.dpapi', '.bak-velho'))]
    assert pack.read_header(s.result)['mode'] == 'sistema'


def test_full_backup_is_system_plus_orca(tmp_path):
    system_only = names(save(tmp_path / 'a').result)
    full = names(save(tmp_path / 'b', 'full').result)
    assert system_only < full
    assert {'orca-roaming/bots/bot.json', 'dot-orca/bots.json', 'claude/memory/MEMORY.md',
            'claude-json/.claude.json', 'codex/auth.json', 'gemini/bin/agy.exe',
            'raiz/_orchestrator/state.json', 'raiz/regressivo/yarn.lock'} <= full
    assert 'orca-roaming/Cache/lixo' not in full


def test_nothing_readable_inside_the_backup_file(tmp_path):
    s = save(tmp_path, 'full')
    raw = s.result.read_bytes()
    for needle in (SECRET.encode(), b'id_ed25519', b'config.json'):
        assert needle not in raw
    assert list(s.backup.iterdir()) == [s.result]          # sem sobras em claro
    with pytest.raises(BackupError, match='Senha errada'):
        pack.verify(s.result, PASSWORD + '!')


@pytest.mark.parametrize('damage', ['flip', 'truncate', 'append', 'header'])
def test_damaged_backup_is_rejected_and_writes_nothing(tmp_path, damage):
    s = save(tmp_path)
    raw = bytearray(s.result.read_bytes())
    if damage == 'flip':
        raw[-20] ^= 1
    elif damage == 'truncate':
        del raw[-40:]
    elif damage == 'append':
        raw += b'x'
    else:
        at = raw.index(b'"mode": "sistema"')
        raw[at:at + 17] = b'"mode": "full"   '
    s.result.write_bytes(bytes(raw))
    target = machine(tmp_path, 'novo', 'restore')
    target.backup = s.result
    with pytest.raises(BackupError):
        restore(Installer(target))
    assert not target.tdf.exists() and not target.user.exists()


def test_restore_on_clean_machine_recreates_dpapi_and_paths(tmp_path):
    s = save(tmp_path)
    target = machine(tmp_path, 'novo', 'restore')
    target.backup = s.result
    installer = Installer(target)
    installer.preflight()
    restore(installer)
    assert read_secret(target.tdf / 'db-password.dpapi') == SECRET
    assert dpapi((target.tdf / 'ps4-second-screen/credencial.dpapi').read_bytes(), False) == SECRET.encode()
    assert psn._open(target.repo / 'agent/data/psn_accounts.json.dpapi') == ACCOUNTS
    assert (target.tdf / 'media/avatar.png').read_bytes() == b'PNG-falso'
    config = json.loads((target.repo / 'agent/config.json').read_text(encoding='utf-8'))
    assert config == {'ps5_cloud_duid': SECRET, 'dir': str(target.tdf)}
    assert str(target.root) in (target.tdf / 'Iniciar-Tudo.ps1').read_text(encoding='utf-8')
    assert (target.user / '.ssh/id_ed25519').read_text() == SECRET


def test_system_restore_from_full_backup_does_not_touch_orca(tmp_path):
    s = save(tmp_path, 'full')
    target = machine(tmp_path, 'novo', 'restore')
    target.backup = s.result
    mine = put(target.roaming / 'orca/bots/bot.json', 'deste PC')
    os.utime(mine, (1, 1))
    target.confirmed = True
    restore(Installer(target))
    assert mine.read_text() == 'deste PC'
    for folder in ('.orca', '.claude', '.codex', '.gemini'):
        assert not (target.user / folder).exists()
    assert not (target.root / '_orchestrator').exists()


def test_full_restore_brings_both(tmp_path):
    s = save(tmp_path, 'full')
    target = machine(tmp_path, 'novo', 'restore', 'full')
    target.backup = s.result
    restore(Installer(target))
    assert (target.roaming / 'orca/bots/bot.json').is_file()
    assert (target.user / '.claude/memory/MEMORY.md').read_text() == 'memoria'
    assert (target.root / '_orchestrator/state.json').is_file()
    assert (target.tdf / 'media/avatar.png').is_file()


def test_full_restore_refuses_system_backup(tmp_path):
    s = save(tmp_path)
    target = machine(tmp_path, 'novo', 'restore', 'full')
    target.backup = s.result
    with pytest.raises(StageError, match='backup Sistema'):
        Installer(target).preflight()


def test_overwrite_needs_confirmation_and_newer_files_are_kept(tmp_path):
    s = save(tmp_path)
    target = machine(tmp_path, 'novo', 'restore')
    target.backup = s.result
    older = put(target.user / '.ssh/id_ed25519', 'antigo')
    os.utime(older, (1_000_000_000,) * 2)
    newer = put(target.user / '.gitconfig', '[deste pc, mais novo]')
    os.utime(newer, (4_000_000_000,) * 2)
    installer = Installer(target)
    counts, _ = installer.preview()
    assert counts['substituidos'] == 1 and counts['preservados'] == 1
    with pytest.raises(StageError, match='Confirme'):
        installer.preflight()
    assert older.read_text() == 'antigo'
    target.confirmed = True
    installer.preflight()
    restore(installer)
    assert older.read_text() == SECRET
    assert newer.read_text() == '[deste pc, mais novo]'


@pytest.mark.parametrize('missing', ['agent/config.json', 'db-password.dpapi'])
def test_incomplete_installation_never_produces_a_backup(tmp_path, missing):
    s = source(tmp_path)
    (s.repo / missing if '/' in missing else s.tdf / missing).unlink()
    with pytest.raises(StageError):
        Installer(s).save()
    assert not list(s.backup.glob('*')) if s.backup.exists() else True


def test_no_space_and_read_failure_leave_no_file(tmp_path, monkeypatch):
    s = source(tmp_path)
    monkeypatch.setattr(engine.shutil, 'disk_usage', Mock(return_value=Mock(free=10)))
    with pytest.raises(StageError, match='Espaço insuficiente'):
        Installer(s).save()
    monkeypatch.undo()
    monkeypatch.setattr(pack, 'ITERATIONS', 1000)
    monkeypatch.setattr(engine, 'command', Mock())
    monkeypatch.setattr(system, 'freeze', Mock(return_value='a==1\n'))
    monkeypatch.setattr(system, 'task_names', Mock(return_value=[]))
    monkeypatch.setattr(system, 'read_user_env', Mock(return_value={}))
    monkeypatch.setattr(system, 'read_chiaki_reg', Mock(return_value=None))
    original = pack.PackWriter.add_file

    def fail(writer, name, path):
        if name == 'tdf/media/avatar.png':
            raise BackupError('Não foi possível ler um arquivo do backup: ' + name)
        original(writer, name, path)

    monkeypatch.setattr(pack.PackWriter, 'add_file', fail)
    with pytest.raises(BackupError):
        Installer(s).save()
    assert list(s.backup.iterdir()) == []


def test_remote_destination_is_refused(tmp_path):
    s = source(tmp_path)
    s.backup = Path(r'\\servidor\pasta')
    with pytest.raises(StageError, match='somente local'):
        Installer(s).preflight()


def test_junctions_are_not_followed(tmp_path):
    import subprocess
    s = source(tmp_path, 'full')
    outside = put(tmp_path / 'fora/segredo.txt').parent
    link = s.user / '.claude/atalho'
    subprocess.run(['cmd', '/c', 'mklink', '/J', str(link), str(outside)], check=True,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        entries, links = plan.collect(s)
        assert links == ['claude/atalho']
        assert not [e for e in entries if e.path.name == 'segredo.txt']
    finally:
        link.rmdir()


def test_inventory_shows_what_goes_in_and_the_size(tmp_path):
    s = source(tmp_path, 'full')
    totals, size, links = Installer(s).inventory()
    assert size == sum(total[2] for total in totals) > 0 and links == 0
    assert 'Orca: bots, memórias e perfis' in [total[0] for total in totals]
    s.scope = 'sistema'
    assert not [t for t in Installer(s).inventory()[0] if t[0].startswith('Orca')]


def test_crafted_member_cannot_escape(tmp_path):
    s = machine(tmp_path, 'novo', 'restore')
    installer = Installer(s)
    for item, relative in (('git', 'Start Menu/x.bat'), ('git', 'outro.bat'), ('tdf', '../x')):
        found = next(i for i in plan.ITEMS if i.key == item)
        with pytest.raises(BackupError):
            installer.target(found, relative)


def test_lock_keeps_code_pins_and_falls_back(tmp_path, monkeypatch):
    installer = Installer(machine(tmp_path, 'novo', 'restore'))
    installer.s.tdf.mkdir(parents=True)
    installer.meta['freeze-agent'] = 'aiortc==1.16.0\nnumpy==2.0.0\nvgamepad==0.1.0\n'
    requirements = put(tmp_path / 'req.txt', 'aiortc==1.17.0  # fixo\nnumpy>=1.26\n')
    run = Mock(side_effect=[StageError('conflito'), None])
    monkeypatch.setattr(engine, 'command', run)
    installer.install(Path('python.exe'), requirements, 'agent')
    assert (installer.s.tdf / 'restricoes-agent.txt').read_text() == 'numpy==2.0.0\n'
    assert '-c' in run.call_args_list[0].args[0] and '-c' not in run.call_args_list[1].args[0]
    assert 'lock' in installer.s.warnings[0]


def test_freeze_drops_urls_and_differences_are_reported():
    lock = system.pins('A_b==1.0\nx @ https://token@host/x.whl\n')
    assert lock == {'a-b': '1.0'}
    assert system.differences('a==1\nb==2\n', 'a==1\nb==3\n') == ['b: esperado 2, instalado 3']


def test_environment_merge_only_adds_what_is_missing():
    saved = {'Path': [r'C:\velho\bin;C:\sumiu', 2], 'NOVA': ['1', 1], 'TEMP': ['x', 1], 'JA': ['velho', 1]}
    changes = system.merge_env(saved, {'Path': [r'C:\atual', 2], 'ja': ['atual', 1]}, [r'C:\agy'],
                               exists=lambda p: p != r'C:\sumiu')
    assert changes == {'NOVA': ['1', 1], 'Path': [r'C:\atual;C:\velho\bin;C:\agy', 2]}


def test_firewall_declined_becomes_warning(tmp_path, monkeypatch):
    installer = Installer(machine(tmp_path, 'novo', 'restore'))
    monkeypatch.setattr(system, 'base_python', Mock(return_value=r"C:\Py's\python.exe"))
    monkeypatch.setattr(system, 'firewall_present', Mock(return_value=False))
    run = Mock(side_effect=StageError('recusado'))
    monkeypatch.setattr(engine, 'ps', run)
    installer.firewall()
    assert 'RunAs' in run.call_args.args[0] and 'firewall' in installer.s.warnings[0]


def test_final_check_reports_pending_items_without_failing(tmp_path, monkeypatch):
    installer = Installer(machine(tmp_path, 'novo', 'restore', 'full'))
    installer.s.tdf.mkdir(parents=True)
    installer.meta = {'freeze-agent': 'aiortc==1.17.0\n', 'meta': {'tasks': ['Time de Fora - Vigia']}}
    monkeypatch.setattr(system, 'responds', Mock(return_value=False))
    monkeypatch.setattr(system, 'firewall_present', Mock(return_value=True))
    installer.check_system()
    text = (installer.s.tdf / 'relatorio-restauracao.txt').read_text(encoding='utf-8-sig')
    assert '[PENDENTE] API local' in text and '[PENDENTE] Tarefa agendada "Time de Fora - Vigia"' in text
    assert '[OK] Regra de firewall' in text and '[OK] Versões do venv agent' in text
    assert 'gh auth login' in text and 'Antigravity' in text
