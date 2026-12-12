"""Windows/PyAV AVOption enumeration only: allocates context, never opens encoder.

This lists build options, NOT hardware/driver capabilities. Run with the same
Python environment used by ConsoleAgent. No frames, CUDA device or NVENC session.
"""
import ctypes as ct
import json
from pathlib import Path

import av


def main():
    libs = Path(av.__file__).parent.parent / 'av.libs'
    codec = ct.CDLL(str(next(libs.glob('avcodec-*.dll'))))
    util = ct.CDLL(str(next(libs.glob('avutil-*.dll'))))

    class Option(ct.Structure):
        _fields_ = [('name', ct.c_char_p), ('help', ct.c_char_p)]

    codec.avcodec_find_encoder_by_name.argtypes = [ct.c_char_p]
    codec.avcodec_find_encoder_by_name.restype = ct.c_void_p
    codec.avcodec_alloc_context3.argtypes = [ct.c_void_p]
    codec.avcodec_alloc_context3.restype = ct.c_void_p
    codec.avcodec_free_context.argtypes = [ct.POINTER(ct.c_void_p)]
    util.av_opt_child_next.argtypes = [ct.c_void_p, ct.c_void_p]
    util.av_opt_child_next.restype = ct.c_void_p
    util.av_opt_next.argtypes = [ct.c_void_p, ct.POINTER(Option)]
    util.av_opt_next.restype = ct.POINTER(Option)
    encoder = codec.avcodec_find_encoder_by_name(b'h264_nvenc')
    if not encoder:
        raise RuntimeError('h264_nvenc not in this build')
    context = ct.c_void_p(codec.avcodec_alloc_context3(encoder))
    if not context:
        raise MemoryError('avcodec_alloc_context3')
    options = []
    try:
        child = util.av_opt_child_next(context, None)
        while child:
            option = util.av_opt_next(child, None)
            while option:
                value = option.contents
                options.append({'name': value.name.decode(),
                                'help': value.help.decode() if value.help else None})
                option = util.av_opt_next(child, option)
            child = util.av_opt_child_next(context, child)
    finally:
        codec.avcodec_free_context(ct.byref(context))
    print(json.dumps({'pyav': av.__version__, 'libraries': av.library_versions,
                      'scope': 'build AVOptions only; hardware support unverified',
                      'options': options}, indent=2))


if __name__ == '__main__':
    main()
