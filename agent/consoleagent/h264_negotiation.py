"""H.264 L4.0 opt-in por conexão para aiortc 1.17.0, sem alterar globais.

RFC 6184 §8.2.2: perfil/packetization simétricos; níveis assimétricos somente
quando ambos sinalizam level-asymmetry-allowed=1. Nunca reescreve SPS.
"""
import copy
import logging
from dataclasses import dataclass
from types import FunctionType, MethodType

import aiortc
from aiortc import RTCRtpSender
from aiortc.rtcrtpparameters import RTCRtpCodecCapability
from aiortc.sdp import H264Profile, SessionDescription, parse_h264_profile_level_id


def level_compatible(level, params, required_level):
    """Critério N8 de nível ofertado ou assimetria explicitamente permitida."""
    return level.value >= required_level or str(params.get('level-asymmetry-allowed', '0')) == '1'


@dataclass(frozen=True)
class MobileCapability:
    codec: object
    profile: str
    level: int
    width: int
    fps: int
    max_kbps: int


def select_mobile_capability(offer_sdp, *, width, fps):
    """F1.4: melhor alvo implementado dentro do nível ofertado, sem promoção por asym.

    Só limitações adicionais de fmtp são aceitas: max-fs/max-mbps não autorizam
    exceder Annex A. High > Main > Baseline desempata alvos de mesma dimensão/FPS.
    Constrained High exige SPS que os encoders atuais não emitem; nunca anunciá-lo.
    """
    try:
        videos = [m for m in SessionDescription.parse(offer_sdp).media if m.kind == 'video'
                  and m.port != 0 and m.direction in ('recvonly', 'sendrecv')]
    except (ValueError, TypeError, AssertionError):
        return None
    if len(videos) != 1:
        return None
    targets = []
    if width >= 1920:
        targets.append((1920, 30, 8160))
    if fps >= 60:
        targets.append((1280, 60, 3600))
    targets.append((1280, 30, 3600))
    profiles = {H264Profile.PROFILE_HIGH: 'High', H264Profile.PROFILE_MAIN: 'Main',
                H264Profile.PROFILE_CONSTRAINED_BASELINE: 'Baseline',
                H264Profile.PROFILE_BASELINE: 'Baseline'}
    candidates = []
    for offered in videos[0].rtp.codecs:
        if offered.mimeType.lower() != 'video/h264' or offered.clockRate != 90000:
            continue
        params = offered.parameters
        try:
            profile, level = parse_h264_profile_level_id(params.get('profile-level-id', '42e01f'))
        except (ValueError, TypeError):
            continue
        if profile == H264Profile.PROFILE_CONSTRAINED_HIGH:
            logging.getLogger(__name__).info(
                'event=h264.mobile_capacity descarte=constrained_high_sps_indisponivel')
            continue
        if profile not in profiles:
            logging.getLogger(__name__).debug('event=h264.mobile_capacity descarte=perfil_nao_suportado')
            continue
        if str(params.get('packetization-mode', '0')) != '1':
            continue
        for rank, (target_width, target_fps, mbs) in enumerate(targets):
            # Níveis efetivamente usados pelo encoder. Não libera 1080p60/F3.2.
            for selected_level, max_fs, max_mbps, max_kbps in (
                    (31, 3600, 108000, 14000), (32, 5120, 216000, 20000),
                    (40, 8192, 245760, 20000)):
                if selected_level > level.value or mbs > max_fs or mbs * target_fps > max_mbps:
                    continue
                if not _allows_size(params, mbs, target_fps):
                    continue
                try:
                    max_kbps = min(max_kbps, int(params.get('max-br', max_kbps)))
                except (ValueError, TypeError):
                    continue
                if max_kbps <= 0:
                    continue
                codec = copy.deepcopy(offered)
                codec.parameters = {'profile-level-id': params.get('profile-level-id', '42e01f')[:4]
                                    + format(selected_level, '02x'), 'packetization-mode': '1',
                                    'level-asymmetry-allowed': int(str(params.get('level-asymmetry-allowed', '0')) == '1')}
                name = profiles[profile]
                choice = MobileCapability(codec, name, selected_level, target_width, target_fps, max_kbps)
                candidates.append(((rank, ('High', 'Main', 'Baseline').index(name)), choice))
                break
    return min(candidates, key=lambda c: c[0])[1] if candidates else None


def enable_mobile_for_connection(pc, offer_sdp, *, width, fps):
    """Retorna seleção ou None sem alterar peer/globais quando indisponível."""
    original = getattr(pc.setRemoteDescription, '__func__', None)
    transceivers = [t for t in pc.getTransceivers() if t.kind == 'video']
    if (aiortc.__version__ != '1.17.0' or original is None or len(transceivers) != 1
            or 'find_common_codecs' not in original.__code__.co_names
            or not hasattr(transceivers[0], '_preferred_codecs')):
        return None
    choice = select_mobile_capability(offer_sdp, width=width, fps=fps)
    if choice is None:
        return None
    codec = choice.codec
    from aiortc.codecs import CODECS
    template = next((c for c in CODECS['video'] if c.mimeType.lower() == 'video/h264'), None)
    if template is None:
        return None
    codec.rtcpFeedback = [f for f in copy.deepcopy(template.rtcpFeedback) if f in codec.rtcpFeedback]
    common = original.__globals__['find_common_codecs']

    def common_for_connection(local, remote):
        if any(c.mimeType.lower().startswith('video/') for c in local):
            return common([codec], [c for c in remote if c.payloadType == codec.payloadType])
        return common(local, remote)

    scoped = FunctionType(original.__code__, dict(original.__globals__, find_common_codecs=common_for_connection),
                          original.__name__, original.__defaults__, original.__closure__)
    pc.setRemoteDescription = MethodType(scoped, pc)
    transceivers[0]._preferred_codecs = [RTCRtpCodecCapability(mimeType=codec.mimeType,
        clockRate=codec.clockRate, parameters=copy.deepcopy(codec.parameters))]
    return choice


def enable_quality_for_connection(pc, offer_sdp, *, profile='main', width=1920, fps=30):
    """#358: perfil exato, L4.0 e packetization 1; sem alterar CODECS globais.

    Não equipara Constrained High (640c) a High (6400). Uma oferta sem o
    perfil solicitado retorna uma causa sem mutar o peer; o chamador usa o padrão.
    """
    expected = {'main': H264Profile.PROFILE_MAIN, 'high': H264Profile.PROFILE_HIGH,
                'baseline': H264Profile.PROFILE_CONSTRAINED_BASELINE}.get(profile)
    original = getattr(pc.setRemoteDescription, '__func__', None)
    transceivers = [t for t in pc.getTransceivers() if t.kind == 'video']
    if (aiortc.__version__ != '1.17.0' or original is None or len(transceivers) != 1
            or 'find_common_codecs' not in original.__code__.co_names
            or not hasattr(transceivers[0], '_preferred_codecs')):
        return 'negociacao_indisponivel'
    if expected is None or (width,fps) not in ((1280,30),(1280,60),(1920,30)):
        return 'qualidade_nao_suportada'
    videos = [m for m in SessionDescription.parse(offer_sdp).media if m.kind == 'video'
              and m.port != 0 and m.direction in ('recvonly','sendrecv')]
    if len(videos) != 1:
        return 'oferta_video_invalida'
    h264 = [c for c in videos[0].rtp.codecs
            if c.mimeType.lower() == 'video/h264' and c.clockRate == 90000]
    if not h264:
        return 'oferta_codec_incompativel'
    if not any(str(c.parameters.get('packetization-mode', '0')) == '1' for c in h264):
        return 'oferta_packetization_incompativel'
    mbs = 8160 if width == 1920 else 3600
    for offered in videos[0].rtp.codecs:
        if offered.mimeType.lower() != 'video/h264' or offered.clockRate != 90000:
            continue
        params = offered.parameters
        try:
            actual, level = parse_h264_profile_level_id(params.get('profile-level-id',''))
        except (TypeError,ValueError):
            continue
        if (actual != expected or str(params.get('packetization-mode','0')) != '1'
                or not _allows_size(params,mbs,fps)
                or not level_compatible(level, params, 40)):
            continue
        codec = copy.deepcopy(offered)
        codec.parameters = {'profile-level-id': params['profile-level-id'][:4]+'28',
                            'packetization-mode': '1',
                            'level-asymmetry-allowed': int(str(params.get('level-asymmetry-allowed','0')) == '1')}
        from aiortc.codecs import CODECS
        template = next(c for c in CODECS['video'] if c.mimeType.lower() == 'video/h264')
        codec.rtcpFeedback = [f for f in copy.deepcopy(template.rtcpFeedback) if f in offered.rtcpFeedback]
        common = original.__globals__['find_common_codecs']
        def common_for_connection(local,remote):
            if any(c.mimeType.lower().startswith('video/') for c in local):
                return common([codec],[c for c in remote if c.payloadType == codec.payloadType])
            return common(local,remote)
        scope = dict(original.__globals__,find_common_codecs=common_for_connection)
        scoped = FunctionType(original.__code__,scope,original.__name__,original.__defaults__,original.__closure__)
        pc.setRemoteDescription = MethodType(scoped,pc)
        transceivers[0]._preferred_codecs = [RTCRtpCodecCapability(mimeType=codec.mimeType,
            clockRate=codec.clockRate,parameters=copy.deepcopy(codec.parameters))]
        return None
    return 'oferta_qualidade_incompativel'


def _allows_size(params, macroblocks, rate):
    try:
        return (int(params.get('max-fs', macroblocks)) >= macroblocks
                and int(params.get('max-mbps', macroblocks * rate)) >= macroblocks * rate)
    except (TypeError, ValueError):
        return False


def enable_main_for_connection(pc, offer_sdp, *, allow_baseline=False, max_level=40,
                               allow_packetization0=False):
    """Retorna causa de fallback ou None; chamar antes de setRemoteDescription.

    O aiortc consulta CODECS globais na negociação e rejeita capacidades extras
    em setCodecPreferences. Vinculamos uma cópia da função à instância, com um
    resolvedor local; a rotina de SDP/DTLS/RTP da biblioteca permanece intacta.
    allow_baseline inclui Baseline/Constrained Baseline e protege o fallback 3.1.
    max_level=31 impede promoção a 1080p no fallback do experimento.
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
        if (max_level >= 40 and (profile == H264Profile.PROFILE_MAIN or (allow_baseline and profile in (H264Profile.PROFILE_BASELINE, H264Profile.PROFILE_CONSTRAINED_BASELINE)))
                and str(params.get('packetization-mode', '0')) == '1'
                and (not allow_baseline or _allows_size(params, 8160, 30))
                and level_compatible(level, params, 40)):
            selected = codec
            break
    selected_level = 40
    if selected is None and allow_baseline:
        selected_level = 31
        for candidate in videos[0].rtp.codecs:
            if candidate.mimeType.lower() != 'video/h264' or candidate.clockRate != 90000:
                continue
            params = candidate.parameters
            try:
                profile, level = parse_h264_profile_level_id(params.get('profile-level-id', '42e01f'))
            except (ValueError, TypeError):
                continue
            if (profile in (H264Profile.PROFILE_MAIN, H264Profile.PROFILE_BASELINE,
                            H264Profile.PROFILE_CONSTRAINED_BASELINE)
                    and str(params.get('packetization-mode', '0')) in (('0', '1') if allow_packetization0 else ('1',))
                    and _allows_size(params, 3600, 30)
                    and (level.value >= 31 or str(params.get('level-asymmetry-allowed', '0')) == '1')):
                selected = candidate
                break
    if selected is None and not allow_baseline:
        return 'oferta_main_incompativel'
    codec = None
    if selected is not None:
        codec = copy.deepcopy(selected)
        profile_id = selected.parameters.get('profile-level-id', '42e01f')[:4] if allow_baseline else '4d40'
        codec.parameters = {'profile-level-id': profile_id + ('28' if selected_level == 40 else '1f'),
                            'packetization-mode': str(selected.parameters.get('packetization-mode', '0')) if allow_packetization0 else '1',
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
            if allow_baseline and c.mimeType.lower() == 'video/h264':
                try:
                    _, remote_level = parse_h264_profile_level_id(c.parameters.get('profile-level-id', '42e01f'))
                except (ValueError, TypeError):
                    continue
                is_selected = selected is not None and c.payloadType == selected.payloadType
                if selected is not None and not is_selected:
                    continue
                if not is_selected and (not _allows_size(c.parameters, 3600, 30)
                        or (remote_level.value < 31 and str(c.parameters.get('level-asymmetry-allowed', '0')) != '1')):
                    continue
            if c.mimeType.lower() == 'video/h264':
                try:
                    is_main = parse_h264_profile_level_id(c.parameters.get('profile-level-id', ''))[0] == H264Profile.PROFILE_MAIN
                except (ValueError, TypeError):
                    is_main = False
                if is_main and (selected is None or c.payloadType != selected.payloadType):
                    continue
            safe.append(c)
        candidates = list(local)
        if allow_baseline and any(c.mimeType.lower().startswith('video/') for c in candidates):
            candidates = [c for c in candidates if c.mimeType.lower() == 'video/h264']
        return common(([codec] if codec is not None else []) + candidates, safe)

    scope = dict(original.__globals__, find_common_codecs=common_for_connection)
    scoped = FunctionType(original.__code__, scope, original.__name__, original.__defaults__, original.__closure__)
    pc.setRemoteDescription = MethodType(scoped, pc)
    transceiver = transceivers[0]
    preferences = transceiver._preferred_codecs or RTCRtpSender.getCapabilities('video').codecs
    if codec is not None:
        transceiver._preferred_codecs = [RTCRtpCodecCapability(mimeType=codec.mimeType,
            clockRate=codec.clockRate, parameters=copy.deepcopy(codec.parameters))] + list(preferences)
    return None if selected is not None and selected_level == 40 else 'oferta_main_incompativel'
