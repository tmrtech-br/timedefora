"""Adaptação por sender para as implementações de vídeo do aiortc 1.17.0."""
from fractions import Fraction
from inspect import signature

import aiortc
import av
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


class PresetH264(SessionH264):
    def __init__(self, max_kbps, preset):
        super().__init__(max_kbps)
        self.preset = preset

    def _open(self, frame, bitrate):
        context = av.CodecContext.create('libx264', 'w')
        context.width, context.height = frame.width, frame.height
        context.bit_rate = bitrate
        context.pix_fmt = 'yuv420p'
        context.framerate = Fraction(h264.MAX_FRAME_RATE)
        context.time_base = 1 / context.framerate
        context.profile = 'Baseline'
        context.options = {'level': '31', 'tune': 'zerolatency', 'preset': self.preset}
        context.open()
        return context

    def _encode_frame(self, frame, force_keyframe):
        bitrate = self.target_bitrate
        if self.codec and ((frame.width, frame.height) != (self.codec.width, self.codec.height)
                           or abs(bitrate - self.codec.bit_rate) > self.codec.bit_rate / 10):
            self.reset()
        if self.codec is None:
            self.codec = self._open(frame, bitrate)
            force_keyframe = True
        picture = av.video.frame.PictureType
        frame.pict_type = picture.I if force_keyframe else picture.NONE
        data = b''.join(bytes(packet) for packet in self.codec.encode(frame))
        if data:
            yield from self._split_bitstream(data)


def encoder_for(codec, max_kbps, *, preset=None):
    if aiortc.__version__ == '1.17.0':
        if codec.mimeType.lower() == 'video/h264':
            if (preset and tuple(signature(h264.H264Encoder._encode_frame).parameters)
                    == ('self', 'frame', 'force_keyframe')):
                return PresetH264(max_kbps, preset)
            return SessionH264(max_kbps)
        if codec.mimeType.lower() == 'video/vp8':
            return SessionVP8(max_kbps)
    return get_encoder(codec)
