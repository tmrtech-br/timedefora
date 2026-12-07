"""Abertura PS4 com credencial local protegida; nunca publica conteúdo sensível."""
from __future__ import annotations

import ctypes
from ctypes import wintypes
import os
import re
from collections.abc import Callable
from pathlib import Path


def _unprotect(data: bytes) -> bytes:
    class Blob(ctypes.Structure):
        _fields_ = [('size', wintypes.DWORD), ('data', ctypes.POINTER(ctypes.c_ubyte))]

    crypt = ctypes.WinDLL('crypt32', use_last_error=True)
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    decrypt = crypt.CryptUnprotectData
    decrypt.argtypes = [ctypes.POINTER(Blob), ctypes.c_void_p, ctypes.POINTER(Blob),
                        ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(Blob)]
    decrypt.restype = wintypes.BOOL
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    kernel.LocalFree.restype = ctypes.c_void_p
    buffer = (ctypes.c_ubyte * len(data)).from_buffer_copy(data)
    source, result = Blob(len(data), buffer), Blob()
    try:
        if not decrypt(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(result)):
            raise OSError('Credencial indisponível.')
        return ctypes.string_at(result.data, result.size)
    finally:
        if result.data:
            ctypes.memset(result.data, 0, result.size)
            kernel.LocalFree(ctypes.cast(result.data, ctypes.c_void_p))


def load_credential(base: str | None = None) -> str | None:
    base = base if base is not None else os.environ.get('LOCALAPPDATA')
    if not base or not Path(base).is_absolute():
        return None
    try:
        path = Path(base) / 'Timedefora' / 'ps4-second-screen' / 'credencial.dpapi'
        with path.open('rb') as stream:
            encrypted = stream.read(65537)
        if not 1 <= len(encrypted) <= 65536:
            return None
        raw = _unprotect(encrypted)
        if not 1 <= len(raw) <= 64 or any(c < 33 or c > 126 for c in raw):
            return None
        return raw.decode('ascii')
    except (OSError, ValueError):
        return None


def launch(host: str, credential: str, title_id: str, before_send: Callable[[], None]) -> str:
    from .secondscreen import Session

    if (not re.fullmatch(r'CUSA[0-9]{5}', title_id)
            or not 1 <= len(credential) <= 64
            or any(ord(c) < 33 or ord(c) > 126 for c in credential)):
        return 'not_sent'
    session = Session(host, credential, launch_only=True)
    callback_failed = False

    def check():
        nonlocal callback_failed
        try:
            before_send()
        except Exception:
            callback_failed = True
            raise

    try:
        session.open()
        session.boot(title_id, before_send=check)
        return 'accepted'
    except Exception:
        if callback_failed:
            raise
        if session.boot_code is not None or not session.request_sent:
            return 'not_sent'
        return 'uncertain'
    finally:
        try:
            session.close()
        except Exception:
            pass
