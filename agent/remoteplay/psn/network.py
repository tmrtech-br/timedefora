"""Caminhos UDP por sessão; nenhuma alteração de rota ou de firewall."""
import asyncio
import ipaddress
import json
import logging
import os
import socket
import subprocess
import sys
from contextlib import AsyncExitStack, asynccontextmanager

from ..remote.stun import StunClient, classify_nat

log = logging.getLogger('consoleagent.psn_network')
_SHARED = ipaddress.IPv4Network('100.64.0.0/10')


def interface_addresses():
    import psutil
    stats = psutil.net_if_stats()
    addresses = []
    for name, entries in psutil.net_if_addrs().items():
        if name not in stats or not stats[name].isup:
            continue
        for entry in entries:
            if entry.family != socket.AF_INET:
                continue
            address = ipaddress.IPv4Address(entry.address)
            if not (address.is_loopback or address.is_link_local or address.is_unspecified or address.is_multicast):
                addresses.append(str(address))
    return tuple(dict.fromkeys(addresses))[:16]


@asynccontextmanager
async def open_networks(*, local_address=None):
    """Prova em paralelo limitado; conserva sockets, ordem estável e limpeza no cancelamento."""
    try:
        addresses = (local_address,) if local_address else interface_addresses()
    except (OSError, ValueError):
        addresses = ()
    addresses = addresses or ('0.0.0.0',)
    async with AsyncExitStack() as stack:
        limit = asyncio.Semaphore(4)

        async def probe(address):
            async with limit:
                try:
                    udp = await stack.enter_async_context(StunClient(local_address=address))
                    mappings = await udp.probe_many()
                    udp.nat_kind = classify_nat(mappings)
                    udp.shared_address = (ipaddress.IPv4Address(address) in _SHARED
                                          or any(ipaddress.IPv4Address(m.address) in _SHARED for m in mappings))
                    return udp, mappings
                except (OSError, ValueError, TimeoutError):
                    return None

        # TaskGroup espera o cancelamento dos filhos antes de fechar os sockets.
        async with asyncio.TaskGroup() as group:
            tasks = [group.create_task(probe(address)) for address in addresses]
        paths = [task.result() for task in tasks if task.result() is not None]
        paths.sort(key=lambda path: (path[0].nat_kind == 'symmetric', path[0].shared_address,
                                    path[0].nat_kind != 'stable'))
        if not paths:
            from .negotiation import NegotiationError
            raise NegotiationError('client_offer',
                                   'Nenhuma rede respondeu ao STUN. Verifique UDP e firewall no perfil ativo.',
                                   reason='stun_timeout')
        log.info('PSN UDP: redes=%d estaveis=%d simetricas=%d inconclusivas=%d.', len(paths),
                 sum(p[0].nat_kind == 'stable' for p in paths),
                 sum(p[0].nat_kind == 'symmetric' for p in paths),
                 sum(p[0].nat_kind == 'unknown' for p in paths))
        yield paths


# Só consultas. Não inclui nomes de adaptadores, caminhos ou endereços na saída.
_FIREWALL_QUERY = r"""
$ErrorActionPreference = 'Stop'
$exe = $env:LOCAPLAY_FIREWALL_EXE
$connections = @(Get-NetConnectionProfile)
$apps = @(Get-NetFirewallApplicationFilter -PolicyStore ActiveStore -All | Where-Object {
    $_.Program -eq $exe -or $_.Program -eq 'Any'
})
$ports = @(Get-NetFirewallPortFilter -PolicyStore ActiveStore -All | Where-Object {
    "$($_.Protocol)" -in @('UDP', '17', 'Any', '256')
})
$udpNames = @{}
foreach ($port in $ports) { $udpNames[$port.InstanceID] = $true }
$names = @($apps | Where-Object { $udpNames.ContainsKey($_.InstanceID) } | Select-Object -ExpandProperty InstanceID -Unique)
$rules = @()
if ($names.Count) {
    $rules = @(Get-NetFirewallRule -PolicyStore ActiveStore -Name $names | Where-Object {
        "$($_.Enabled)" -eq 'True' -and "$($_.Direction)" -eq 'Inbound'
    })
}
$profiles = @(Get-NetFirewallProfile -PolicyStore ActiveStore)
$results = @()
foreach ($category in @($connections.NetworkCategory | Select-Object -Unique)) {
    $profile = if ("$category" -eq 'DomainAuthenticated') { 'Domain' } else { "$category" }
    if ($profile -notin @('Private', 'Public', 'Domain')) { continue }
    $settings = $profiles | Where-Object { $_.Name -eq $profile }
    $allow = 0; $block = 0
    foreach ($rule in $rules) {
        if ("$($rule.Profile)" -ne 'Any' -and "$($rule.Profile)" -notmatch $profile) { continue }
        if ("$($rule.Action)" -eq 'Block') { $block++ } else { $allow++ }
    }
    $results += @{ profile=$profile; enabled=[bool]$settings.Enabled; allow=$allow; block=$block }
}
ConvertTo-Json -InputObject @($results) -Compress
"""


@asynccontextmanager
async def monitor_firewall(progress):
    """Uma consulta por sessão, paralela à conexão; mídia reutiliza o diagnóstico."""
    async def report():
        diagnostic = await asyncio.to_thread(firewall_diagnostic)
        log.info('%s', diagnostic)
        progress('network_firewall', diagnostic)

    task = asyncio.create_task(report())
    try:
        yield task
    finally:
        # Cancelar o await não espera a thread; subprocess.run encerra o filho no timeout.
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


def firewall_diagnostic():
    """Indício, não garantia: filtros de porta/endereço/serviço podem restringir regras."""
    if sys.platform != 'win32':
        return 'Firewall Windows: verificação indisponível nesta plataforma.'
    try:
        env = dict(os.environ, LOCAPLAY_FIREWALL_EXE=sys.executable)
        result = subprocess.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-Command', _FIREWALL_QUERY],
                                capture_output=True, text=True, timeout=6, env=env,
                                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0), check=True)
        rows = json.loads(result.stdout)
        if not isinstance(rows, list) or not rows:
            raise ValueError('perfil indisponível')
        messages = []
        for row in rows:
            profile = row['profile']
            if profile not in ('Private', 'Public', 'Domain'):
                raise ValueError('perfil inválido')
            state = ('desativado' if row['enabled'] is False else
                     'possível bloqueio UDP aplicável ao executável' if row['block'] > 0 else
                     'regra UDP potencialmente aplicável; conferir restrições' if row['allow'] > 0 else
                     'sem regra UDP de entrada encontrada para o executável')
            messages.append(f'{profile}: {state}')
        return 'Firewall Windows (somente leitura): ' + '; '.join(messages) + '.'
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError):
        return 'Firewall Windows: não foi possível verificar o perfil ativo; confira Private/Public para o executável do agente.'
