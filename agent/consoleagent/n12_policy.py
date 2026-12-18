"""Política pura para seleção experimental de vídeo por conexão (N12).

Os limites de rede são fornecidos pelo chamador; ausência de amostras não
constitui sinal saudável. A aplicação desta política depende de integração
com telemetria e reserva atômica de capacidade no processo do agente.
"""
from dataclasses import dataclass, replace
from typing import Optional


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
    from aiortc.sdp import SessionDescription, parse_h264_profile_level_id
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
                if source_profile == target_profile and source_level.value <= target_level.value:
                    return True
    except (TypeError, ValueError, AttributeError, IndexError):
        return False
    return False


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
