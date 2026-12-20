"""Mascaramento de segredos no contexto técnico e ordem banco -> armazenamento na remoção de anexos."""
from contextlib import contextmanager
from datetime import datetime
from unittest.mock import Mock

import pytest

from app.services import support_attachments as a

NOW = datetime(2026, 1, 10, 12, 0)

# Valores fictícios, montados em partes para não parecerem credenciais reais no repositório.
_FAKE = 'A1b2C3d4E5f6G7h8'


@pytest.mark.parametrize('text,secret', [
    ('Falha para pessoa.teste+x@example.com hoje', 'pessoa.teste+x@example.com'),
    ('Authorization: Bearer ' + _FAKE, _FAKE),
    ('header authorization=Basic dXN1YXJpbzpzZW5oYQ==', 'dXN1YXJpbzpzZW5oYQ=='),
    ('enviou Bearer ' + _FAKE + ' e caiu', _FAKE),
    ('jwt eyJhbGciOi.eyJzdWIiOi.c2lnbmF0dXJh fim', 'eyJzdWIiOi'),
    ('url /x?access_token=abc123&y=1', 'abc123'),
    ('{"password": "minhaSenha1"}', 'minhaSenha1'),
    ('api_key: valor-curto9', 'valor-curto9'),
    ('chave sk_' + 'live_' + _FAKE, _FAKE),
    ('gh' + 'p_' + _FAKE, _FAKE),
    ('APP_' + 'USR-1234567890-' + _FAKE, _FAKE),
    ('solto ' + _FAKE * 3 + ' aqui', _FAKE),
    ('x' * 150 + ' pessoa@example.com', 'pessoa@'),
])
def test_secrets_are_masked_in_allowed_strings(text, secret):
    out = a.sanitize_technical_context({'diagnostic': {'summary': text}, 'game': text})
    for value in (out['diagnostic']['summary'], out.get('game', '')):
        assert secret not in value
    assert '[oculto]' in out['diagnostic']['summary']


@pytest.mark.parametrize('text', [
    'Latência normal em 18 ms às 10:30:45',
    '7f0c2a9e-1b3d-4c5e-9f10-123456789abc',
    'Controle DualSense desconectado; token expirou',
    'Basic configuração do console',
    "Marvel's Spider-Man: Miles Morales",
])
def test_ordinary_text_is_preserved(text):
    assert a.sanitize_technical_context({'game': text}) == {'game': text}


class _Db:
    """Registra a ordem entre commits e chamadas ao armazenamento."""

    def __init__(self, monkeypatch, rows, delete_error=None):
        self.events = []
        self.conn = Mock()
        self.conn.execute.side_effect = self._execute
        monkeypatch.setattr(a, 'tx', self._tx)
        monkeypatch.setattr(a, 'get_settings', lambda c: {})
        monkeypatch.setattr(a, 'all_', lambda *x: rows)

        def delete(key):
            self.events.append('delete')
            if delete_error:
                raise delete_error
        monkeypatch.setattr(a, 'delete_object', delete)

    @contextmanager
    def _tx(self):
        yield self.conn
        self.events.append('commit')

    def _execute(self, sql, params=None):
        if 'set purged_at' in sql:
            self.events.append('mark')
        elif "set storage_key=''" in sql:
            self.events.append('clear')
        return Mock(rowcount=1)


def test_retention_commits_before_deleting_object(monkeypatch):
    db = _Db(monkeypatch, [{'id': 'a', 'storage_key': 'k'}])
    assert a.purge_expired(NOW) == 1
    assert db.events == ['mark', 'commit', 'delete', 'clear', 'commit']


def test_retention_keeps_key_for_retry_when_storage_fails(monkeypatch):
    db = _Db(monkeypatch, [{'id': 'a', 'storage_key': 'k'}], delete_error=OSError('offline'))
    assert a.purge_expired(NOW) == 0
    assert db.events == ['mark', 'commit', 'delete']


def test_user_purge_deletes_only_after_callers_commit(monkeypatch):
    db = _Db(monkeypatch, [{'id': 'a', 'storage_key': 'k'}])
    actions = []
    monkeypatch.setattr(a, 'after_commit', lambda conn, action: actions.append(action), raising=False)
    assert a.purge_user_attachments(db.conn, 'u', NOW) == 1
    assert db.events == ['mark']
    actions[0]()
    assert db.events == ['mark', 'delete', 'clear', 'commit']


@pytest.mark.parametrize('status,body,ok', [
    (400, {'statusCode': '404', 'error': 'not_found'}, True),
    (400, {'statusCode': '403', 'error': 'Unauthorized'}, False),
    (500, None, False),
])
def test_repeated_delete_of_missing_supabase_object_succeeds(monkeypatch, status, body, ok):
    monkeypatch.setattr(a, 'is_supabase_configured', lambda: True)
    response = Mock(status_code=status)
    response.json.return_value = body
    monkeypatch.setattr(a.httpx, 'delete', lambda *x, **k: response)
    if ok:
        a.delete_object('k')
    else:
        with pytest.raises(a.AppError):
            a.delete_object('k')


@pytest.mark.parametrize('text', [
    # O mascaramento encurta o texto e traz para a saída o que estava depois do limite.
    'token=' + 'a1' * 200 + ' host 192.168.0.10',
    'token=' + 'a1' * 200 + ' peer 2001:db8::1',
    'token=' + 'a1' * 200 + '\nv=0',
    'password="' + 'a1 ' * 100 + '" host 10.0.0.1',
])
def test_forbidden_data_brought_into_output_by_masking_discards_string(text):
    assert a.sanitize_technical_context({'diagnostic': {'summary': text}}) == {}


def test_scan_limit_never_leaves_partial_address_or_secret():
    for tail, leak in ((' 192.168.100.200', '192.168'), (' pessoa@example.com', 'pessoa')):
        head = 'token=' + 'a' * (a._MAX_SCAN_LEN - 6 - len(leak) - 1)
        out = a.sanitize_technical_context({'diagnostic': {'summary': head + tail}})
        assert leak not in str(out)


@pytest.mark.parametrize('text,secret', [
    ('password: "minha frase secreta" fim', 'frase secreta'),
    ("senha='outra frase secreta'", 'frase secreta'),
    ('senha: "sem fechar aspas', 'fechar aspas'),
    ('client_secret=abc,def;ghi fim', 'def'),
    ('npsso=Zx9qLm', 'Zx9qLm'),
    ('passcode: 4821', '4821'),
    ('pairing_code=12345678', '12345678'),
    ('recovery_code: AB12CD34', 'AB12CD34'),
    ('lp_session=abc123', 'abc123'),
    ('postgresql://usuario:senhaforte@db/local', 'senhaforte'),
    ('chave re_' + _FAKE, _FAKE),
    ('GOC' + 'SPX-' + _FAKE, _FAKE),
    ('solto Ab3dE-9fGhJ_kLm2NoPq-Rs7TuVwXy_Z1aBcD4 fim', 'kLm2NoPq'),
])
def test_compound_and_project_secrets_are_fully_masked(text, secret):
    value = a.sanitize_technical_context({'diagnostic': {'summary': text}})['diagnostic']['summary']
    assert secret not in value and '[oculto]' in value


@pytest.mark.parametrize('text', [
    'ERR_STREAM_DECODER_TIMEOUT_CODE_80710016',
    'Marvels-Spider-Man-2-Digital-Deluxe-Edition-PS5',
    'webrtc_ice_connection_state_failed_2_vezes',
    'Token: expirado',
    'senha: incorreta',
    'Cookie: ausente',
    're_conexao_automatica_do_controle',
])
def test_diagnostic_wording_is_preserved(text):
    assert a.sanitize_technical_context({'game': text}) == {'game': text}


@pytest.mark.parametrize('status,body,ok', [
    (400, {'statusCode': '404', 'error': 'NoSuchKey', 'message': 'Object not found'}, True),
    (404, {'statusCode': '404', 'error': 'not_found', 'message': 'Object not found'}, True),
    (404, {'code': 'NoSuchKey', 'message': 'Object not found'}, True),
    (400, {'statusCode': '404', 'error': 'Bucket not found', 'message': 'Bucket not found'}, False),
    (404, {'statusCode': '404', 'error': 'NoSuchBucket', 'message': 'Bucket not found'}, False),
    (400, {'statusCode': '404', 'error': 'not_found', 'message': 'Bucket not found'}, False),
    (400, {'statusCode': '404'}, False),
    (404, None, False),
])
def test_only_missing_object_counts_as_deleted(monkeypatch, status, body, ok):
    monkeypatch.setattr(a, 'is_supabase_configured', lambda: True)
    response = Mock(status_code=status)
    response.json.return_value = body
    monkeypatch.setattr(a.httpx, 'delete', lambda *x, **k: response)
    if ok:
        a.delete_object('k')
    else:
        with pytest.raises(a.AppError):
            a.delete_object('k')
