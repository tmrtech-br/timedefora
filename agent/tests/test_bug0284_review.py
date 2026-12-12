"""Ressalvas da revisão independente do card #284."""
import asyncio
import threading

import pytest


def test_firewall_uses_bulk_filtered_queries():
    from remoteplay.psn.network import _FIREWALL_QUERY
    assert _FIREWALL_QUERY.count('Get-NetFirewallApplicationFilter') == 1
    assert _FIREWALL_QUERY.count('Get-NetFirewallPortFilter') == 1
    assert 'Get-NetFirewallRule -PolicyStore ActiveStore -Name $names' in _FIREWALL_QUERY
    assert "'UDP', '17', 'Any', '256'" in _FIREWALL_QUERY
    assert '$rule | Get-NetFirewall' not in _FIREWALL_QUERY


@pytest.mark.asyncio
async def test_firewall_session_monitor_does_not_block_or_repeat(monkeypatch):
    from remoteplay.psn import network
    entered, release = threading.Event(), threading.Event()
    calls, reports = [], []
    def query():
        calls.append('query')
        entered.set()
        release.wait(1)
        return 'Firewall diagnóstico sintético.'
    monkeypatch.setattr(network, 'firewall_diagnostic', query)
    try:
        async with network.monitor_firewall(lambda *args: reports.append(args)):
            # Controle e mídia avançam sem esperar a consulta.
            async with asyncio.timeout(.3):
                while not entered.is_set():
                    await asyncio.sleep(.001)
            assert calls == ['query'] and reports == []
            release.set()
            async with asyncio.timeout(.3):
                while not reports:
                    await asyncio.sleep(.001)
            await asyncio.sleep(0)
            assert len(reports) == 1 and calls == ['query']
    finally:
        release.set()


@pytest.mark.asyncio
async def test_firewall_monitor_cancel_never_waits_for_query_or_reports_late(monkeypatch):
    from remoteplay.psn import network
    entered, release = threading.Event(), threading.Event()
    reports = []
    def query():
        entered.set()
        release.wait(1)
        return 'não publicar após fim da sessão'
    monkeypatch.setattr(network, 'firewall_diagnostic', query)
    try:
        async with asyncio.timeout(.3):
            async with network.monitor_firewall(lambda *args: reports.append(args)):
                while not entered.is_set():
                    await asyncio.sleep(.001)
        assert reports == []
        release.set()
        await asyncio.sleep(.01)
        assert reports == []
    finally:
        release.set()
