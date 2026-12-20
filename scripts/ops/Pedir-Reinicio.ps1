# Pede o reinício da API ou do ConsoleAgent sem administrador e espera o resultado.
#   powershell -ExecutionPolicy Bypass -File "$env:LOCALAPPDATA\Timedefora\Pedir-Reinicio.ps1" -Alvo api
# Reiniciar derruba sessões em andamento: confira antes no painel.
# Saída: 0 = reiniciado e respondendo; 1 = falhou; 2 = o vigia de reinício não está rodando.
param(
    [Parameter(Mandatory)][ValidateSet('api', 'agente')][string]$Alvo,
    [string]$Pasta = (Join-Path $env:LOCALAPPDATA 'Timedefora'),
    [string]$Url,
    [int]$PickupSeconds = 60,
    [int]$ResultSeconds = 90,
    [int]$HealthSeconds = 360
)
$ErrorActionPreference = 'Stop'
$Alvo = $Alvo.ToLowerInvariant()
if (-not $Url) { $Url = if ($Alvo -eq 'api') { 'http://127.0.0.1:8000/health' } else { 'http://127.0.0.1:8765/' } }
function Fail($message, $code = 1) { [Console]::Error.WriteLine($message); exit $code }

$requests = Join-Path $Pasta 'pedidos-reinicio'
$absent = 'O vigia de reinício não está rodando. Ele sobe com a tarefa "Time de Fora - Iniciar".'
if (-not (Test-Path -LiteralPath $requests -PathType Container)) { Fail $absent 2 }
$request = Join-Path $requests "$Alvo.pedido"
$resultPath = Join-Path $requests "$Alvo.resultado"

# Cria fora do nome final e renomeia: o vigia nunca vê o arquivo pela metade. Pedido já pendente é reaproveitado.
if (-not (Test-Path -LiteralPath $request)) {
    $temp = Join-Path $requests "$([Guid]::NewGuid().ToString('N')).tmp"
    [IO.File]::WriteAllBytes($temp, [byte[]]@())
    [IO.File]::SetLastWriteTimeUtc($temp, [DateTime]::UtcNow)
    $ticks = [IO.File]::GetLastWriteTimeUtc($temp).Ticks
    try { [IO.File]::Move($temp, $request) }
    catch {
        Remove-Item -LiteralPath $temp -Force
        Fail 'Outro pedido foi criado ao mesmo tempo; tente de novo.'
    }
} else {
    $ticks = [IO.File]::GetLastWriteTimeUtc($request).Ticks
}
Write-Host "Pedido de reinício ($Alvo) criado; aguardando o vigia..."

$pickup = (Get-Date).AddSeconds($PickupSeconds)
$deadline = (Get-Date).AddSeconds($PickupSeconds + $ResultSeconds)
$result = $null
while (-not $result) {
    try {
        $row = Get-Content -LiteralPath $resultPath -Raw | ConvertFrom-Json
        if ($row.pedido_ticks -eq $ticks) { $result = $row; break }
    } catch { }
    if ((Test-Path -LiteralPath $request) -and (Get-Date) -ge $pickup) {
        Remove-Item -LiteralPath $request -Force -ErrorAction SilentlyContinue
        Fail $absent 2
    }
    if ((Get-Date) -ge $deadline) { Fail 'O vigia não informou o resultado. Veja logs\reinicio.log.' }
    Start-Sleep -Milliseconds 300
}
if (-not $result.ok) { Fail "Reinício recusado ou falhou: $($result.motivo). Veja logs\reinicio.log." }

Write-Host "Reiniciado; aguardando $Url ..."
$deadline = (Get-Date).AddSeconds($HealthSeconds)
while ((Get-Date) -lt $deadline) {
    try {
        if ((Invoke-WebRequest -UseBasicParsing $Url -TimeoutSec 3).StatusCode -eq 200) { Write-Host "$Alvo respondendo."; exit 0 }
    } catch { }
    Start-Sleep -Seconds 1
}
Fail "Reiniciado, mas $Url não respondeu em $HealthSeconds s. Veja a pasta logs."
