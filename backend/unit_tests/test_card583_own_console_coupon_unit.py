"""Card 583 (unit): subcodigo own_console, mensagem generica ao cliente e motivos sem PII para equipe."""
import json

import pytest

from app.services import scheduling, streamers


def _fake_decrypt(token: str) -> str:
    return token


def test_own_console_coupon_message_is_generic_and_leaks_nothing():
    msg = scheduling.OWN_CONSOLE_COUPON.lower()
    assert 'cupom' in msg and 'console' in msg
    for forbidden in ('streamer', 'propriet', 'dono', 'conta vinculada', 'e-mail', 'email', 'pix', 'parceria'):
        assert forbidden not in msg, f'Mensagem ao cliente nao pode conter {forbidden!r}: {scheduling.OWN_CONSOLE_COUPON}'


@pytest.mark.parametrize(('streamer_patch', 'owner_row', 'expected_reasons'), [
    ({'owner_user_id': 'owner-1', 'email': None, 'destination_enc': None},
     {'email': 'dono@exemplo.com', 'destination_enc': None},
     ['linked_account']),
    ({'owner_user_id': None, 'email': 'DONO@Exemplo.com', 'destination_enc': None},
     {'email': 'dono@exemplo.com', 'destination_enc': None},
     ['email']),
    ({'owner_user_id': None, 'email': 'outro@exemplo.com', 'destination_enc': json.dumps({'pix_key': 'ChavePix@Exemplo.com'})},
     {'email': 'dono@exemplo.com', 'destination_enc': json.dumps({'pix_key': 'chavepix@exemplo.com'})},
     ['pix_key']),
    # Cross-match (e-mail do streamer igual a chave Pix do dono e vice-versa): antifraude preservada.
    ({'owner_user_id': None, 'email': 'pixdono@exemplo.com', 'destination_enc': None},
     {'email': 'dono@exemplo.com', 'destination_enc': json.dumps({'pix_key': 'PIXDONO@exemplo.com'})},
     ['pix_key']),
    ({'owner_user_id': None, 'email': None, 'destination_enc': json.dumps({'pix_key': 'dono@exemplo.com'})},
     {'email': 'DONO@exemplo.com', 'destination_enc': None},
     ['pix_key']),
    # Multiplas coincidencias simultaneas.
    ({'owner_user_id': 'owner-1', 'email': 'dono@exemplo.com', 'destination_enc': json.dumps({'pix_key': 'pix-1'})},
     {'email': 'dono@exemplo.com', 'destination_enc': json.dumps({'pix_key': 'pix-1'})},
     ['linked_account', 'email', 'pix_key']),
    # Sem coincidencia.
    ({'owner_user_id': 'owner-2', 'email': 'canal@exemplo.com', 'destination_enc': json.dumps({'pix_key': 'pix-canal'})},
     {'email': 'dono@exemplo.com', 'destination_enc': json.dumps({'pix_key': 'pix-dono'})},
     []),
])
def test_own_console_reasons_and_owns_console_match_exactly(monkeypatch, streamer_patch, owner_row, expected_reasons):
    monkeypatch.setattr(streamers.security, 'decrypt', _fake_decrypt)
    monkeypatch.setattr(streamers, 'one', lambda conn, sql, params=(): owner_row)
    reasons = streamers.own_console_reasons(object(), streamer_patch, 'owner-1')
    assert reasons == expected_reasons
    assert streamers.owns_console(object(), streamer_patch, 'owner-1') is bool(expected_reasons)
    for r in reasons:
        label = streamers.OWN_CONSOLE_REASON_LABELS[r]
        assert label and '@' not in label and 'pix-1' not in label


def test_own_console_reasons_returns_empty_without_owner():
    streamer = {'owner_user_id': 'owner-1', 'email': 'a@b.com', 'destination_enc': None}
    assert streamers.own_console_reasons(object(), streamer, None) == []
    assert streamers.owns_console(object(), streamer, None) is False
