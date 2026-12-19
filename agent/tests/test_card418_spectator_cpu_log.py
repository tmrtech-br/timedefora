"""Card 418: a recusa por CPU precisa registrar o valor medido (ou a falta de amostra)."""
import logging

import pytest

from consoleagent.spectators import SpectatorHub, SyntheticSource

OFFER = {'type': 'offer', 'sdp': 'm=video 9 UDP/TLS/RTP/SAVPF 96\r\na=recvonly\r\n'}


async def refused(hub):
    with pytest.raises(PermissionError):
        await hub.answer(('c', 's', 1, 'grant'), OFFER, SyntheticSource(), lambda: True)


@pytest.mark.asyncio
@pytest.mark.parametrize('reading,expected', [(88.04, 'cpu_pct=88.0'), (None, 'cpu_pct=sem_amostra')])
async def test_refused_admission_records_cpu_reading(caplog, reading, expected):
    hub = SpectatorHub(cpu=lambda: reading)
    with caplog.at_level(logging.WARNING, logger='consoleagent.spectators'):
        await refused(hub)
    assert 'etapa=admissao cpu_ok=False' in caplog.text
    assert expected in caplog.text


def test_refused_renew_records_cpu_reading(caplog):
    hub = SpectatorHub(cpu=lambda: 88.04)
    with caplog.at_level(logging.WARNING, logger='consoleagent.spectators'):
        with pytest.raises(PermissionError):
            hub.renew(('c', 's', 1, 'grant'), 2)
    assert 'motivo=peer_ausente cpu_pct=88.0' in caplog.text
