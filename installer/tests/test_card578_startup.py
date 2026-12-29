import base64
import subprocess
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from installer.engine import Installer, Settings, StageError


SCRIPT = Path(__file__).resolve().parents[1] / 'register-startup.ps1'
PASSWORD = 'teste-público-ç'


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


def test_failure_does_not_disclose_credential_and_missing_credential_stops_first(tmp_path, monkeypatch):
    s = settings(tmp_path)
    call = Mock(return_value=SimpleNamespace(returncode=1))
    monkeypatch.setattr(subprocess, 'run', call)
    installer = Installer(s)
    with pytest.raises(StageError):
        installer.steps()[0][1]()
    call.assert_not_called()
    s.windows_password = PASSWORD
    with pytest.raises(StageError) as error:
        installer.startup()
    assert PASSWORD not in str(error.value)
    assert s.windows_password == ''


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
    if ($Force -or $Trigger.Count -ne 2 -or $Trigger[0] -ne 'boot' -or $Trigger[1] -ne 'logon' -or $Settings.Priority -ne 4 -or !$User -or $Password -ne 'teste-publico') { throw 'Parametros incorretos' }
    if ($Scenario -eq 'failure') { throw 'falha simulada' }
}
[Console]::SetIn([IO.StringReader]::new('dGVzdGUtcHVibGljbw=='))
$failed = $false
try { & $ScriptPath -TdfDirectory $Directory } catch { $failed = $true }
if ($Scenario -eq 'new' -and ($failed -or $global:registered -ne 1)) { exit 1 }
if ($Scenario -eq 'existing' -and (!$failed -or $global:registered -ne 0)) { exit 2 }
if ($Scenario -eq 'failure' -and (!$failed -or $global:registered -ne 1)) { exit 3 }
''', encoding='utf-8')
    result = subprocess.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-ExecutionPolicy',
                             'Bypass', '-File', str(harness), str(SCRIPT), str(tmp_path), scenario],
                            capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
