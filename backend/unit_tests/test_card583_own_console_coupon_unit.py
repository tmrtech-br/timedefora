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


def test_a1_antifraude_is_fail_closed_on_unreadable_pix(monkeypatch):
    """ALTA A1: Pix ilegivel na checagem antifraude (owns_console / own_console_reasons) DEVE falhar, nunca aceitar."""
    bad_token = 'CORROMPIDO_ANTIFRAUDE'

    def _decrypt(token: str) -> str:
        if token == bad_token:
            raise ValueError('invalid tag')
        return token

    monkeypatch.setattr(streamers.security, 'decrypt', _decrypt)
    monkeypatch.setattr(streamers, 'one', lambda conn, sql, params=(): {
        'email': 'dono@exemplo.com',
        'destination_enc': bad_token,
    })
    streamer = {
        'owner_user_id': None,
        'email': 'canal@exemplo.com',
        'destination_enc': json.dumps({'pix_key': 'pix@exemplo.com'}),
    }
    with pytest.raises(ValueError, match='invalid tag'):
        streamers.own_console_reasons(object(), streamer, 'owner-1')
    with pytest.raises(ValueError, match='invalid tag'):
        streamers.owns_console(object(), streamer, 'owner-1')

    # Tambem falha (fail-closed) quando o Pix do proprio streamer esta ilegivel.
    broken_streamer = {'owner_user_id': None, 'email': None, 'destination_enc': bad_token}
    with pytest.raises(ValueError, match='invalid tag'):
        streamers.owns_console(object(), broken_streamer, 'owner-1')


def test_b1_unreadable_pix_is_ignored_and_logged_without_pii(monkeypatch, caplog):
    bad_token = 'CORROMPIDO_SEGREDO_TOKEN_XYZ'

    def _decrypt(token: str) -> str:
        if token == bad_token:
            raise ValueError('bad padding / invalid tag')
        return token

    monkeypatch.setattr(streamers.security, 'decrypt', _decrypt)
    monkeypatch.setattr(streamers, 'one', lambda conn, sql, params=(): None)
    monkeypatch.setattr(streamers, 'all_', lambda conn, sql, params=(): [
        {'destination_enc': bad_token},
        {'destination_enc': json.dumps({'pix_key': 'pix-valido@exemplo.com'})},
    ])
    streamer = {
        'owner_user_id': None,
        'email': None,
        'destination_enc': json.dumps({'pix_key': 'PIX-VALIDO@exemplo.com'}),
    }
    with caplog.at_level('WARNING'):
        reasons = streamers.owner_match_reasons(object(), streamer)
    assert reasons == ['pix_key']
    assert caplog.records
    log_text = '\n'.join(r.getMessage() for r in caplog.records)
    assert bad_token not in log_text
    assert 'pix-valido@exemplo.com' not in log_text.lower()


def test_b1_targeted_lookup_avoids_decrypting_owners_when_not_needed(monkeypatch):
    decrypt_calls = []

    def _decrypt(token: str) -> str:
        decrypt_calls.append(token)
        return token

    monkeypatch.setattr(streamers.security, 'decrypt', _decrypt)
    monkeypatch.setattr(streamers, 'one', lambda conn, sql, params=(): {'ok': 1})
    monkeypatch.setattr(streamers, 'all_', lambda conn, sql, params=(): pytest.fail('Nao deve ler todos os destinos Pix'))

    # Apenas conta vinculada: 0 descriptografias, sem varrer owner_payout_destinations.
    assert streamers.owner_match_reasons(object(), {'owner_user_id': 'owner-1', 'email': None, 'destination_enc': None}) == ['linked_account']
    assert decrypt_calls == []

    # Pix do streamer coincide com e-mail de algum proprietario: consulta direcionada resolve sem varrer owner_payout_destinations.
    res = streamers.owner_match_reasons(object(), {
        'owner_user_id': None,
        'email': None,
        'destination_enc': json.dumps({'pix_key': 'dono@exemplo.com'}),
    })
    assert res == ['pix_key']
    assert len(decrypt_calls) == 1  # apenas o proprio Pix do streamer


def test_b3_non_blocked_console_check_text_does_not_claim_allowed(monkeypatch):
    monkeypatch.setattr(streamers, 'one', lambda conn, sql, params=(): (
        {'id': 'c1', 'code': 'PROMO10', 'streamer_id': 's1'} if 'from coupons' in sql
        else {'id': 'con1', 'code': 'PS5-01', 'name': 'PS5 Sala 1', 'owner_user_id': None}
    ))
    result = streamers.check_coupon_console(object(), 'c1', 'con1')
    assert result['blocked'] is False
    assert 'Sem bloqueio por coincidência de proprietário' in result['detail']
    assert 'permitido' not in result['detail'].lower()


def test_m1_delta_streamer_console_check_hides_reasons_without_permission(monkeypatch):
    monkeypatch.setattr(streamers.security, 'decrypt', _fake_decrypt)

    def _one(conn, sql, params=()):
        if 'from streamers' in sql:
            return {'id': 's1', 'name': 'Fulana', 'owner_user_id': None, 'email': 'dono@exemplo.com', 'destination_enc': None}
        if 'from consoles' in sql:
            return {'id': 'con1', 'code': 'PS5-01', 'name': 'PS5 Sala 1', 'owner_user_id': 'owner-1'}
        return {'email': 'dono@exemplo.com', 'destination_enc': None}

    monkeypatch.setattr(streamers, 'one', _one)
    hidden = streamers.check_streamer_console(object(), 's1', 'con1', include_reasons=False)
    assert hidden['blocked'] is True and hidden['subcode'] == 'own_console'
    assert 'reasons' not in hidden and 'reason_labels' not in hidden
    assert 'e-mail' not in hidden['detail'].lower()
    assert hidden['detail'] == 'Cupom bloqueado neste console por regra de parceria.'

    shown = streamers.check_streamer_console(object(), 's1', 'con1', include_reasons=True)
    assert shown['reasons'] == ['email'] and shown['reason_labels'] == ['E-mail em comum']


def test_m2_delta_audit_events_do_not_persist_match_reasons(monkeypatch):
    """MEDIA M2: auditoria grava owner_match_checked/blocked, nunca reasons/owner_match_reasons."""
    recorded = []
    monkeypatch.setattr(streamers, '_check_commission', lambda conn, bps: None)
    monkeypatch.setattr(streamers, '_name_free', lambda conn, name, ignore=None: None)
    monkeypatch.setattr(streamers, '_check_owner', lambda conn, uid: None)
    monkeypatch.setattr(streamers, 'insert', lambda conn, table, data: {
        'id': 's1', 'commission_bps': 1000, 'email': 'dono@exemplo.com', 'destination_enc': None, 'owner_user_id': None, **data,
    })
    monkeypatch.setattr(streamers, 'owner_match_info', lambda conn, row: {
        'owner_match_reasons': ['email'], 'owner_match_labels': ['E-mail em comum'],
    })
    monkeypatch.setattr(streamers, 'audit_event', lambda conn, action, table, rid, details=None, **kw: recorded.append((action, details)))

    out = streamers.create(object(), {'name': 'Fulana', 'platforms': ['twitch'], 'commission_bps': 1000, 'email': 'dono@exemplo.com'},
                           None, 'admin-1', include_owner_match=True)
    assert out['owner_match_reasons'] == ['email']
    assert len(recorded) == 1
    action, details = recorded[0]
    assert action == 'streamer.created'
    assert details['owner_match_checked'] is True
    assert 'owner_match_reasons' not in details and 'reasons' not in details



