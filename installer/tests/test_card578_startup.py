import base64
import ctypes
import subprocess
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from installer.engine import Installer, Settings, StageError, Runner
from installer import system


SCRIPT = Path(__file__).resolve().parents[1] / 'register-startup.ps1'
PASSWORD = 'teste-público-ç'
REAL_VALIDATE = system.validate_windows_password


@pytest.fixture(autouse=True)
def safe_windows_checks(monkeypatch):
    monkeypatch.setattr(system, 'is_elevated', lambda: True)
    monkeypatch.setattr(system, 'validate_windows_password', lambda password: 0)


@pytest.mark.parametrize('success,expected', [(True, 0), (False, 1385)])
def test_native_batch_logon_validation_is_mocked(monkeypatch, success, expected):
    def identity(fmt, buffer, size):
        assert fmt == 2
        buffer.value = 'DOMINIO\\usuario'
        return True

    def login(user, domain, password, logon_type, provider, token):
        assert (user, domain, password, logon_type, provider) == ('usuario', 'DOMINIO', PASSWORD, 4, 0)
        if success:
            token._obj.value = 123
        return success

    close = Mock()
    libraries = {'secur32': SimpleNamespace(GetUserNameExW=Mock(side_effect=identity)),
                 'advapi32': SimpleNamespace(LogonUserW=Mock(side_effect=login)),
                 'kernel32': SimpleNamespace(CloseHandle=close)}
    monkeypatch.setattr(ctypes, 'WinDLL', lambda name, **kw: libraries[name])
    monkeypatch.setattr(ctypes, 'get_last_error', lambda: 1385)
    assert REAL_VALIDATE(PASSWORD) == expected
    assert close.call_count == int(success)


def settings(tmp_path):
    return Settings(tmp_path / 'backup', tmp_path / 'root', 'backup-publico', local=tmp_path)


def test_credential_only_sent_through_stdin_and_cleared(tmp_path, monkeypatch):
    s = settings(tmp_path)
    s.windows_password = PASSWORD
    call = Mock(return_value=SimpleNamespace(returncode=0))
    monkeypatch.setattr(subprocess, 'run', call)
    Installer(s).startup()
    args, kwargs = call.call_args
    assert PASSWORD not in repr(args)
    assert kwargs['input'] == base64.b64encode(PASSWORD.encode()) + b'\n'
    assert kwargs['stdout'] == kwargs['stderr'] == subprocess.DEVNULL
    assert s.windows_password == ''
    assert PASSWORD not in repr(s)


def test_failure_does_not_disclose_credential(tmp_path, monkeypatch):
    s = settings(tmp_path)
    call = Mock(return_value=SimpleNamespace(returncode=1))
    monkeypatch.setattr(subprocess, 'run', call)
    installer = Installer(s)
    s.windows_password = PASSWORD
    with pytest.raises(StageError) as error:
        installer.startup()
    assert PASSWORD not in str(error.value)
    assert s.windows_password == ''


@pytest.mark.parametrize('code,expected', [(1326, 'incorreta'), (1385, 'logon em lote'),
                                          (1327, 'sem senha'), (-1, 'validar')])
def test_validation_failure_precedes_writes_and_redacts(tmp_path, monkeypatch, code, expected):
    s = settings(tmp_path)
    s.windows_password = PASSWORD
    monkeypatch.setattr(system, 'validate_windows_password', lambda password: code)
    installer = Installer(s)
    write = Mock()
    runner = Runner([installer.steps()[0], ('gravar', write)])
    notify = Mock()
    assert not runner.run(notify)
    write.assert_not_called()
    assert expected in str(notify.call_args_list)
    assert PASSWORD not in str(notify.call_args_list)
    assert s.windows_password == ''


def test_elevation_fails_before_writes(tmp_path, monkeypatch):
    s = settings(tmp_path)
    s.windows_password = PASSWORD
    monkeypatch.setattr(system, 'is_elevated', lambda: False)
    installer = Installer(s)
    write = Mock()
    notify = Mock()
    assert not Runner([installer.steps()[0], ('gravar', write)]).run(notify)
    write.assert_not_called()
    assert 'administrador' in str(notify.call_args_list)


@pytest.mark.parametrize('panel', [True, False])
def test_no_password_and_panel_continue_without_registration(tmp_path, monkeypatch, panel):
    s = settings(tmp_path)
    s.allow_elevation = not panel
    installer = Installer(s)
    process = Mock()
    monkeypatch.setattr(subprocess, 'run', process)
    following = Mock()
    runner = Runner([installer.steps()[0], ('tarefa', installer.startup), ('seguinte', following)])
    assert runner.run(Mock())
    following.assert_called_once()
    process.assert_not_called()
    assert any('início automático' in message.lower() for message in s.warnings)


def test_existing_task_warns_and_runner_continues(tmp_path, monkeypatch):
    s = settings(tmp_path)
    s.windows_password = PASSWORD
    installer = Installer(s)
    monkeypatch.setattr(subprocess, 'run', Mock(return_value=SimpleNamespace(returncode=10)))
    following = Mock()
    assert Runner([installer.steps()[0], ('tarefa', installer.startup), ('seguinte', following)]).run(Mock())
    following.assert_called_once()
    assert any('existente preservada' in message for message in s.warnings)


def test_runner_retries_only_failed_stage(tmp_path, monkeypatch):
    s = settings(tmp_path)
    s.windows_password = PASSWORD
    installer = Installer(s)
    process = Mock(side_effect=[SimpleNamespace(returncode=1), SimpleNamespace(returncode=0)])
    monkeypatch.setattr(subprocess, 'run', process)
    before, after = Mock(), Mock()
    runner = Runner([('antes', before), ('tarefa', installer.startup), ('depois', after)])
    assert not runner.run(Mock())
    assert runner.completed == 1
    s.windows_password = PASSWORD
    assert runner.run(Mock())
    before.assert_called_once()
    after.assert_called_once()


def test_timeout_clears_credential(tmp_path, monkeypatch):
    s = settings(tmp_path)
    s.windows_password = PASSWORD
    monkeypatch.setattr(subprocess, 'run', Mock(side_effect=subprocess.TimeoutExpired('teste', 60)))
    with pytest.raises(StageError):
        Installer(s).startup()
    assert s.windows_password == ''


@pytest.mark.parametrize('scenario', ['new', 'existing', 'failure'])
def test_powershell_registration_is_isolated_and_never_replaces(tmp_path, scenario):
    (tmp_path / 'Iniciar-Tudo.ps1').write_text('# teste', encoding='utf-8')
    harness = tmp_path / 'harness.ps1'
    harness.write_text(r'''
param($ScriptPath, $Directory, $Scenario)
$ErrorActionPreference = 'Stop'
$global:registered = 0
function Get-ScheduledTask { param($TaskName, $ErrorAction) if ($Scenario -eq 'existing') { return 'existente' } }
function New-ScheduledTaskAction { param($Execute, $Argument) return 'acao' }
function New-ScheduledTaskTrigger { param([switch]$AtStartup, [switch]$AtLogOn, $User) if ($AtStartup) { return 'boot' } else { return 'logon' } }
function New-ScheduledTaskSettingsSet { param([switch]$AllowStartIfOnBatteries, [switch]$DontStopIfGoingOnBatteries, [switch]$StartWhenAvailable, $ExecutionTimeLimit, $RestartCount, $RestartInterval) return [pscustomobject]@{Priority=7} }
function Register-ScheduledTask {
    param($TaskName, $Action, $Trigger, $Settings, $User, $Password, $Description, [switch]$Force)
    $global:registered++
    $expected = 'teste-p' + [char]0xFA + 'blico-' + [char]0xE7
    if ($Force -or $Trigger.Count -ne 2 -or $Trigger[0] -ne 'boot' -or $Trigger[1] -ne 'logon' -or $Settings.Priority -ne 4 -or !$User -or $Password -cne $expected) { throw 'Parametros incorretos' }
    if ($Scenario -eq 'failure') { throw 'falha simulada' }
}
[Console]::SetIn([IO.StringReader]::new('dGVzdGUtcMO6YmxpY28tw6c='))
$failed = $false
try { & $ScriptPath -TdfDirectory $Directory } catch { $failed = $true }
if ($Scenario -eq 'existing' -and ($LASTEXITCODE -ne 10 -or $global:registered -ne 0)) { exit 2 }
if ($Scenario -eq 'new' -and ($failed -or $global:registered -ne 1)) { exit 1 }
if ($Scenario -eq 'failure' -and (!$failed -or $global:registered -ne 1)) { exit 3 }
''', encoding='utf-8')
    result = subprocess.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-ExecutionPolicy',
                             'Bypass', '-File', str(harness), str(SCRIPT), str(tmp_path), scenario],
                            capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
