# Somente dados públicos de teste. Não contém nem lê credenciais reais.
param([Parameter(Mandatory)][string]$Output)
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'Cofre.ps1')
$data = @{ 'db-password.dpapi' = 'apenas-vetor-público-ç-🔑'; 'tunnel-token.dpapi' = 'não-é-credencial' }
$temp = [IO.Path]::GetTempFileName()
try {
    Protect-Cofre ($data | ConvertTo-Json -Compress) 'Senha-publica-teste-331' $temp
    [IO.File]::WriteAllText($Output, ([BitConverter]::ToString([IO.File]::ReadAllBytes($temp))).Replace('-', '').ToLowerInvariant())
} finally { Remove-Item -LiteralPath $temp }
