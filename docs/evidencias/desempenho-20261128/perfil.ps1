param(
    [Parameter(Mandatory)] [int] $AgentPid,
    [Parameter(Mandatory)] [string] $PySpy,
    [Parameter(Mandatory)] [string] $OutputDirectory,
    [ValidateRange(1,600)] [int] $Seconds = 60
)
$ErrorActionPreference = 'Stop'
New-Item -ItemType Directory -Force -Path $OutputDirectory | Out-Null
foreach ($kind in 'cpu', 'gil') {
    $profileTemp = New-TemporaryFile
    try {
        $options = @('record', '--pid', $AgentPid, '--duration', $Seconds,
                     '--rate', 49, '--format', 'raw', '--output', $profileTemp.FullName)
        if ($kind -eq 'gil') { $options += '--gil' }
        & $PySpy @options *> $null
        if ($LASTEXITCODE -ne 0) { throw 'Falha ao coletar amostras. Confira o PID e a permissão.' }
        # O formato dobrado guarda pilhas e contagens, sem variáveis locais.
        # Persista apenas linhas de pilha reconhecidas, removendo os caminhos.
        $filtered = foreach ($line in Get-Content -LiteralPath $profileTemp.FullName) {
            if ($line -match '^[^;]+ \([^)]+\)(;[^;]+ \([^)]+\))* \d+$') {
                $line -replace ' \([^)]*[\\/]([^\\/)]+)\)', ' ($1)'
            }
        }
        $filtered | Set-Content -Encoding UTF8 (Join-Path $OutputDirectory "$kind.txt")
    } finally {
        Remove-Item -LiteralPath $profileTemp.FullName -ErrorAction SilentlyContinue
    }
}
