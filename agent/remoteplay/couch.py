# SPDX-License-Identifier: AGPL-3.0-only
"""MEL-0049: codec das mensagens do 2º controle (texto claro).

Origem: chiaki-ng/chiaki-ng-core @ cc246e6 (AGPL-3.0-or-later), caminhos em src/core/:
net/protocol/remote_play/ctrl_codec.cpp, net/protocol/takion/feedback_record_codec.cpp e
remote_play/stream/active_session.cpp. Reimplementação em Python dos formatos de quadro,
a partir dos vetores de relatorios/mel0049-fase0/vetores_couch.py; nenhum texto copiado.
"""
from __future__ import annotations

import struct
from typing import NamedTuple

JOIN_PS4, LEAVE, DROPPED, NEED_PASSCODE, UNRESOLVED, JOIN_PS5 = 0x8, 0x9, 0xA, 0x64, 0x61, 0x68
PASSCODE, JOIN_PS4_REPLY, LEAVE_REPLY, JOIN_PS5_REPLY = 0x8064, 0x8008, 0x8009, 0x8068
_WITH_STATUS = (JOIN_PS4_REPLY, LEAVE_REPLY, JOIN_PS5_REPLY)
INCOMING = _WITH_STATUS + (NEED_PASSCODE, UNRESOLVED, DROPPED)
DS4 = 2                     # tipo de controle do CONTROLLERCONNECTION (protobuf)


class Reply(NamedTuple):
    kind: int
    seat: int
    status: int | None


def _seat(n: int) -> int:
    if n not in (1, 2, 3):
        raise ValueError('Assento de convidado: 1 a 3.')
    return n


def frame(kind: int, payload: bytes) -> bytes:
    return struct.pack('!IH2x', len(payload), kind) + payload


def pad_join(n):
    return JOIN_PS4, bytes([_seat(n), 3])


def pad_leave(n):
    return LEAVE, bytes([_seat(n)])


def user_join(n, account_id: bytes):
    if len(account_id) != 8:
        raise ValueError('O ID da conta tem 8 bytes.')
    return JOIN_PS5, account_id + bytes([_seat(n), 3]) + bytes(6)


def passcode(n, code: str):
    if len(code) != 4 or not (code.isascii() and code.isdigit()):
        raise ValueError('O passcode tem 4 dígitos.')
    return PASSCODE, bytes([_seat(n)]) + code.encode() + bytes(3)


def parse(kind: int, data: bytes) -> Reply | None:
    """Resposta do console já decifrada. Curta, desconhecida ou fora dos assentos 1..3: None."""
    if kind not in INCOMING or len(data) < (2 if kind in _WITH_STATUS else 1) or data[0] not in (1, 2, 3):
        return None
    return Reply(kind, data[0], data[1] if kind in _WITH_STATUS else None)


def presence(n: int, present: bool) -> bytes:
    """Registro de presença no histórico de feedback."""
    return bytes([0x80 | _seat(n), 0xBF if present else 0x9F])


def controller_connection(n: int, connected: bool, kind: int) -> bytes:
    """TakionMessage{type=21, controller_connection_payload(22)={id, connected, type}}."""
    return _connection(_seat(n), connected, kind)


def titular_connection(kind: int) -> bytes:
    """Anúncio do controle 0 (titular), sempre como conectado; nunca é desligado pela bancada."""
    return _connection(0, True, kind)


def _connection(n, connected, kind):
    inner = bytes([0x08, n, 0x10, int(connected), 0x18, kind])
    return bytes([0x08, 21, 0xB2, 0x01, len(inner)]) + inner
