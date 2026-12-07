<# Bancada somente leitura. Os unicos efeitos sao criar/acrescentar o CSV de saida.
   Cenarios devem ser rotulos neutros (ex.: ps4-ps5), nunca nomes/IDs de clientes.
   Get-Counter pode estar localizado; sensor ausente vira indisponivel.
#>
[CmdletBinding()]
param(
    [ValidateRange(1,86400)][int]$DuracaoSegundos = 60,
    [ValidateRange(1,3600)][int]$IntervaloSegundos = 10,
    [Parameter(Mandatory=$true)][string]$Saida,
    [ValidatePattern('^[a-zA-Z0-9_-]{1,48}$')][string]$Cenario = 'baseline',
    [ValidateRange(0,2147483647)][int]$AgentProcessId = 0
)
$ErrorActionPreference = 'Stop'
# Translate English performance object/counter names on localized Windows.
# Registry access is read-only; absence retains the original paths.
$CounterNames = @{}
try {
    $English = (Get-ItemProperty -LiteralPath 'HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion\Perflib\009' -Name Counter).Counter
    $Local = (Get-ItemProperty -LiteralPath 'HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion\Perflib\CurrentLanguage' -Name Counter).Counter
    $LocalById = @{}
    for ($Index = 0; $Index -lt $Local.Length - 1; $Index += 2) { $LocalById[$Local[$Index]] = $Local[$Index + 1] }
    for ($Index = 0; $Index -lt $English.Length - 1; $Index += 2) {
        if ($LocalById.ContainsKey($English[$Index])) { $CounterNames[$English[$Index + 1]] = $LocalById[$English[$Index]] }
    }
} catch { }
function Read-Counters([string[]]$Paths) {
    $Samples = @()
    foreach ($CounterPath in $Paths) {
        $Localized = [regex]::Replace($CounterPath, '\\([^\\(]+)(?=\(|\\|$)', {
            param($Match)
            $Name = $Match.Groups[1].Value
            if ($CounterNames.ContainsKey($Name)) { return '\' + $CounterNames[$Name] }
            return $Match.Value
        })
        try {
            foreach ($Sample in (Get-Counter -Counter $Localized -MaxSamples 1 -ErrorAction Stop).CounterSamples) {
                # Preserve invariant column matching, without host names.
                $Suffix = if ($Sample.InstanceName) { '(' + $Sample.InstanceName + ')' } else { '' }
                $Invariant = $CounterPath -replace '\([^)]*\)', $Suffix
                $Samples += [pscustomobject]@{ Path=$Invariant; InstanceName=$Sample.InstanceName; CookedValue=$Sample.CookedValue }
            }
        } catch { }
    }
    return $Samples
}
function Counter-Value($Samples, [string]$Pattern) {
    $Values = @($Samples | Where-Object { $_.Path -like $Pattern } | ForEach-Object { $_.CookedValue })
    if ($Values.Count -eq 0) { return 'indisponivel' }
    return ($Values | Measure-Object -Sum).Sum
}
$Timer = [Diagnostics.Stopwatch]::StartNew()
$NextSample = 0.0
$PreviousAgentCpu = $null
$PreviousAt = $null
$PreviousNetwork = $null
$Logical = [Environment]::ProcessorCount
while ($Timer.Elapsed.TotalSeconds -lt $DuracaoSegundos) {
    $WaitMs = [int](1000 * ($NextSample - $Timer.Elapsed.TotalSeconds))
    if ($WaitMs -gt 0) { Start-Sleep -Milliseconds $WaitMs }
    if ($Timer.Elapsed.TotalSeconds -ge $DuracaoSegundos) { break }
    $At = $Timer.Elapsed.TotalSeconds
    $MonotonicAt = [Diagnostics.Stopwatch]::GetTimestamp() / [Diagnostics.Stopwatch]::Frequency
    $Cpu = Read-Counters @('\Processor(*)\% Processor Time', '\Processor Information(_Total)\Processor Frequency')
    # Nomes de contador variam com o idioma do Windows (em portugues: '% tempo de processador'); a classe CIM nao varia.
    $CimTotal = $null; $CimCores = @{}
    try {
        foreach ($Row in @(Get-CimInstance Win32_PerfFormattedData_PerfOS_Processor -ErrorAction Stop)) {
            if ($Row.Name -eq '_Total') { $CimTotal = [math]::Round([double]$Row.PercentProcessorTime, 3) }
            elseif ($Row.Name -match '^\d+$') { $CimCores[$Row.Name] = [math]::Round([double]$Row.PercentProcessorTime, 3) }
        }
    } catch { }
    $Memory = Read-Counters @('\Memory\Available Bytes', '\Memory\Committed Bytes')
    $Cores = $CimCores
    foreach ($Sample in $Cpu) {
        if ($Sample.InstanceName -match '^\d+$' -and $Sample.Path -like '*% processor time') {
            $Cores[$Sample.InstanceName] = [math]::Round($Sample.CookedValue,3)
        }
    }
    $Temperature = 'indisponivel'
    try {
        $Sensors = @(Get-CimInstance -Namespace root/wmi -ClassName MSAcpi_ThermalZoneTemperature -ErrorAction Stop)
        if ($Sensors.Count -gt 0) { $Temperature = ($Sensors | ForEach-Object { $_.CurrentTemperature / 10 - 273.15 }) -join ';' }
    } catch { }
    $Gpu = 'indisponivel'
    $Nvidia = Get-Command nvidia-smi -ErrorAction SilentlyContinue
    if ($Nvidia) {
        try {
            $Lines = @(& $Nvidia.Source '--query-gpu=utilization.gpu,memory.used,memory.total,utilization.encoder' '--format=csv,noheader,nounits' 2>$null)
            if ($LASTEXITCODE -eq 0) { $Gpu = $Lines -join ';' }
        } catch { }
    }
    $Rx = $Tx = 'indisponivel'
    try {
        # Sum only counters: no NIC names or addresses in output.
        $Net = @(Get-NetAdapterStatistics -ErrorAction Stop)
        $CurrentNetwork = @([double](($Net | Measure-Object ReceivedBytes -Sum).Sum), [double](($Net | Measure-Object SentBytes -Sum).Sum))
        if ($null -ne $PreviousNetwork -and $null -ne $PreviousAt -and $At -gt $PreviousAt) {
            $Rx = [math]::Max(0, ($CurrentNetwork[0] - $PreviousNetwork[0]) / ($At - $PreviousAt))
            $Tx = [math]::Max(0, ($CurrentNetwork[1] - $PreviousNetwork[1]) / ($At - $PreviousAt))
        }
        $PreviousNetwork = $CurrentNetwork
    } catch { }
    if ($Rx -eq 'indisponivel') {
        try {
            # Sem Get-NetAdapterStatistics (pede administrador): soma dos adaptadores pela classe CIM. Pode contar adaptadores virtuais.
            $NicRows = @(Get-CimInstance Win32_PerfFormattedData_Tcpip_NetworkInterface -ErrorAction Stop)
            $Rx = [double](($NicRows | Measure-Object BytesReceivedPersec -Sum).Sum)
            $Tx = [double](($NicRows | Measure-Object BytesSentPersec -Sum).Sum)
        } catch { }
    }
    $AgentCpu = $AgentRam = 'indisponivel'
    if ($AgentProcessId -gt 0) {
        try {
            $Agent = Get-Process -Id $AgentProcessId -ErrorAction Stop
            $AgentRam = $Agent.WorkingSet64
            $CurrentCpu = $Agent.TotalProcessorTime.TotalSeconds
            if ($null -ne $PreviousAgentCpu -and $At -gt $PreviousAt) {
                $AgentCpu = [math]::Max(0, 100 * ($CurrentCpu - $PreviousAgentCpu) / ($At - $PreviousAt) / $Logical)
            }
            $PreviousAgentCpu = $CurrentCpu
        } catch { }
    }
    [pscustomobject][ordered]@{
        schema_version = 1
        ts_monotonic_s = $MonotonicAt
        ts_elapsed_s = $At
        intervalo_configurado_s = $IntervaloSegundos
        janela_s = if ($null -ne $PreviousAt) { $At - $PreviousAt } else { $null }
        cenario = $Cenario
        cpu_total_pct_da_maquina = if ($null -ne $CimTotal) { $CimTotal } else { Counter-Value $Cpu '*(_total)\% processor time' }
        cpu_por_nucleo_pct_de_1_nucleo_json = ConvertTo-Json -Compress -InputObject $Cores
        nucleos_logicos_n = $Logical
        frequencia_mhz = Counter-Value $Cpu '*processor frequency'
        memoria_disponivel_bytes = Counter-Value $Memory '*available bytes'
        memoria_comprometida_bytes = Counter-Value $Memory '*committed bytes'
        temperatura_c = $Temperature
        gpu_pct_vram_usada_mib_vram_total_mib_encoder_pct = $Gpu
        rede_rx_bytes_s = $Rx
        rede_tx_bytes_s = $Tx
        agente_cpu_pct_da_maquina = $AgentCpu
        agente_ram_bytes = $AgentRam
    } | Export-Csv -LiteralPath $Saida -NoTypeInformation -Encoding UTF8 -Append
    $PreviousAt = $At
    $NextSample += $IntervaloSegundos
}
