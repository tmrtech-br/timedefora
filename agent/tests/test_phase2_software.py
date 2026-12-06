"""Testes que também rodam no recorte sem GPU nem passthrough."""
import asyncio

import av
from aiortc import RTCConfiguration, RTCPeerConnection, RTCSessionDescription, RTCRtpSender
from aiortc.rtp import RTCP_PSFB_APP, RtcpPsfbPacket, pack_remb_fci

from consoleagent.config import load
from consoleagent.webrtc import WebRtcHub


def test_configured_preset_is_reported_after_remb_and_reconnection(tmp_path, monkeypatch):
    from consoleagent import webrtc
    summaries = []

    async def collect(metrics, sender, link, family, console_id=None, console_name=None):
        while True:
            await asyncio.sleep(.01)
            if metrics.encode_ms:
                summaries.append(metrics.snapshot(1))

    def frame():
        image = av.VideoFrame(64, 64, 'yuv420p')
        for plane in image.planes:
            plane.update(bytes([128]) * plane.buffer_size)
        return image

    async def run(preset):
        hub = WebRtcHub(audio=False, video_h264_preset=preset)
        hub.ice = []
        for _ in range(2):
            peer = RTCPeerConnection(RTCConfiguration(iceServers=[]))
            try:
                transceiver = peer.addTransceiver('video', direction='recvonly')
                transceiver.receiver._RTCRtpReceiver__remote_bitrate_estimator = None
                transceiver.setCodecPreferences([c for c in RTCRtpSender.getCapabilities('video').codecs
                                                  if c.mimeType.lower() == 'video/h264'])
                received = asyncio.Queue()
                peer.on('track', received.put_nowait)
                await peer.setLocalDescription(await peer.createOffer())
                summary_count = len(summaries)
                reply, _ = await hub.answer('console', 'sessao', {'type': 'offer', 'sdp': peer.localDescription.sdp},
                                            type('Link', (), {'running': True, 'video_frame': staticmethod(frame)})())
                await peer.setRemoteDescription(RTCSessionDescription(**reply))
                track = await asyncio.wait_for(received.get(), 3)
                await asyncio.wait_for(track.recv(), 3)
                sender = hub.peers['console']['pc'].getSenders()[0]
                encoder = sender._RTCRtpSender__encoder
                before = encoder.codec
                await sender._handle_rtcp_packet(RtcpPsfbPacket(fmt=RTCP_PSFB_APP, ssrc=1, media_ssrc=0,
                                                               fci=pack_remb_fci(1_350_000, [sender._ssrc])))
                assert encoder.target_bitrate == 1_350_000
                for _ in range(20):
                    await asyncio.wait_for(track.recv(), 3)
                    context = encoder.codec
                    if context is not None and context.bit_rate == 1_350_000 and any(
                        row['bitrate_alvo_bps'] == 1_350_000 for row in summaries[summary_count:]
                    ):
                        break
                else:
                    raise AssertionError('O encoder não aplicou o REMB.')
                assert context is not before
                after = summaries[summary_count:]
                assert any(row['encoder'] == 'libx264' and row['preset'] == (preset or 'medium')
                           and row['bitrate_alvo_bps'] == 1_350_000 for row in after)
            finally:
                await peer.close()
        await hub.close('console')

    monkeypatch.setattr(webrtc, 'report_video', collect)
    path = tmp_path / 'config.json'
    path.write_text('{"api_url":"http://example.invalid","agent_token":"fake","api_to_agent_token":"fake",'
                    '"video_h264_preset":"veryfast"}', encoding='utf-8')
    cfg = load(path)
    assert cfg.prefer_h264 is False
    asyncio.run(run(cfg.video_h264_preset))
    asyncio.run(run(None))
