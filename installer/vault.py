"""Formato TDFV1 interoperável com Portatil/Cofre.ps1. Nunca registra valores."""
import ctypes
from ctypes import wintypes
import hashlib
import hmac
import json
import os
import re

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives.padding import PKCS7


class VaultError(ValueError):
    pass


class DpapiKeyError(VaultError):
    """Cifrado por outro usuário/PC: a chave não existe aqui (nunca vai abrir)."""


def validate(data):
    if not isinstance(data, dict) or any(
        not isinstance(k, str) or not re.fullmatch(r'[a-zA-Z0-9_-]+\.dpapi', k)
        or not isinstance(v, str) or not v for k, v in data.items()
    ):
        raise VaultError('Conteúdo do cofre inválido.')
    return data


def keys(password, salt):
    if len(password) < 12:
        raise VaultError('Use uma senha de pelo menos 12 caracteres.')
    return hashlib.pbkdf2_hmac('sha256', password.encode('utf-8'), salt, 600000, 64)


def seal(data, password):
    validate(data)
    salt, iv = os.urandom(16), os.urandom(16)
    key = keys(password, salt)
    pad = PKCS7(128).padder()
    plain = json.dumps(data, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    padded = pad.update(plain) + pad.finalize()
    enc = Cipher(algorithms.AES(key[:32]), modes.CBC(iv)).encryptor()
    body = salt + iv + enc.update(padded) + enc.finalize()
    return b'TDFV1' + hmac.digest(key[32:], body, 'sha256') + body


def unseal(blob, password):
    if len(blob) < 85 or blob[:5] != b'TDFV1' or (len(blob) - 69) % 16:
        raise VaultError('Arquivo de cofre inválido.')
    tag, body = blob[5:37], blob[37:]
    key = keys(password, body[:16])
    if not hmac.compare_digest(tag, hmac.digest(key[32:], body, 'sha256')):
        raise VaultError('Senha errada ou cofre corrompido.')
    try:
        dec = Cipher(algorithms.AES(key[:32]), modes.CBC(body[16:32])).decryptor()
        padded = dec.update(body[32:]) + dec.finalize()
        pad = PKCS7(128).unpadder()
        return validate(json.loads((pad.update(padded) + pad.finalize()).decode('utf-8-sig')))
    except (ValueError, UnicodeError):
        raise VaultError('Conteúdo do cofre inválido.') from None


class Blob(ctypes.Structure):
    _fields_ = [('size', wintypes.DWORD), ('data', ctypes.POINTER(ctypes.c_ubyte))]


def dpapi(raw, protect=True):
    """Windows PowerShell usa DPAPI CurrentUser de UTF-16LE, em hexadecimal."""
    if os.name != 'nt':
        raise VaultError('DPAPI requer Windows.')
    buffer = ctypes.create_string_buffer(raw)
    source = Blob(len(raw), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_ubyte)))
    output = Blob()
    crypt = ctypes.WinDLL('crypt32', use_last_error=True)
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    kernel.LocalFree.restype = ctypes.c_void_p
    fn = crypt.CryptProtectData if protect else crypt.CryptUnprotectData
    fn.argtypes = [ctypes.POINTER(Blob), ctypes.c_void_p, ctypes.c_void_p,
                   ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(Blob)]
    fn.restype = wintypes.BOOL
    if not fn(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(output)):
        # NTE_BAD_KEY_STATE, NTE_BAD_DATA, ERROR_INVALID_DATA (mesma lista do agente).
        unreadable = not protect and ctypes.get_last_error() & 0xFFFFFFFF in (0x8009000B, 0x80090005, 0x0D)
        raise (DpapiKeyError if unreadable else VaultError)('Não foi possível acessar o segredo DPAPI deste usuário.')
    try:
        return ctypes.string_at(output.data, output.size)
    finally:
        kernel.LocalFree(output.data)


def protect_secret(value):
    return dpapi(value.encode('utf-16-le')).hex()


def read_secret(path):
    try:
        return dpapi(bytes.fromhex(path.read_text(encoding='utf-8-sig').strip()), False).decode('utf-16-le')
    except (ValueError, UnicodeError):
        raise VaultError('Não foi possível ler um arquivo DPAPI.') from None
