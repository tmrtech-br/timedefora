# SPDX-License-Identifier: GPL-3.0-only
"""Original implementation of Cauchy erasure decoding over GF(256).

Wire contract: Jerasure cauchy_original_coding_matrix(k, m, 8),
M[row, col] = inverse(row XOR (m + col)), primitive polynomial 0x11d.
Only missing source columns are solved, so elimination is O(losses**3),
not O(k**3). bytes.translate and arbitrary precision XOR run payload work
in C without an extension, numpy, or a compiler. No Chiaki code is copied.
"""
from functools import lru_cache


class FECError(ValueError):
    """Invalid dimensions, units, or insufficient independent symbols."""


def _tables():
    exp = [0] * 510
    log = [0] * 256
    value = 1
    for i in range(255):
        exp[i] = exp[i + 255] = value
        log[value] = i
        value <<= 1
        if value & 256:
            value ^= 0x11d
    multiply = tuple(bytes(exp[log[a] + log[b]] if a and b else 0
                           for b in range(256)) for a in range(256))
    inverse = bytes([0] + [exp[255 - log[a]] for a in range(1, 256)])
    return multiply, inverse


_MUL, _INV = _tables()


@lru_cache(maxsize=32)
def _matrix(k, m):
    return tuple(bytes(_INV[row ^ (m + col)] for col in range(k)) for row in range(m))


def decode(units, k: int, m: int, unit_size: int) -> list[bytes]:
    """Return k full sized source symbols; None denotes an erased symbol.

    unit_size is the coding length, NOT the 16-byte aligned allocation stride.
    The caller pads short received source symbols with zeros and subsequently
    trims video units by their big endian two-byte padding prefix.
    """
    if (type(k) is not int or type(m) is not int or type(unit_size) is not int
            or not 1 <= k or not 1 <= m or k + m > 256
            or not 1 <= unit_size <= 65537 or len(units) != k + m):
        raise FECError('Invalid FEC dimensions')
    if any(b is not None and (not isinstance(b, bytes) or len(b) != unit_size) for b in units):
        raise FECError('Invalid FEC unit size')
    missing = [i for i in range(k) if units[i] is None]
    if sum(b is not None for b in units) < k:
        raise FECError('Insufficient parity')
    if not missing:
        return list(units[:k])
    coding = _matrix(k, m)
    rows, residuals = [], []
    for parity in (i for i in range(m) if units[k + i] is not None):
        row = coding[parity]
        residual = int.from_bytes(units[k + parity], 'little')
        for col in range(k):
            if units[col] is not None:
                residual ^= int.from_bytes(units[col].translate(_MUL[row[col]]), 'little')
        rows.append(bytearray(row[col] for col in missing))
        residuals.append(residual)
        if len(rows) == len(missing):
            break
    count = len(missing)
    for col in range(count):
        pivot = next((r for r in range(col, count) if rows[r][col]), None)
        if pivot is None:
            raise FECError('Singular FEC matrix')
        rows[col], rows[pivot] = rows[pivot], rows[col]
        residuals[col], residuals[pivot] = residuals[pivot], residuals[col]
        scale = _INV[rows[col][col]]
        rows[col] = rows[col].translate(_MUL[scale])
        residuals[col] = int.from_bytes(
            residuals[col].to_bytes(unit_size, 'little').translate(_MUL[scale]), 'little')
        payload = residuals[col].to_bytes(unit_size, 'little')
        for r in range(count):
            factor = rows[r][col]
            if r == col or not factor:
                continue
            scaled = rows[col].translate(_MUL[factor])
            rows[r] = bytearray(a ^ b for a, b in zip(rows[r], scaled))
            residuals[r] ^= int.from_bytes(payload.translate(_MUL[factor]), 'little')
    restored = list(units[:k])
    for col, index in enumerate(missing):
        restored[index] = residuals[col].to_bytes(unit_size, 'little')
    return restored
