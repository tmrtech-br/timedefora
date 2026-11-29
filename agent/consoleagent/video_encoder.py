"""Adaptação por sender para as implementações de vídeo do aiortc 1.17.0."""
import aiortc
from aiortc.codecs import get_encoder, h264, vpx


class SessionBitrate:
    def __init__(self, max_kbps):
        super().__init__()
        self.max_bitrate = max(1000, int(max_kbps)) * 1000
        self.target_bitrate = 2_500_000

    @property
    def target_bitrate(self):
        return getattr(self, self._target_slot)

    @target_bitrate.setter
    def target_bitrate(self, bitrate):
        setattr(self, self._target_slot, max(self.min_bitrate, min(bitrate, self.max_bitrate)))


class SessionH264(SessionBitrate, h264.H264Encoder):
    _target_slot = '_H264Encoder__target_bitrate'
    min_bitrate = h264.MIN_BITRATE


class SessionVP8(SessionBitrate, vpx.Vp8Encoder):
    _target_slot = '_Vp8Encoder__target_bitrate'
    min_bitrate = vpx.MIN_BITRATE


def encoder_for(codec, max_kbps):
    if aiortc.__version__ == '1.17.0':
        if codec.mimeType.lower() == 'video/h264':
            return SessionH264(max_kbps)
        if codec.mimeType.lower() == 'video/vp8':
            return SessionVP8(max_kbps)
    return get_encoder(codec)
