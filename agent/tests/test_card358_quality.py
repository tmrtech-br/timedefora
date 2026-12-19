"""#358: contrato opt-in, negociação real offline e atualização de taxa sem IDR."""
import asyncio
import copy
from fractions import Fraction
from types import SimpleNamespace as NS
from unittest.mock import Mock

import av
import pytest
from aiortc import RTCConfiguration, RTCPeerConnection, RTCSessionDescription, RTCRtpSender
from aiortc.sdp import SessionDescription

from consoleagent import video_encoder as ve
from consoleagent.video_quality import QualityExperiment, DirectFloor
from test_h264_main import no_network, main_codec


def test_default_and_disabled_preserve_legacy_encoder():
    assert not QualityExperiment.from_local(None).enabled
    old = ve.encoder_for(main_codec(),6000,hardware='nvenc',ps5_h264=True)
    assert type(old) is ve.PresetH264
    assert not QualityExperiment.from_local({'enabled': False}).enabled


@pytest.mark.parametrize('bad', [True, {'enabled':'true'}, {'enabled':True,'profile':'weird'},
    {'enabled':True,'vbv_seconds':.5}, {'enabled':True,'spatial_aq':'false'},
    {'enabled':True,'max_kbps':100000}, {'enabled':True,'preset':'typo'},
    {'enabled':True,'stabilize_remb':1}, {'enabled':True,'source_resolution':'4k'},
    {'enabled':True,'direct_floor_kbps':9000}, {'enabled':True,'typo':True}])
def test_invalid_local_experiment_is_rejected(bad):
    with pytest.raises(ValueError):
        QualityExperiment.from_local(bad)


def test_nvenc_options(monkeypatch):
    options = QualityExperiment.from_local({'enabled': True})
    encoder = ve.QualityNVENC(8000, options, main_codec())
    c = NS()
    def opened():
        c.applied_options = dict(c.options)
        c.options.clear()
    c.open = Mock(side_effect=opened)
    monkeypatch.setattr(ve.av,'CodecContext',NS(create=Mock(return_value=c)))
    encoder._open_hardware(NS(width=1920,height=1080), 6000000)
    assert c.applied_options['profile']=='main' and c.applied_options['coder']=='cabac'
    assert c.applied_options['preset']=='p5' and c.applied_options['spatial-aq']=='1'
    assert int(c.applied_options['bufsize']) >= 6000000
    assert c.max_b_frames == 0 and c.applied_options['rc-lookahead']=='0'
    assert c.applied_options['level']=='4.0'


@pytest.mark.parametrize('profile,profile_id', [('baseline','42e028'),('main','4d4028'),('high','640028')])
@pytest.mark.parametrize('failure', [av.ArgumentError,av.PermissionError])
def test_nvenc_open_failure_falls_back_only_for_this_encoder(monkeypatch,profile,profile_id,failure):
    from remoteplay.media.encoded_h264 import EncodedH264Buffer
    original=ve.av.CodecContext.create
    calls=[]
    def create(name,mode):
        calls.append(name)
        if name=='h264_nvenc':
            raise failure(22,'NVENC indisponivel ou limite de sessoes')
        assert lease.software.called  # Reserva deve anteceder a abertura software.
        return original(name,mode)
    monkeypatch.setattr(ve.av,'CodecContext',NS(create=create))
    q=QualityExperiment(enabled=True,profile=profile)
    encoder=ve.QualityNVENC(8000,q,main_codec(profile_id))
    other=ve.QualityNVENC(8000,q,main_codec(profile_id))
    lease=NS(software=Mock())
    encoder.resource_lease=lease
    encoded=[]
    for i in range(3):
        frame=av.VideoFrame(1920,1080,'yuv420p')
        for p in frame.planes:
            p.update(bytes([128])*p.buffer_size)
        frame.pts,frame.time_base=i,Fraction(1,30)
        encoded.append(b''.join(b'\x00\x00\x01'+n for n in encoder._encode_frame(frame,False)))
    assert calls.count('h264_nvenc')==1
    assert encoder.hardware is None and encoder.codec.name=='libx264'
    assert other.hardware=='nvenc' and other.codec is None
    lease.software.assert_called_once()
    decoder=original('h264','r')
    frames=[f for data in encoded for f in decoder.decode(av.Packet(data))]
    frames.extend(decoder.decode(None))
    assert len(frames)==3 and (frames[0].width,frames[0].height)==(1920,1080)
    sps=next(n for kind,n in EncodedH264Buffer.nal_units(encoded[0]) if kind==7)
    from aiortc.sdp import parse_h264_profile_level_id
    assert parse_h264_profile_level_id(sps[4:7].hex())==parse_h264_profile_level_id(profile_id)


def test_software_failure_is_not_retried_indefinitely(monkeypatch):
    encoder=ve.QualityNVENC(8000,QualityExperiment(enabled=True),main_codec())
    create=Mock(side_effect=av.ArgumentError(22,'offline'))
    monkeypatch.setattr(ve.av,'CodecContext',NS(create=create))
    frame=av.VideoFrame(1920,1080,'yuv420p')
    with pytest.raises(av.FFmpegError):
        list(encoder._encode_frame(frame,False))
    assert [c.args[0] for c in create.call_args_list]==['h264_nvenc','libx264']


def test_fallback_does_not_bypass_unvalidated_level42(monkeypatch):
    encoder=ve.QualityNVENC(8000,QualityExperiment(enabled=True),main_codec())
    encoder.frame_rate_source=lambda:60
    create=Mock()
    monkeypatch.setattr(ve.av,'CodecContext',NS(create=create))
    with pytest.raises(ve.NVENCLevel42Disabled):
        list(encoder._encode_frame(av.VideoFrame(1920,1080,'yuv420p'),False))
    create.assert_not_called()
    assert encoder.hardware=='nvenc'


def test_fallback_respects_denied_software_budget(monkeypatch):
    encoder=ve.QualityNVENC(8000,QualityExperiment(enabled=True),main_codec())
    encoder.resource_lease=NS(software=Mock(side_effect=RuntimeError('orcamento indisponivel')))
    create=Mock(side_effect=av.ArgumentError(22,'NVENC indisponivel'))
    monkeypatch.setattr(ve.av,'CodecContext',NS(create=create))
    with pytest.raises(RuntimeError,match='orcamento'):
        list(encoder._encode_frame(av.VideoFrame(1920,1080,'yuv420p'),False))
    assert [c.args[0] for c in create.call_args_list]==['h264_nvenc']
    assert encoder.hardware=='nvenc'


def test_remb_reconfigures_rate_without_reset_or_forced_idr(monkeypatch):
    encoder = ve.QualityNVENC(8000,QualityExperiment(enabled=True),main_codec())
    c = NS(width=1920,height=1080,framerate=Fraction(30),bit_rate=6000000)
    encoder.codec=c
    calls=[]
    monkeypatch.setattr(ve.PresetH264,'_encode_frame',lambda self,frame,key: iter(calls.append(key) or []))
    encoder.target_bitrate=4000000
    assert not encoder._needs_reset(NS(width=1920,height=1080),4000000)
    list(encoder._encode_frame(NS(width=1920),False))
    assert c.bit_rate==4000000 and calls==[False]
    assert encoder.encoder_recreations==0
    assert encoder._needs_reset(NS(width=1280,height=720),4000000)


def test_remb_hysteresis_and_minimum_window_prevent_reconfiguration_churn(monkeypatch):
    now=[100.]
    monkeypatch.setattr(ve.time,'monotonic',lambda:now[0])
    encoder=ve.QualityNVENC(10000,QualityExperiment(enabled=True,max_kbps=10000),main_codec())
    encoder.codec=NS(width=1280,height=720,framerate=Fraction(30),bit_rate=6000000)
    encoder._rate_changed_at=100.
    monkeypatch.setattr(ve.PresetH264,'_encode_frame',lambda *a:iter([]))
    for rate in (6400000,5900000,7200000,4800000):
        now[0]+=1
        encoder.target_bitrate=rate
        list(encoder._encode_frame(NS(width=1280),False))
    assert encoder.rate_reconfigurations==0 and encoder.codec.bit_rate==6000000
    now[0]=111.
    list(encoder._encode_frame(NS(width=1280),False))
    assert encoder.codec.bit_rate==4800000 and encoder.rate_reconfigurations==1
    encoder.target_bitrate=500000
    list(encoder._encode_frame(NS(width=1280),False))
    assert encoder.codec.bit_rate==500000 and encoder.rate_reconfigurations==2
    encoder.target_bitrate=6000000
    list(encoder._encode_frame(NS(width=1280),False))
    assert encoder.codec.bit_rate==500000


def test_direct_floor_requires_fresh_zero_loss_and_low_rtt():
    clock=[10.]
    floor=DirectFloor(4000000,now=lambda:clock[0])
    assert floor.value('direto',.004)==0
    floor.report(0)
    assert floor.value('direto',.004)==4000000
    assert floor.value('turn',.004)==0
    assert floor.value('direto',None)==0
    assert floor.value('direto',.100)==0
    floor.damage()
    assert floor.value('direto',.004)==0
    clock[0]+=4
    assert floor.value('direto',.004)==0
    floor.report(0)
    assert floor.value('direto',.004)==4000000
    floor.report(1)
    assert floor.value('direto',.004)==0
    floor.report(0)
    clock[0]+=4
    assert floor.value('direto',.004)==0


def test_cap_tracks_fps_but_respects_explicit_session_ceiling():
    q=QualityExperiment(enabled=True,max_kbps=10000)
    assert q.ceiling(60,1280)==10000
    assert q.ceiling(30,1920)==10000
    assert q.ceiling(30,1280)==6000
    assert QualityExperiment(enabled=True).ceiling(60,1280)>=8000
    e=ve.QualityNVENC(6000,q,main_codec())
    e.target_bitrate=15000000
    assert e.target_bitrate==6000000


@pytest.mark.parametrize('profile,requested,ok',[
    ('4d4028','main',True),('640028','high',True),('640c28','high',False),
    ('4d001f','main',False),('420028','main',False)])
def test_quality_negotiation_is_per_connection_and_profile_safe(profile,requested,ok):
    from consoleagent.h264_negotiation import enable_quality_for_connection
    before=copy.deepcopy(RTCRtpSender.getCapabilities('video'))
    async def run():
        peer=RTCPeerConnection(RTCConfiguration(iceServers=[]))
        local=RTCPeerConnection(RTCConfiguration(iceServers=[]))
        try:
            peer.addTransceiver('video',direction='recvonly')
            offer=SessionDescription.parse((await peer.createOffer()).sdp)
            offer.media[0].rtp.codecs=[main_codec(profile)]
            offer.media[0].fmt=[110]
            local.addTransceiver('video',direction='sendonly')
            cause=enable_quality_for_connection(local,str(offer),profile=requested,width=1920,fps=30)
            assert (cause is None)==ok
            if ok:
                await local.setRemoteDescription(RTCSessionDescription(sdp=str(offer),type='offer'))
                selected=SessionDescription.parse((await local.createAnswer()).sdp).media[0].rtp.codecs[0]
                assert selected.parameters['profile-level-id']==profile
        finally:
            await local.close()
            await peer.close()
    asyncio.run(run())
    assert before==RTCRtpSender.getCapabilities('video')


def test_flag_is_local_per_console_and_validated_on_load(tmp_path):
    import json
    from consoleagent.config import AgentConfig,ConfigError,load
    from consoleagent.video_quality import for_console
    cfg=AgentConfig('offline','synthetic','synthetic',consoles={
        'PS5-local':{'video_quality_experiment':{'enabled':True,'source_resolution':'1080p'}}})
    assert for_console(cfg,'uuid',{'target':{'console_identifier':'PS5-local'}}).enabled
    assert not for_console(cfg,'other',{'offer':{'video_quality_experiment':{'enabled':True}}}).enabled
    path=tmp_path/'config.json'
    path.write_text(json.dumps(dict(api_url='offline',agent_token='synthetic',api_to_agent_token='synthetic',
        consoles={'local':{'video_quality_experiment':{'enabled':True,'preset':'typo'}}})))
    with pytest.raises(ConfigError,match='preset'):
        load(path)


@pytest.mark.parametrize('mode', ['encode','passthrough'])
@pytest.mark.parametrize('limited_first', [False, True])
@pytest.mark.parametrize('lab,ramp', [(False, False), (False, True), (True, False), (True, True)])
def test_hub_1080p_uses_local_nvenc_experiment_and_negotiated_main(monkeypatch,mode,limited_first,lab,ramp):
    from consoleagent.webrtc import WebRtcHub
    from remoteplay.media.encoded_h264 import EncodedH264Buffer
    from consoleagent import perf_diagnostics, h264_negotiation
    quality_patch = Mock(wraps=h264_negotiation.enable_quality_for_connection)
    legacy_patch = Mock(wraps=h264_negotiation.enable_main_for_connection)
    monkeypatch.setattr(h264_negotiation, 'enable_quality_for_connection', quality_patch)
    monkeypatch.setattr(h264_negotiation, 'enable_main_for_connection', legacy_patch)
    async def noop(*args):
        pass
    monkeypatch.setattr(RTCPeerConnection,'_RTCPeerConnection__gather',noop)
    monkeypatch.setattr(RTCPeerConnection,'_RTCPeerConnection__connect',noop)
    monkeypatch.setattr(perf_diagnostics,'start_performance',lambda *a,**kw:None)
    # Unidade verifica integração/encapsulamento; o bitstream NVENC real é medido
    # separadamente na bancada, sem exigir GPU no CI Linux.
    monkeypatch.setattr(ve.QualityNVENC,'_encode_frame',lambda *a:iter([b'\x65\x88']))
    async def run():
        peer=RTCPeerConnection(RTCConfiguration(iceServers=[]))
        hub=WebRtcHub(audio=False, video_h264_passthrough_tolerant_enabled=True,
                      n8_remb_ramp_enabled=ramp)
        q=QualityExperiment(enabled=True,source_resolution='1080p',mode=mode)
        frame=av.VideoFrame(1920,1080,'yuv420p')
        buffer=EncodedH264Buffer()
        link=NS(running=True,video_fps=30,video_max_width=1920,video_frame=lambda:frame,
                video_quality_experiment=q, n8_passthrough_lab_enabled=lab)
        link.encoded_video_track=lambda fallback:buffer.make_track(lambda:None,fallback)
        try:
            peer.addTransceiver('video',direction='recvonly')
            offer=SessionDescription.parse((await peer.createOffer()).sdp)
            offer.media[0].rtp.codecs=[main_codec()]
            offer.media[0].fmt=[110]
            if limited_first:
                limited=main_codec()
                limited.payloadType=109
                limited.parameters['max-fs']=1200
                offer.media[0].rtp.codecs.insert(0,limited)
                offer.media[0].fmt.insert(0,109)
            answer,_=await hub.answer('offline','offline',dict(type='offer',sdp=str(offer),max_kbps=6000),link)
            codec=SessionDescription.parse(answer['sdp']).media[0].rtp.codecs[0]
            assert codec.mimeType.lower() == 'video/h264'
            assert codec.parameters['profile-level-id']=='4d4028'
            # quality_on installs the per-peer SDP patch once, without the legacy wrapper.
            quality_patch.assert_called_once()
            legacy_patch.assert_not_called()
            entry=hub.peers['offline']
            assert quality_patch.call_args.args[0] is entry['pc']
            assert entry['pc'].setRemoteDescription.__func__ is not RTCPeerConnection.setRemoteDescription
            if mode=='encode':
                track=entry['video']
                assert (await track.recv()).width==1920
                sender=next(t.sender for t in entry['pc'].getTransceivers() if t.kind=='video')
                result=await sender._next_encoded_frame(codec,track)
                assert result.payloads
                encoder=sender._RTCRtpSender__encoder.encoder
                assert isinstance(encoder,ve.QualityNVENC) and encoder.hardware=='nvenc'
                assert encoder.max_bitrate==6000000
            else:
                assert entry['video'].n8_remb_enabled is (lab and ramp)
                if lab and ramp:
                    assert entry['video'].session_ceiling_bps == 6_000_000
                assert hasattr(entry['video'],'configure_codec')
                assert entry['video'].fallback  # teto 6 Mbps não comporta origem 1080p/15 Mbps.
        finally:
            await hub.close('offline')
            for entry in hub._closing.get('offline',()):
                await entry['closing_task']
            await peer.close()
    asyncio.run(run())


@pytest.mark.parametrize('quality_enabled', [False, True])
def test_passthrough_two_main_payloads_installs_one_codec_patch(monkeypatch, quality_enabled):
    from consoleagent.webrtc import WebRtcHub
    from consoleagent import h264_negotiation, perf_diagnostics
    from remoteplay.media.encoded_h264 import EncodedH264Buffer

    quality_patch = Mock(wraps=h264_negotiation.enable_quality_for_connection)
    legacy_patch = Mock(wraps=h264_negotiation.enable_main_for_connection)
    monkeypatch.setattr(h264_negotiation, 'enable_quality_for_connection', quality_patch)
    monkeypatch.setattr(h264_negotiation, 'enable_main_for_connection', legacy_patch)
    monkeypatch.setattr(perf_diagnostics, 'start_performance', lambda *a, **kw: None)

    async def noop(*args):
        pass
    monkeypatch.setattr(RTCPeerConnection, '_RTCPeerConnection__gather', noop)
    monkeypatch.setattr(RTCPeerConnection, '_RTCPeerConnection__connect', noop)

    async def run():
        peer = RTCPeerConnection(RTCConfiguration(iceServers=[]))
        hub = WebRtcHub(audio=False, experimental_h264_passthrough=True)
        buffer = EncodedH264Buffer()
        link = NS(running=True, video_fps=30, video_max_width=1280,
                  video_frame=lambda: av.VideoFrame(1280, 720, 'yuv420p'),
                  video_quality_experiment=QualityExperiment(enabled=quality_enabled, mode='passthrough'))
        link.encoded_video_track = lambda fallback: buffer.make_track(lambda: None, fallback)
        try:
            peer.addTransceiver('video', direction='recvonly')
            offer = SessionDescription.parse((await peer.createOffer()).sdp)
            first, second = main_codec(), main_codec()
            second.payloadType = 111
            offer.media[0].rtp.codecs = [first, second]
            offer.media[0].fmt = [110, 111]
            answer, _ = await hub.answer('offline', 'offline',
                dict(type='offer', sdp=str(offer), max_kbps=10000), link)
            media = SessionDescription.parse(answer['sdp']).media[0]
            assert media.port != 0
            assert media.rtp.codecs[0].payloadType in (110, 111)
            assert media.rtp.codecs[0].parameters['profile-level-id'] == '4d4028'
            assert quality_patch.call_count == int(quality_enabled)
            assert legacy_patch.call_count == int(not quality_enabled)
        finally:
            await hub.close('offline')
            for entry in hub._closing.get('offline', ()):
                await entry['closing_task']
            await peer.close()
    asyncio.run(run())


def test_gpu_sampler_reports_only_numbers_and_handles_failure(monkeypatch):
    import subprocess
    from consoleagent.video_quality import sample_gpu
    run=Mock(return_value=NS(returncode=0,stdout='12, 8, 1024\n',stderr=''))
    monkeypatch.setattr(subprocess,'run',run)
    assert sample_gpu()==dict(gpu_pct=12.,nvenc_pct=8.,vram_mib=1024.)
    assert run.call_args.kwargs['timeout']==2
    run.return_value=NS(returncode=1,stdout='SECRET',stderr='SECRET')
    assert sample_gpu() is None


def test_frame_rate_cap_drops_at720p30_and_restores_at60(monkeypatch):
    encoder=ve.QualityNVENC(10000,QualityExperiment(enabled=True,max_kbps=10000),main_codec())
    fps=[60]
    encoder.frame_rate_source=lambda:fps[0]
    monkeypatch.setattr(ve.PresetH264,'_encode_frame',lambda *a:iter([]))
    encoder.target_bitrate=10000000
    list(encoder._encode_frame(NS(width=1280),False))
    assert encoder.max_bitrate==10000000
    fps[0]=30
    list(encoder._encode_frame(NS(width=1280),False))
    assert encoder.max_bitrate==6000000 and encoder.target_bitrate==6000000
    fps[0]=60
    list(encoder._encode_frame(NS(width=1280),False))
    assert encoder.max_bitrate==10000000 and encoder.target_bitrate==10000000
    list(encoder._encode_frame(NS(width=1920),False))
    assert encoder.max_bitrate==10000000


@pytest.mark.parametrize('cap,expected',[(None,15000000),(6000000,6000000)])
def test_passthrough_feedback_respects_experimental_cap_and_preserves_legacy(cap,expected):
    from consoleagent.webrtc import connect_passthrough_feedback
    from aiortc.rtp import RtcpPsfbPacket,RTCP_PSFB_APP,pack_remb_fci
    rates=[]
    handled=[]
    async def original(packet):
        handled.append(packet)
    sender=NS(_ssrc=7,_handle_rtcp_packet=original,_send_keyframe=lambda:None)
    track=NS(fallback=False,apply_bandwidth=rates.append,request_keyframe=lambda:None)
    connect_passthrough_feedback(sender,track,max_bitrate=cap)
    packet=RtcpPsfbPacket(fmt=RTCP_PSFB_APP,ssrc=1,media_ssrc=7,
                          fci=pack_remb_fci(15000000,[7]))
    asyncio.run(sender._handle_rtcp_packet(packet))
    assert rates==[expected] and handled==[packet]
