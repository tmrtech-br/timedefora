"""Bloqueantes da revisão do PR 562. Só pastas temporárias, cmdlets falsos e dados falsos."""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
from unittest.mock import Mock

import pytest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PySide6.QtWidgets import QApplication, QLabel

from installer import app as ui, engine, history, pack, system
from installer.engine import Installer
from test_backup_modes import PASSWORD, isolated, machine, put, source  # noqa: F401 (fixture)

pytestmark = pytest.mark.skipif(os.name != 'nt', reason='DPAPI e Windows')


def complete(tmp_path, scope='full'):
    """Instalação com todas as partes esperadas presentes."""
    s = source(tmp_path, scope)
    for name in ('planos', 'prompts', 'regressivo', 'bancada', 'diagnosticos', 'anexos-cards',
                 'auditoria_chatgpt', 'local', 'relatorios', '_LocaPlay_Backups', 'Portatil'):
        put(s.root / name / 'a.txt')
    put(s.user / '.config/ferramenta.json', '{}')
    put(s.tdf / 'api-venv/Scripts/python.exe')
    (s.repo / '.git').mkdir(parents=True)
    return s


@pytest.fixture(autouse=True)
def bundle(monkeypatch, isolated):  # noqa: F811 (depois do mock genérico)
    """O `git bundle create` falso grava o arquivo no caminho pedido."""
    created = []

    def command(args, *rest, **kwargs):
        if 'bundle' in args:
            path = Path(args[args.index('create') + 1])
            path.write_bytes(b'BUNDLE-falso')
            created.append(path)

    monkeypatch.setattr(engine, 'command', command)
    return created


def saved(s):
    Installer(s).save()
    return pack.read_header(s.result)


def test_complete_installation_is_not_partial(tmp_path):
    s = complete(tmp_path)
    header = saved(s)
    assert s.missing == [] and header['partial'] is False and header['missing'] == []


@pytest.mark.parametrize('relative,expected', [
    ('repo:backend/.env', 'Ambiente da API'), ('repo:agent/data', 'Dados do agente'),
    ('user:.ssh', 'Chaves SSH'), ('user:.config', 'Configurações de ferramentas'),
    ('user:.gitconfig', 'Configuração do Git'), ('user:.claude', 'Perfil Claude'),
    ('user:.claude.json', 'Sessão Claude'), ('user:.codex', 'Perfil Codex'),
    ('user:.gemini', 'Perfil AGY/Gemini'), ('user:.orca', 'Orca: dados do usuário'),
    ('root:_orchestrator', 'Equipe: _orchestrator'), ('root:planos', 'Equipe: planos'),
    ('tdf:media', 'Avatares e mídia'), ('tdf:api-venv', 'Versões do venv api'),
    ('repo:.git', 'Código do locaplay')])
def test_each_missing_part_marks_the_backup_partial(tmp_path, relative, expected):
    s = complete(tmp_path)
    base, path = relative.split(':')
    target = getattr(s, base) / path
    shutil.rmtree(target) if target.is_dir() else target.unlink()
    header = saved(s)
    assert any(expected in item for item in s.missing), s.missing
    assert header['partial'] is True and header['missing'] == s.missing
    assert any('PARCIAL' in warning for warning in s.warnings)


def test_skipped_link_is_listed_by_name(tmp_path):
    s = complete(tmp_path)
    outside = put(tmp_path / 'fora/x.txt').parent
    link = s.user / '.claude/atalho'
    subprocess.run(['cmd', '/c', 'mklink', '/J', str(link), str(outside)], check=True,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        saved(s)
    finally:
        link.rmdir()
    assert any('claude/atalho' in item for item in s.missing)


def test_huge_missing_list_still_fits_the_header(tmp_path):
    s = complete(tmp_path)
    names = [f'claude/{"á" * 300}{index}' for index in range(500)]
    assert len(engine.header_list(names)) == 101 and '400' in engine.header_list(names)[-1]
    header = {'mode': 'full', 'missing': engine.header_list(names)}
    target = tmp_path / 'grande.tdfbackup'
    with pack.PackWriter(target, PASSWORD, header):
        pass
    assert len(pack.read_header(target)['missing']) == 101


def test_bundle_is_never_written_to_the_destination(tmp_path, monkeypatch, bundle):
    local_temp = tmp_path / 'temp-local'
    local_temp.mkdir()
    monkeypatch.setattr(tempfile, 'tempdir', str(local_temp))
    s = complete(tmp_path)
    seen = []
    original = pack.PackWriter.add_file

    def spy(writer, name, path):
        seen.extend(p.name for p in s.backup.rglob('*'))
        original(writer, name, path)

    monkeypatch.setattr(pack.PackWriter, 'add_file', spy)
    saved(s)
    [path] = bundle
    assert path.is_relative_to(local_temp) and not path.is_relative_to(s.backup)
    assert all(name.endswith('.partial') for name in seen)
    assert not path.exists() and list(s.backup.iterdir()) == [s.result]


def test_firewall_script_opens_only_udp_on_private_profile(tmp_path):
    script = Path(engine.__file__).with_name('firewall.ps1').read_text(encoding='utf-8-sig')
    program = put(tmp_path / 'python.exe')
    fakes = ('function Get-NetFirewallRule { param($DisplayName) "antiga:$DisplayName" }\n'
             'function Remove-NetFirewallRule { process { Write-Host "REMOVE $_" } }\n'
             'function New-NetFirewallRule { param($DisplayName,$Direction,$Action,$Protocol,$Program,$Profile) '
             'Write-Host "NEW|$DisplayName|$Direction|$Protocol|$($Profile -join \',\')" }\n')
    env = {k: v for k, v in os.environ.items() if k.upper() != 'PSMODULEPATH'}
    output = subprocess.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-Command', '-'],
                            input=f"{fakes}& {{\n{script}\n}} -Program '{program}'\n\n", env=env,
                            capture_output=True, text=True, check=True).stdout
    assert [line for line in output.splitlines() if line.startswith('NEW')] == [
        'NEW|Time de Fora - Python (UDP)|Inbound|UDP|Private']
    assert 'REMOVE antiga:Time de Fora - Python*' in output


@pytest.mark.parametrize('rules,present', [
    ('Time de Fora - Python (UDP)|Private\n', True),
    ('', False),
    ('Time de Fora - Python (UDP)|Private, Public\n', False),
    ('Time de Fora - Python (UDP)|Private\nTime de Fora - Python (TCP)|Private\n', False)])
def test_firewall_is_accepted_only_in_the_narrow_form(monkeypatch, rules, present):
    monkeypatch.setattr(system, 'capture', Mock(return_value=rules))
    assert system.firewall_present() is present


@pytest.fixture
def window(tmp_path, monkeypatch):
    monkeypatch.setattr(engine.Installer, 'inventory', Mock(return_value=([], 0, 0)))   # não varrer o PC real
    application = QApplication.instance() or QApplication([])
    application.setStyleSheet(ui.STYLE)
    result = ui.Window(history_folder=tmp_path / 'historico')
    yield result
    for task in (result.measure_task, result.task, result.operation):
        if task:
            task.wait()
    result.close()


def test_both_panels_warn_that_the_database_is_not_included(window):
    for button in (window.create_button, window.restore_button):
        texts = [w.text() for w in button.parentWidget().findChildren(QLabel)]
        assert any('Supabase' in text and 'não entra' in text for text in texts)


def test_partial_backup_is_shown_in_result_and_history(window, tmp_path, monkeypatch):
    def run(runner, notify):
        window.installer.s.missing = ['Chaves SSH: nada encontrado']
        window.installer.s.result = tmp_path / 'x.tdfbackup'
        runner.completed = len(runner.steps)
        return True

    monkeypatch.setattr(engine.Runner, 'run', run)
    window.destination.setText(str(tmp_path / 'destino'))
    window.new_password.setText(PASSWORD)
    window.repeat_password.setText(PASSWORD)
    window.create()
    window.operation.wait()
    QApplication.processEvents()
    assert 'PARCIAL' in window.status.text() and 'Chaves SSH' in window.log.toPlainText()
    assert history.load(window.history_folder)[0]['partial'] is True
    assert 'PARCIAL' in window.history_list.item(0).text()


def test_partial_backup_is_announced_before_and_after_restore(window, tmp_path, monkeypatch):
    s = complete(tmp_path)
    shutil.rmtree(s.user / '.ssh')
    saved(s)
    window.source.setText(str(s.result))
    assert 'PARCIAL' in window.source_info.text()
    target = machine(tmp_path, 'novo', 'restore', 'full')
    target.backup = s.result
    installer = Installer(target)
    installer.load()
    target.tdf.mkdir(parents=True)
    monkeypatch.setattr(system, 'responds', Mock(return_value=True))
    installer.check_system()
    assert '[PENDENTE] Backup de origem completo' in target.report and 'Chaves SSH' in target.report
