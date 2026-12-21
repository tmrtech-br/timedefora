"""Rede vista pelo aparelho do jogador: números agregados dos relatórios RTCP que o navegador envia."""
import asyncio
import json
import sys
from pathlib import Path

import pytest
from aiortc import RTCPeerConnection, VideoStreamTrack
from aiortc.rtcrtpparameters import RTCRtpCodecParameters
from aiortc.rtp import (RTCP_PSFB_APP, RTCP_PSFB_PLI, RTCP_RTPFB_NACK, RtcpPsfbPacket, RtcpReceiverInfo,
                        RtcpRrPacket, RtcpRtpfbPacket, RtcpSrPacket, pack_remb_fci)

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from consoleagent.media_telemetry import NetworkTelemetry, VideoTelemetry, observe_sender  # noqa: E402
from consoleagent.webrtc import _require  # noqa: E402

SSRC = 1234


def _rr(lost_total, fraction, jitter_units):
    return RtcpRrPacket(ssrc=1, reports=[RtcpReceiverInfo(
        ssrc=SSRC, fraction_lost=fraction, packets_lost=lost_total, highest_sequence=10, jitter=jitter_units,
        lsr=0, dlsr=0)])


def test_agrega_relatorios_e_zera_a_cada_janela():
    clock = [100.0]
    net = NetworkTelemetry(SSRC, now=lambda: clock[0])
    net.record(_rr(2, 0, 900))
    clock[0] = 101.0
    net.record(_rr(9, 64, 1800))
    net.record(RtcpPsfbPacket(fmt=RTCP_PSFB_PLI, ssrc=1, media_ssrc=SSRC))
    net.record(RtcpRtpfbPacket(fmt=RTCP_RTPFB_NACK, ssrc=1, media_ssrc=SSRC, lost=[5, 6, 7]))
    for rate in (2_000_000, 500_000, 900_000):
        net.record(RtcpPsfbPacket(fmt=RTCP_PSFB_APP, ssrc=1, media_ssrc=0, fci=pack_remb_fci(rate, [SSRC])))
    net.record(RtcpPsfbPacket(fmt=RTCP_PSFB_APP, ssrc=1, media_ssrc=0, fci=pack_remb_fci(1_000, [999])))
    clock[0] = 108.0                       # 7 s sem nenhum relatório
    row = net.snapshot(rtt=0.0123)
    assert row['rede_relatorios'] == 2
    assert row['rede_pacotes_perdidos'] == 9           # total acumulado desde o início da transmissão
    assert row['rede_perda_max_pct'] == 25.0
    assert row['rede_jitter_max_ms'] == 20.0
    assert row['rede_rtt_ms'] == 12.3
    assert (row['pedidos_quadro_chave'], row['reenvios_pedidos'], row['reenvios_pacotes']) == (1, 1, 3)
    assert row['banda_estimada_min_bps'] == 500_000 and row['banda_estimada_ultima_bps'] == 900_000
    assert row['rtcp_silencio_max_s'] == 7.0
    clock[0] = 118.0                       # janela seguinte sem nada: o silêncio continua contando
    row = net.snapshot(rtt=None)
    assert row['rede_relatorios'] == 0 and row['rede_pacotes_perdidos'] == 0 and row['rede_perda_max_pct'] is None
    assert row['pedidos_quadro_chave'] == 0 and row['banda_estimada_min_bps'] is None and row['rede_rtt_ms'] is None
    assert row['rtcp_silencio_max_s'] == 17.0
    net.record(_rr(12, 0, 0))
    assert net.snapshot(rtt=None)['rede_pacotes_perdidos'] == 3
    json.dumps(row)


def test_falha_na_medicao_nao_impede_o_tratamento_original():
    seen = []

    async def run():
        pc = RTCPeerConnection()
        sender = pc.addTrack(VideoStreamTrack())

        async def original(packet):
            seen.append(packet)

        sender._handle_rtcp_packet = original
        assert observe_sender(sender, VideoTelemetry())
        await sender._handle_rtcp_packet(object())        # pacote desconhecido ou inesperado
        await pc.close()

    asyncio.run(run())
    assert len(seen) == 1


def test_relatorios_sem_sender_report_nao_inventam_rtt():
    async def run():
        pc = RTCPeerConnection()
        sender = pc.addTrack(VideoStreamTrack())
        # O handler original exige o codec que seria negociado na conexão.
        sender._RTCRtpSender__codec = RTCRtpCodecParameters(
            mimeType='video/VP8', clockRate=90_000, payloadType=96)
        metrics = VideoTelemetry()
        assert observe_sender(sender, metrics)
        try:
            for _ in range(2):
                packet = _rr(0, 0, 0)
                packet.reports[0].ssrc = sender._ssrc
                await sender._handle_rtcp_packet(packet)
            row = metrics.snapshot(5)
            assert row['rede_relatorios'] == 2
            assert row['rede_rtt_ms'] is None
        finally:
            await pc.close()

    asyncio.run(run())


@pytest.mark.parametrize('atrasar_sr', [False, True], ids=['normal', 'dois-rr-antes-do-sr'])
def test_conexao_real_local_recebe_relatorios_do_navegador(atrasar_sr):
    _require()  # Como o agente, antes do primeiro peer: sem a adaptação DTLS 1.2 (card #341) não conecta.

    async def run():
        a, b = RTCPeerConnection(), RTCPeerConnection()
        sender = a.addTrack(VideoStreamTrack())
        metrics = VideoTelemetry()
        assert observe_sender(sender, metrics)
        if atrasar_sr:
            # Reproduz a ordem válida RR, RR, SR, RR, independentemente dos
            # intervalos aleatórios de RTCP: os dois primeiros RR têm LSR=0.
            receiver = b.addTransceiver('video', direction='recvonly').receiver
            original = receiver._handle_rtcp_packet

            async def receive(packet):
                if isinstance(packet, RtcpSrPacket) and metrics.network.reports < 2:
                    return
                await original(packet)

            receiver._handle_rtcp_packet = receive

        @b.on('track')
        def on_track(track):
            async def consume():
                try:
                    while True:
                        await track.recv()
                except Exception:
                    pass
            asyncio.ensure_future(consume())

        await a.setLocalDescription(await a.createOffer())
        await b.setRemoteDescription(a.localDescription)
        await b.setLocalDescription(await b.createAnswer())
        await a.setRemoteDescription(b.localDescription)
        try:
            for _ in range(60):
                await asyncio.sleep(0.25)
                # RR pode chegar antes do SR (LSR/DLSR ainda zerados).
                # Contar relatórios não garante que o aiortc já mediu o RTT.
                if metrics.network and metrics.network.reports >= 2 and metrics.rtt_source() is not None:
                    break
            return metrics.snapshot(5)
        finally:
            await a.close()
            await b.close()

    row = asyncio.run(run())
    assert row['rede_relatorios'] >= 2
    assert row['rede_pacotes_perdidos'] == 0
    assert row['rede_rtt_ms'] is not None
    assert row['fps_enviado'] > 0
