"""Política pura para seleção experimental de vídeo por conexão (N12).

Os limites de rede são fornecidos pelo chamador; ausência de amostras não
constitui sinal saudável. A aplicação desta política depende de integração
com telemetria e reserva atômica de capacidade no processo do agente.
"""
from dataclasses import dataclass, replace
from typing import Optional


def relay_decision(route, config):
    """Só um par efetivamente selecionado como relay habilita o teto."""
    return config.relay_cap_kbps if config.n12_relay_cap and route == 'turn' else None


@dataclass(frozen=True)
class Sample:
    now: float
    compatible: Optional[bool]
    fps: int
    nvenc_sessions: Optional[int]
    cpu_percent: Optional[float]
    network_bad: Optional[bool]
    nvenc_percent: Optional[float] = None


@dataclass(frozen=True)
class Limits:
    bad_seconds: float = 10.0
    good_seconds: float = 30.0
    cooldown_seconds: float = 60.0
    max_sample_gap: float = 2.0
    cpu_percent: float = 70.0
    nvenc_percent: float = 60.0
    nvenc_30_sessions: int = 4
    nvenc_60_sessions: int = 2


@dataclass(frozen=True)
class State:
    mode: str = 'passthrough'
    bad_since: Optional[float] = None
    good_since: Optional[float] = None
    last_change: Optional[float] = None
    last_sample: Optional[float] = None


def decide(state: State, sample: Sample, limits: Limits = Limits()):
    """Retorna estado e motivo; mudanças exigem dados válidos e sustentados."""
    if sample.fps not in (30, 60):
        raise ValueError('fps deve ser 30 ou 60')
    if state.last_sample is not None and sample.now < state.last_sample:
        raise ValueError('relógio não monotônico')
    if state.last_sample is not None and sample.now - state.last_sample > limits.max_sample_gap:
        state = replace(state, bad_since=None, good_since=None)
    state = replace(state, last_sample=sample.now)
    capacity = limits.nvenc_60_sessions if sample.fps == 60 else limits.nvenc_30_sessions
    nvenc_available = (type(sample.nvenc_sessions) is int
                       and 0 <= sample.nvenc_sessions < capacity
                       and sample.nvenc_percent is not None
                       and 0 <= sample.nvenc_percent < limits.nvenc_percent)
    if sample.compatible is not True:
        cause = 'sps_indisponivel' if sample.compatible is None else 'perfil_incompativel'
        if nvenc_available:
            return replace(state, mode='nvenc', bad_since=None, good_since=None), cause
        if sample.cpu_percent is not None and 0 <= sample.cpu_percent < limits.cpu_percent:
            return replace(state, mode='software', bad_since=None, good_since=None), cause + '_cpu'
        return replace(state, mode='reject', bad_since=None, good_since=None), 'capacidade_host'
    if state.mode not in ('passthrough', 'nvenc'):
        raise ValueError('modo não permite adaptação')
    if sample.network_bad is None:
        return replace(state, bad_since=None, good_since=None), 'rede_desconhecida'
    if sample.network_bad:
        since = state.bad_since if state.bad_since is not None else sample.now
        state = replace(state, bad_since=since, good_since=None)
        if (state.mode == 'passthrough' and nvenc_available
                and sample.now - since >= limits.bad_seconds
                and (state.last_change is None or sample.now - state.last_change >= limits.cooldown_seconds)):
            return replace(state, mode='nvenc', last_change=sample.now, bad_since=None), 'rede_ruim'
        return state, 'rede_ruim_aguardando'
    since = state.good_since if state.good_since is not None else sample.now
    state = replace(state, good_since=since, bad_since=None)
    if (state.mode == 'nvenc' and sample.now - since >= limits.good_seconds
            and (state.last_change is None or sample.now - state.last_change >= limits.cooldown_seconds)):
        return replace(state, mode='passthrough', last_change=sample.now, good_since=None), 'rede_recuperada'
    return state, 'rede_boa'


def source_compatible(offer_sdp, encoded_buffer):
    """Compara SPS observado com H.264 ofertado; None indica SPS ausente."""
    from aiortc.sdp import H264Profile, SessionDescription, parse_h264_profile_level_id
    from .h264_negotiation import level_compatible
    if encoded_buffer is None:
        return None
    with encoded_buffer._lock:
        sps = encoded_buffer._parameters.get(7)
    if not sps:
        return None
    from remoteplay.media.encoded_h264 import START_CODE
    prefix = START_CODE.match(sps)
    if prefix is None:
        return False
    profile = sps[prefix.end() + 1:prefix.end() + 4].hex()
    try:
        source_profile, source_level = parse_h264_profile_level_id(profile)
        if (source_profile not in (H264Profile.PROFILE_MAIN, H264Profile.PROFILE_HIGH,
                                   H264Profile.PROFILE_CONSTRAINED_BASELINE)
                or source_level.value > 42):
            return False
        description = SessionDescription.parse(offer_sdp)
        for media in description.media:
            if media.kind != 'video' or media.port == 0:
                continue
            for codec in media.rtp.codecs:
                if codec.mimeType.lower() != 'video/h264':
                    continue
                params = codec.parameters
                if str(params.get('packetization-mode', '0')) != '1':
                    continue
                try:
                    target_profile, target_level = parse_h264_profile_level_id(
                        params.get('profile-level-id', '42e01f'))
                except (TypeError, ValueError):
                    continue
                if source_profile == target_profile and level_compatible(target_level, params, source_level.value):
                    return True
    except (TypeError, ValueError, AttributeError, IndexError):
        return False
    return False


def h264_decision_details(offer_sdp, encoded_buffer):
    """Retorna somente parâmetros H.264, sem endereços ou credenciais do SDP."""
    from aiortc.sdp import SessionDescription, parse_h264_profile_level_id
    from remoteplay.media.encoded_h264 import START_CODE
    source_id, source_level, offered = None, None, []
    if encoded_buffer is not None:
        with encoded_buffer._lock:
            sps = encoded_buffer._parameters.get(7)
        if sps:
            prefix = START_CODE.match(sps)
            if prefix:
                source_id = sps[prefix.end() + 1:prefix.end() + 4].hex()
                try:
                    _, level = parse_h264_profile_level_id(source_id)
                    source_level = level.value
                except (ValueError, TypeError):
                    pass
    try:
        description = SessionDescription.parse(offer_sdp)
        for media in description.media:
            if media.kind == 'video' and media.port != 0:
                for codec in media.rtp.codecs:
                    if codec.mimeType.lower() == 'video/h264':
                        params = codec.parameters
                        offered.append({'profile-level-id': str(params.get('profile-level-id', '42e01f'))[:6],
                                        'packetization-mode': str(params.get('packetization-mode', '0'))[:1],
                                        'level-asymmetry-allowed': str(params.get('level-asymmetry-allowed', '0'))[:1]})
    except (TypeError, ValueError, AttributeError, IndexError):
        pass
    return source_id, source_level, offered


def offer_has_h264(offer_sdp):
    """Aceita somente mídia de vídeo ativa com H.264 na oferta."""
    from aiortc.sdp import SessionDescription
    try:
        offer = SessionDescription.parse(offer_sdp)
        return any(media.kind == 'video' and media.port != 0
                   and any(codec.mimeType.lower() == 'video/h264' for codec in media.rtp.codecs)
                   for media in offer.media)
    except (TypeError, ValueError, AttributeError, IndexError):
        return False


def offer_has_supported_h264(offer_sdp):
    """Verifica perfis implementados, sem equiparar Constrained High a High."""
    from aiortc.sdp import H264Profile, SessionDescription, parse_h264_profile_level_id
    supported = {H264Profile.PROFILE_MAIN, H264Profile.PROFILE_HIGH,
                 H264Profile.PROFILE_BASELINE, H264Profile.PROFILE_CONSTRAINED_BASELINE}
    try:
        offer = SessionDescription.parse(offer_sdp)
        for media in offer.media:
            if media.kind != 'video' or media.port == 0:
                continue
            for codec in media.rtp.codecs:
                if codec.mimeType.lower() != 'video/h264' or codec.clockRate != 90000:
                    continue
                try:
                    profile, _ = parse_h264_profile_level_id(codec.parameters.get('profile-level-id', '42e01f'))
                except (TypeError, ValueError):
                    continue
                if profile in supported and str(codec.parameters.get('packetization-mode', '0')) == '1':
                    return True
    except (TypeError, ValueError, AttributeError, IndexError):
        pass
    return False


def initial_admission(*, compatible, fps, cpu_percent, nvenc_percent, slots, config, now):
    """Decide e reserva capacidade local antes de admitir uma conexão nova."""
    capacity = slots.capacity
    limits = Limits(cpu_percent=config.cpu_limit, nvenc_percent=config.nvenc_limit,
                    nvenc_30_sessions=capacity, nvenc_60_sessions=capacity // 2,
                    bad_seconds=config.bad_seconds, good_seconds=config.good_seconds,
                    cooldown_seconds=config.cooldown_seconds, max_sample_gap=config.max_sample_gap)
    # O contador usa unidades de 720p30; uma sessão 60 consome duas.
    usage = slots.used()
    sessions = usage if fps == 30 else (usage + 1 - capacity % 2) // 2
    state, reason = decide(State(), Sample(now, compatible, fps, sessions,
                                           cpu_percent, None, nvenc_percent), limits)
    reservation = None
    if state.mode == 'nvenc':
        reservation = slots.try_acquire(fps)
        if reservation is None:
            # Outra conexão reservou após a amostra; refazer sob capacidade cheia.
            capacity = limits.nvenc_30_sessions if fps == 30 else limits.nvenc_60_sessions
            state, reason = decide(State(), Sample(now, compatible, fps, capacity,
                                                   cpu_percent, None, nvenc_percent), limits)
    return state, reason, reservation


def source_profile_name(encoded_buffer):
    """Perfil suportado pelo caminho de qualidade, derivado do SPS observado."""
    from aiortc.sdp import H264Profile, parse_h264_profile_level_id
    from remoteplay.media.encoded_h264 import START_CODE
    if encoded_buffer is None:
        return None
    with encoded_buffer._lock:
        sps = encoded_buffer._parameters.get(7)
    if not sps:
        return None
    prefix = START_CODE.match(sps)
    if prefix is None:
        return None
    try:
        profile, _ = parse_h264_profile_level_id(sps[prefix.end()+1:prefix.end()+4].hex())
    except (TypeError, ValueError):
        return None
    return {H264Profile.PROFILE_MAIN: 'main', H264Profile.PROFILE_HIGH: 'high',
            H264Profile.PROFILE_CONSTRAINED_BASELINE: 'baseline'}.get(profile)
