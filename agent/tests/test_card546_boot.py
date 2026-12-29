import os
import runpy
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[2]
OPS = ROOT / 'scripts' / 'ops'


class InicializacaoEgressTest(unittest.TestCase):
    def run_egress(self, *, fail=None, mkdir_fail=None):
        uvicorn = types.ModuleType('uvicorn')
        uvicorn.run = MagicMock()
        handler = MagicMock()
        logger = MagicMock()
        with patch.dict(sys.modules, {'uvicorn': uvicorn}), patch('os.makedirs', side_effect=mkdir_fail), patch.object(sys, 'path', sys.path.copy()), patch('logging.handlers.RotatingFileHandler', side_effect=fail, return_value=handler) as factory, patch('logging.getLogger', return_value=logger), patch('logging.StreamHandler') as fallback, patch('sys.stderr') as stderr:
            runpy.run_path(str(OPS / 'uvicorn_egress.py'))
        uvicorn.run.assert_called_once_with('app.main:app', host='127.0.0.1', port=8000, workers=1)
        return factory, handler, logger, fallback, stderr

    def test_log_rotativo(self):
        factory, handler, logger, fallback, _ = self.run_egress()
        self.assertTrue(factory.call_args.args[0].endswith('db-egress.log'))
        self.assertEqual(factory.call_args.kwargs['backupCount'], 20)
        self.assertEqual(factory.call_args.kwargs['maxBytes'], 10_000_000)
        logger.addHandler.assert_called_once_with(handler)
        self.assertFalse(logger.propagate)
        fallback.assert_not_called()

    def test_log_indisponivel_nao_impede_api(self):
        _, _, logger, fallback, stderr = self.run_egress(fail=PermissionError('segredo'))
        fallback.assert_called_once_with(stderr)
        logger.addHandler.assert_called_once_with(fallback.return_value)
        self.assertNotIn('segredo', ''.join(str(c) for c in stderr.write.call_args_list))

    def test_diretorio_indisponivel_nao_impede_api(self):
        _, _, logger, fallback, _ = self.run_egress(mkdir_fail=OSError('privado'))
        logger.addHandler.assert_called_once_with(fallback.return_value)

    def test_parametros_operacionais(self):
        import re
        script = (OPS / 'Iniciar-Api.ps1').read_text(encoding='utf-8-sig')
        expected = {'DB_POOL_MAX_SIZE': '10', 'DB_HEARTBEAT_POOL_MAX_SIZE': '1', 'DB_POOL_HTTP_503': 'true', 'DB_POOL_TIMEOUT': '5', 'DB_POOL_METRICS': 'true', 'DB_EGRESS_METRICS': 'true', 'TURN_CREDENTIAL_TTL_S': '1800', 'PAYMENT_PROVIDER': 'simulated'}
        for key, value in expected.items():
            self.assertRegex(script, rf"(?m)^\s*\$env:{key}\s*=\s*['\"]{value}['\"]\s*$")

    @unittest.skipUnless(os.name == 'nt', 'PowerShell Windows necessario')
    def test_powershell_caminho_e_controle(self):
        for shell in ('powershell.exe', 'pwsh.exe'):
            if not shutil.which(shell):
                self.fail(f'{shell} indisponivel')
            with self.subTest(shell=shell), tempfile.TemporaryDirectory(prefix='teste espaco ') as temp:
                command = next(line.strip() for line in (OPS / 'Iniciar-Api.ps1').read_text(encoding='utf-8-sig').splitlines() if 'Start-Process -FilePath $python' in line)
                control = ROOT / 'agent' / 'painel' / 'Controlar-Servico.ps1'
                ps = r'''
$ErrorActionPreference = 'Stop'
$path = $args[0]
$here = 'C:\Timedefora'
$ApiPort = 8000
$tokens = $null; $errors = $null
$ast = [System.Management.Automation.Language.Parser]::ParseFile($path, [ref]$tokens, [ref]$errors)
if ($errors.Count) { throw 'Sintaxe invalida' }
$names = @('Normalize-FullPath', 'Get-CommandExecutable', 'Test-PathInside', 'Test-ApiCommand', 'Test-ApiVenv', 'Test-ApiUvicornRow', 'Test-ApiStartupMatch', 'Test-TreeListensOtherPort', 'Api-Uvicorn', 'Api-Reiniciar')
foreach ($name in $names) {
 $fn = $ast.FindAll({ param($n) $n -is [System.Management.Automation.Language.FunctionDefinitionAst] }, $true) | Where-Object Name -eq $name
 Invoke-Expression $fn.Extent.Text
}
$global:events = @()
$t0 = Get-Date '2026-12-01T10:00:00Z'
function Get-ApiListenPids { @(10) }
function Get-ListenPortsByPid { @{} }
function Get-ApiStatePid { 11 }
function Get-PythonProcs {
 @(
  [pscustomobject]@{ProcessId=10; ParentProcessId=1; Name='python.exe'; ExecutablePath='C:\Timedefora\api-venv\Scripts\python.exe'; CommandLine='"C:\Timedefora\api-venv\Scripts\python.exe" -m uvicorn app.main:app --port 8000'; CreationDate=$t0},
  [pscustomobject]@{ProcessId=11; ParentProcessId=20; Name='python.exe'; ExecutablePath='C:\Timedefora\api-venv\Scripts\python.exe'; CommandLine='"C:\Timedefora\api-venv\Scripts\python.exe" "C:\Timedefora\uvicorn_egress.py"'; CreationDate=$t0},
  [pscustomobject]@{ProcessId=12; ParentProcessId=2; Name='python.exe'; ExecutablePath='C:\OutroVenv\Scripts\python.exe'; CommandLine='"C:\OutroVenv\Scripts\python.exe" -m uvicorn app.main:app --port 3370'; CreationDate=$t0}
 )
}
function Api-Vigias { [pscustomobject]@{ProcessId=20} }
function Stop-All($procs) { $global:events += @($procs | ForEach-Object ProcessId) }
function Api-Esperar($seconds) { return $true }
function Api-Parar { throw 'Nao deve parar vigia' }
function Api-Iniciar { throw 'Nao deve iniciar vigia' }
$found = @(Api-Uvicorn | ForEach-Object ProcessId)
if (($found -notcontains 10) -or ($found -notcontains 11) -or ($found -contains 12)) { throw 'Processos nao detectados ou demo incluida' }
Api-Reiniciar | Out-Null
if (($global:events -contains 20) -or ($global:events -contains 12) -or ($global:events -notcontains 11)) { throw 'Vigia/demo alterado ou egress nao parado' }
'''
                harness = Path(temp) / 'verifica.ps1'
                harness.write_text(ps, encoding='utf-8')
                result = subprocess.run([shell, '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', str(harness), str(control)], capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, result.stderr)
                # Executa apenas a chamada extraida, com Start-Process substituido por captura.
                harness.write_text("$python = 'python'; $BackendDirectory = 'backend'\nfunction Start-Process { param($FilePath, $ArgumentList, $WorkingDirectory, [switch]$NoNewWindow, [switch]$PassThru) if ($ArgumentList -ne ('\"{0}\"' -f (Join-Path $PSScriptRoot 'uvicorn_egress.py'))) { throw 'Caminho sem aspas' } }\n" + command, encoding='utf-8')
                subprocess.run([shell, '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', str(harness)], check=True, capture_output=True, text=True)
