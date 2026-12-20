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
