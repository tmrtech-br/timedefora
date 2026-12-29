"""Card #342: a janela de backup, sem executar nada no PC real."""
import os
from pathlib import Path
from unittest.mock import Mock

import pytest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PySide6.QtWidgets import QApplication

from installer import app as ui, engine, history, pack

PASSWORD = 'Senha-publica-teste-342'


@pytest.fixture
def window(tmp_path, monkeypatch):
    application = QApplication.instance() or QApplication([])
    application.setStyleSheet(ui.STYLE)
    monkeypatch.setattr(engine.Runner, 'run', Mock(return_value=True))
    monkeypatch.setattr(engine.Installer, 'inventory', Mock(return_value=([], 0, 0)))   # não varrer o PC real
    result = ui.Window(history_folder=tmp_path / 'historico')
    yield result
    for task in (result.measure_task, result.task, result.operation):
        if task:
            task.wait()
    result.close()


def test_opens_idle_with_system_as_default_and_four_operations(window):
    assert window.runner is None
    assert window.create_button.text() == 'Criar backup Sistema'
    assert window.restore_button.text() == 'Restaurar backup Sistema'
    assert not window.create_scope.orca.isEnabled()
    window.create_scope.full.setChecked(True)
    window.restore_scope.full.setChecked(True)
    assert window.create_button.text() == 'Criar backup Full'
    assert window.restore_button.text() == 'Restaurar backup Full'
    assert window.create_scope.orca.isEnabled()


@pytest.mark.parametrize('password,repeat', [('curta', 'curta'), (PASSWORD, PASSWORD + 'x')])
def test_create_validates_password_before_starting(window, tmp_path, password, repeat):
    window.destination.setText(str(tmp_path))
    window.new_password.setText(password)
    window.repeat_password.setText(repeat)
    window.create()
    assert window.runner is None and window.status.text()


def test_restore_is_only_started_after_confirmation(window, tmp_path, monkeypatch):
    window.source.setText(str(tmp_path))      # pasta no formato antigo
    window.restore_password.setText(PASSWORD)
    window.windows_password.setText('senha-Windows-de-teste')
    asked = Mock(return_value=False)
    monkeypatch.setattr(window, 'ask', asked)
    window.restore()
    window.task.wait()
    QApplication.processEvents()
    assert 'Orca não serão alterados' in asked.call_args.args[1]
    assert window.runner is None


def test_restore_allows_empty_masked_windows_password(window, tmp_path, monkeypatch):
    window.source.setText(str(tmp_path))
    window.restore_password.setText(PASSWORD)
    assert window.windows_password.echoMode() == ui.QLineEdit.Password
    asked = Mock(return_value=False)
    monkeypatch.setattr(window, 'ask', asked)
    window.restore()
    window.task.wait()
    QApplication.processEvents()
    asked.assert_called_once()
    assert window.runner is None


def test_retry_startup_requires_new_password_and_resumes(window, tmp_path, monkeypatch):
    settings = engine.Settings(tmp_path / 'backup', tmp_path / 'root', PASSWORD)
    installer = engine.Installer(settings)
    window.installer = installer
    window.runner = engine.Runner([('Início', installer.startup)])
    window.startup_retry_required = True
    window.start()
    assert 'Informe novamente' in window.status.text()
    assert settings.windows_password == ''
    operation = Mock()
    monkeypatch.setattr(ui, 'Operation', Mock(return_value=operation))
    window.windows_password.setText('senha-Windows-de-teste')
    window.start()
    assert settings.windows_password == 'senha-Windows-de-teste'
    assert window.windows_password.text() == ''
    operation.start.assert_called_once()
    window.operation = None
    window.set_busy(False)


def test_system_file_disables_full_restore(window, tmp_path, monkeypatch):
    backup = tmp_path / 'a.tdfbackup'
    backup.touch()
    monkeypatch.setattr(pack, 'read_header', Mock(return_value={'mode': 'sistema', 'created': '2026-12-20T10:00:00',
                                                               'bytes': 2048}))
    window.restore_scope.full.setChecked(True)
    window.source.setText(str(backup))
    assert not window.restore_scope.full.isEnabled()
    assert window.restore_scope.value == 'sistema'
    assert '20/12' in window.source_info.text() or '2026-12-20' in window.source_info.text()


def test_finished_operation_is_recorded_without_password(window, tmp_path):
    window.destination.setText(str(tmp_path / 'destino'))
    window.new_password.setText(PASSWORD)
    window.repeat_password.setText(PASSWORD)
    window.create()
    window.operation.wait()
    QApplication.processEvents()
    assert window.new_password.text() == ''
    [entry] = history.load(window.history_folder)
    assert entry['operation'] == 'Backup' and entry['scope'] == 'sistema' and entry['ok']
    stored = b''.join(p.read_bytes() for p in window.history_folder.iterdir())
    assert PASSWORD.encode() not in stored


def test_history_survives_damaged_file(tmp_path):
    (tmp_path / 'historico.json').write_text('{lixo')
    assert history.load(tmp_path) == []


def test_sizes_and_free_space_of_a_folder_not_created_yet(tmp_path):
    assert ui.size_text(512) == '512 B' and ui.size_text(3 * 1024 ** 3) == '3,0 GB'
    assert ui.free_space(tmp_path / 'nova' / 'pasta') > 0


def test_external_error_text_is_not_shown():
    assert 'SEGREDO' not in ui.safe_message(ValueError('SEGREDO'))
