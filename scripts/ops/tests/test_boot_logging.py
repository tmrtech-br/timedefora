"""Isolated checks for boot logging and DNS retry without starting services."""
import subprocess
import unittest
from pathlib import Path


SCRIPT = Path(__file__).resolve().parents[1] / 'Iniciar-Tudo.ps1'


class BootLoggingTests(unittest.TestCase):
    def powershell(self, code):
        result = subprocess.run(['powershell.exe', '-NoProfile', '-Command', code],
                                text=True, capture_output=True, timeout=20)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_log_failure_does_not_stop_boot(self):
        self.powershell(r'''
$ErrorActionPreference = 'Stop'
$tokens=$null; $errors=$null
$tree=[System.Management.Automation.Language.Parser]::ParseFile('%s',[ref]$tokens,[ref]$errors)
if ($errors.Count) { throw 'parse error' }
$fn=$tree.Find({param($node) $node -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $node.Name -eq 'Write-Log'}, $true)
Invoke-Expression $fn.Extent.Text
function Add-Content { throw 'simulated log failure' }
function Write-Warning { throw 'simulated warning failure' }
$log='unused'
Write-Log 'test'
''' % str(SCRIPT).replace("'", "''"))

    def test_dns_scenarios(self):
        self.powershell(r'''
$ErrorActionPreference = 'Stop'
$source=Get-Content -Raw -LiteralPath '%s'
$start=$source.IndexOf('$dnsOk = $false')
$end=$source.IndexOf('function Read-Secret', $start)
if ($start -lt 0 -or $end -lt 0) { throw 'DNS block missing' }
$block=$source.Substring($start,$end-$start).Replace("[System.Net.Dns]::GetHostAddresses('aws-1-sa-east-1.pooler.supabase.com')",'Resolve-Mock')
if ($block -notmatch 'Resolve-Mock') { throw 'DNS mock missing' }
function Start-Sleep { param($Seconds) $script:sleeps++ }
function Write-Log { param($msg) $script:messages += $msg }
foreach($mode in @('success','retry','failure')) {
    $script:count=0; $script:sleeps=0; $script:messages=@(); $script:mode=$mode
    function Resolve-Mock { $script:count++; if ($script:mode -eq 'failure' -or ($script:mode -eq 'retry' -and $script:count -lt 3)) { throw 'simulated DNS failure' }; 'fake' }
    & ([scriptblock]::Create($block))
    $expected=@{success=1;retry=3;failure=60}[$mode]
    $pauses=@{success=0;retry=2;failure=60}[$mode]
    if ($script:count -ne $expected -or $script:sleeps -ne $pauses -or $script:messages.Count -ne 2 -or $script:messages[1] -notmatch "tentativas $expected$") { throw "DNS scenario failed: $mode" }
    if ($mode -eq 'failure' -and $script:messages[1] -notmatch 'indisponivel') { throw 'missing DNS failure' }
}
''' % str(SCRIPT).replace("'", "''"))


if __name__ == '__main__':
    unittest.main()
