"""Main L4.0 opt-in por conexão para aiortc 1.17.0, sem alterar globais.

RFC 6184 §8.2.2: perfil/packetization simétricos; níveis assimétricos somente
quando ambos sinalizam level-asymmetry-allowed=1. Nunca reescreve SPS.
"""
import copy
from types import FunctionType, MethodType

import aiortc
from aiortc import RTCRtpSender
from aiortc.rtcrtpparameters import RTCRtpCodecCapability
from aiortc.sdp import H264Profile, SessionDescription, parse_h264_profile_level_id


def enable_main_for_connection(pc, offer_sdp):
    """Retorna causa de fallback ou None; chamar antes de setRemoteDescription.

    O aiortc consulta CODECS globais na negociação e rejeita capacidades extras
    em setCodecPreferences. Vinculamos uma cópia da função à instância, com um
    resolvedor local; a rotina de SDP/DTLS/RTP da biblioteca permanece intacta.
    Acesso privado é restrito à versão auditada e falha fechado nas demais.
    """
    original = getattr(pc.setRemoteDescription, '__func__', None)
    transceivers = [t for t in pc.getTransceivers() if t.kind == 'video']
    if (aiortc.__version__ != '1.17.0' or original is None or len(transceivers) != 1
            or 'find_common_codecs' not in original.__code__.co_names
            or not hasattr(transceivers[0], '_preferred_codecs')):
        return 'negociacao_indisponivel'
    description = SessionDescription.parse(offer_sdp)
    videos = [m for m in description.media if m.kind == 'video' and m.port != 0
              and m.direction in ('recvonly', 'sendrecv')]
    if len(videos) != 1:
        return 'oferta_main_incompativel'
    selected = None
    for codec in videos[0].rtp.codecs:
        if codec.mimeType.lower() != 'video/h264' or codec.clockRate != 90000:
            continue
        params = codec.parameters
        try:
            profile, level = parse_h264_profile_level_id(params.get('profile-level-id', ''))
        except (ValueError, TypeError):
            continue
        if (profile == H264Profile.PROFILE_MAIN
                and str(params.get('packetization-mode', '0')) == '1'
                and (level.value >= 40 or str(params.get('level-asymmetry-allowed', '0')) == '1')):
            selected = codec
            break
    if selected is None:
        return 'oferta_main_incompativel'
    codec = copy.deepcopy(selected)
    codec.parameters = {'profile-level-id': '4d4028', 'packetization-mode': '1',
                        'level-asymmetry-allowed': int(str(selected.parameters.get('level-asymmetry-allowed', '0')) == '1')}
    # Somente feedback realmente implementado pelo sender e oferecido pelo cliente.
    from aiortc.codecs import CODECS
    template = next(c for c in CODECS['video'] if c.mimeType.lower() == 'video/h264')
    codec.rtcpFeedback = copy.deepcopy(template.rtcpFeedback)
    common = original.__globals__['find_common_codecs']

    def common_for_connection(local, remote):
        # Não aceitar outro PT Main com nível insuficiente: o matcher original
        # compara perfil, mas ignora nível. Mantém os codecs normais como fallback.
        safe = []
        for c in remote:
            if c.mimeType.lower() == 'video/h264':
                try:
                    is_main = parse_h264_profile_level_id(c.parameters.get('profile-level-id', ''))[0] == H264Profile.PROFILE_MAIN
                except (ValueError, TypeError):
                    is_main = False
                if is_main and c.payloadType != selected.payloadType:
                    continue
            safe.append(c)
        return common([codec] + list(local), safe)

    scope = dict(original.__globals__, find_common_codecs=common_for_connection)
    scoped = FunctionType(original.__code__, scope, original.__name__, original.__defaults__, original.__closure__)
    pc.setRemoteDescription = MethodType(scoped, pc)
    transceiver = transceivers[0]
    preferences = transceiver._preferred_codecs or RTCRtpSender.getCapabilities('video').codecs
    transceiver._preferred_codecs = [RTCRtpCodecCapability(mimeType=codec.mimeType,
        clockRate=codec.clockRate, parameters=copy.deepcopy(codec.parameters))] + list(preferences)
    return None
