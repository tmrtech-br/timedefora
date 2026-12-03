"""Oráculo independente: colunas públicas chiaki-ng fixadas, AES/HMAC diretos.

SPDX-License-Identifier: LicenseRef-AGPL-3.0-only-OpenSSL
Referência e avisos completos: remoteplay/psn/reference/.
"""
import base64
import hashlib
import hmac
import json
from pathlib import Path
from types import SimpleNamespace

from Cryptodome.Cipher import AES
import pytest

from remoteplay.psn.registration import build_ps4_request, RemoteRegistration, register_ps4
from remoteplay.psn.play_session import authenticate_ps4_control, initialize_ps4_session
from remoteplay.remote.rudp import SessionResponse

VECTORS = json.loads((Path(__file__).parent / 'fixtures/chiaki_psn_43728af.json').read_text())


def encrypt(platform, key, nonce, data, counter=0):
    iv = hmac.new(bytes(VECTORS[platform.lower()]['hmac']), nonce+counter.to_bytes(8, 'big'), hashlib.sha256).digest()[:16]
    return AES.new(key, AES.MODE_CFB, iv=iv, segment_size=128).encrypt(data)


@pytest.mark.parametrize('platform', ['PS4', 'PS5'])
def test_registration_matches_pinned_upstream(platform):
    v = VECTORS[platform.lower()]
    data1, data2, custom, ambassador = (bytes([i])*16 for i in (1, 2, 3, 4))
    request, _ = build_ps4_request('42', '192.0.2.10', data1, data2, custom, ambassador, platform=platform)
    encrypted = encrypt(platform, data1, data2, custom)
    key = bytes(a ^ b for a, b in zip(encrypted, v['key0_col1']))
    aero = bytes(((x-i+(0x2b if platform == 'PS5' else -0x29)) & 255) ^ v['key1_col8'][i]
                 for i, x in enumerate(ambassador))
    head, body = request.split(b'\r\n\r\n', 1)
    assert f'/sie/{platform.lower()}/rp/sess/rgst'.encode() in head
    assert f'RP-Version: {"1.0" if platform == "PS5" else "10.0"}'.encode() in head
    assert body[0xc7:0xcf] == aero[8:] and body[0x191:0x199] == aero[:8]
    inner = b'Client-Type: dabfa2ec873de5839bee8d3f4c0239c4282c07c25c6077a2931afcf0adc0d34f\r\nNp-AccountId: KgAAAAAAAAA=\r\n'
    assert body[480:] == encrypt(platform, key, ambassador, inner)


@pytest.mark.asyncio
@pytest.mark.parametrize('platform,expected_counter', [('PS4', 4), ('PS5', 6)])
async def test_auth_nonce_streaming_type_and_rudp_counter(monkeypatch, platform, expected_counter):
    nonce = bytes(range(16))
    morning = bytes(range(16, 32))
    did = b'd'*32
    monkeypatch.setattr('remoteplay.psn.play_session._gen_did', lambda: did)
    v = VECTORS[platform.lower()]
    ambassador = bytes((((n-45-i) if platform == 'PS5' else (n+54+i)) & 255) ^ v['auth_a'][i] for i,n in enumerate(nonce))
    bright = bytes((((morning[i]+24+i) & 255) ^ n ^ v['auth_b'][i]) if platform == 'PS5'
                   else ((((v['auth_b'][i] ^ morning[i])+33+i) & 255) ^ n) for i,n in enumerate(nonce))
    class Channel:
        peer = ('192.0.2.10', 9295)
        async def negotiate_cookie(self): return 7
        async def finish_exchange(self, counter): pass
        async def send_ack(self, counter): pass
        async def request_session(self, counter, request, **kw):
            assert f'/sie/{platform.lower()}/rp/sess/'.encode() in request
            if b'/init ' in request:
                return SessionResponse(200, {'rp-nonce': base64.b64encode(nonce).decode()}, b'', 8)
            headers = dict(line.split(b': ', 1) for line in request.split(b'\r\n')[1:] if b': ' in line)
            assert base64.b64decode(headers[b'RP-Auth']) == encrypt(platform, bright, ambassador, b'r'.ljust(16, b'\0'), 0)
            assert base64.b64decode(headers[b'RP-Did']) == encrypt(platform, bright, ambassador, did, 1)
            if platform == 'PS5':
                assert base64.b64decode(headers[b'RP-StreamingType']) == encrypt(platform, bright, ambassador, b'\x01\0\0\0', 4)
            else:
                assert b'RP-StreamingType' not in headers
            return SessionResponse(200, {}, b'', 8)
    registration = RemoteRegistration(b'r', morning)
    assert await initialize_ps4_session(Channel(), registration, platform=platform) == nonce
    cipher, _ = await authenticate_ps4_control(Channel(), registration, nonce, platform=platform)
    assert cipher.enc_counter == expected_counter
    assert cipher.dec_counter == 0


@pytest.mark.asyncio
async def test_ps5_registration_requires_ps5_fields(monkeypatch):
    monkeypatch.setattr('remoteplay.psn.registration.secrets.token_bytes', lambda n: b'4'*n)
    peer = SimpleNamespace(session=SimpleNamespace(account_id='42'), data1=b'1'*16, data2=b'2'*16)
    # Resposta sintética independente do parser.
    class Cipher:
        def decrypt(self, data): return b'PS4-RegistKey: 01\r\nRP-Key: '+b'11'*16+b'\r\nPS4-Mac: '+b'22'*6+b'\r\n'
    monkeypatch.setattr('remoteplay.psn.registration.build_ps4_request', lambda *a, **k: (b'request', Cipher()))
    class Channel:
        async def request_session(self, *a, **k): return SessionResponse(200, {'content-length':'1'}, b'x', 1)
        async def finish_exchange(self, *a): pass
    with pytest.raises(ConnectionError):
        await register_ps4(Channel(), 0, peer, b'3'*16, '192.0.2.10', platform='PS5')
