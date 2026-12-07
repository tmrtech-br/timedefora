"""BUG-0084: o log precisa dizer tentativa, etapa, motivo e contadores sem dados sensíveis."""
import asyncio
import json
import logging
from types import SimpleNamespace

import aiohttp
import pytest

from consoleagent import links
from remoteplay.psn import negotiation
from remoteplay.psn.negotiation import (
    MEMBER_CREATED,
    SESSION_CREATED,
    SESSION_DELETED,
    NegotiationError,
    open_remote_peer,
)
from remoteplay.psn.session_manager import RemoteSession


class _Task:
    def __init__(self, error):
        self.error = error

    def cancelled(self):
        return False

    def exception(self):
        return self.error


def test_ps5_failure_log_names_stage_and_cause_without_message(caplog):
    error = NegotiationError('console_join', 'detalhe-privado')
    error.__cause__ = TimeoutError('segredo')
    with caplog.at_level(logging.WARNING):
        links._log_psn_end_safe(_Task(error))
    assert 'etapa=console_join' in caplog.text and 'causa=TimeoutError' in caplog.text
    assert 'detalhe-privado' not in caplog.text and 'segredo' not in caplog.text


def test_ps5_failure_log_ignores_unknown_stage(caplog):
    error = RuntimeError('detalhe-privado')
    error.stage = 'valor-de-fora'
    with caplog.at_level(logging.WARNING):
        links._log_psn_end_safe(_Task(error))
    assert 'etapa=-' in caplog.text and 'valor-de-fora' not in caplog.text


def test_ps5_failure_log_keeps_configuration_and_cleanup_stages(caplog):
    config_err = NegotiationError('configuration', 'detalhe-privado')
    cleanup_err = NegotiationError('cleanup', 'detalhe-cleanup', reason='http', http_status=503)
    with caplog.at_level(logging.WARNING):
        links._log_psn_end_safe(_Task(config_err))
        links._log_psn_end_safe(_Task(cleanup_err), attempt=3)
    assert 'etapa=configuration' in caplog.text
    assert 'etapa=cleanup' in caplog.text
    assert 'tentativa=3' in caplog.text
    assert 'motivo=http' in caplog.text
    assert 'http_status=503' in caplog.text
    assert 'detalhe-privado' not in caplog.text
    assert 'detalhe-cleanup' not in caplog.text


def test_ps5_failure_log_records_attempt_reason_and_counters_without_secrets(caplog):
    error = NegotiationError(
        'console_join',
        'token-secreto 192.168.1.50',
        reason='timeout',
        http_status=0,
        members=2,
        ignored_platform=1,
        ignored_duid=1,
    )
    error.__cause__ = RuntimeError('duid-abc-123')
    with caplog.at_level(logging.WARNING):
        links._log_psn_end_safe(_Task(error), attempt=2)
    assert 'tentativa=2' in caplog.text
    assert 'etapa=console_join' in caplog.text
    assert 'motivo=timeout' in caplog.text
    assert 'http_status=0' in caplog.text
    assert 'members=2' in caplog.text
    assert 'ignored_platform=1' in caplog.text
    assert 'ignored_duid=1' in caplog.text
    assert 'causa=RuntimeError' in caplog.text
    assert 'token-secreto' not in caplog.text
    assert '192.168.1.50' not in caplog.text
    assert 'duid-abc-123' not in caplog.text


def test_copy_psn_diagnostics_copies_closed_fields_without_message():
    src = NegotiationError(
        'console_join',
        'segredo-ip-conta',
        reason='session_deleted',
        http_status=200,
        members=3,
        ignored_platform=1,
        ignored_duid=2,
    )
    dst = links.LinkError('Falha no protótipo PS5 PSN; consulte a etapa da bancada.')
    links._copy_psn_diagnostics(src, dst)
    assert dst.stage == 'console_join'
    assert dst.reason == 'session_deleted'
    assert dst.http_status == 200
    assert dst.members == 3
    assert dst.ignored_platform == 1
    assert dst.ignored_duid == 2
    assert 'segredo-ip-conta' not in str(dst)


def test_open_remote_peer_counts_ignored_platform_and_duid_without_leaking_duid(monkeypatch, caplog):
    expected_duid = 'a' * 64
    other_duid = 'b' * 64
    session_id = '00000000-0000-0000-0000-000000000001'
    events = [
        {'dataType': SESSION_CREATED, 'body': {'data': {'sessionId': session_id}}, 'to': {'onlineId': 'secretOnlineId'}},
        {
            'dataType': MEMBER_CREATED,
            'body': {
                'data': {
                    'sessionId': session_id,
                    'members': [
                        {'deviceUniqueId': other_duid, 'platform': 'PS4'},
                        {'deviceUniqueId': other_duid, 'platform': 'PS5'},
                    ],
                }
            },
        },
        {'dataType': SESSION_DELETED, 'body': {'data': {'sessionId': session_id}}},
    ]

    class _FakeSocket:
        def __init__(self, items):
            self._items = iter(items)

        def __aiter__(self):
            return self

        async def __anext__(self):
            try:
                item = next(self._items)
            except StopIteration:
                raise StopAsyncIteration
            return SimpleNamespace(type=aiohttp.WSMsgType.TEXT, data=json.dumps(item))

    class _FakeAsyncCtx:
        def __init__(self, obj):
            self._obj = obj

        async def __aenter__(self):
            return self._obj

        async def __aexit__(self, exc_type, exc, tb):
            return False

    class _FakeWsClient:
        def ws_connect(self, *args, **kwargs):
            return _FakeAsyncCtx(_FakeSocket(events))

    class _FakeHttpClient:
        async def get(self, *args, **kwargs):
            return SimpleNamespace(raise_for_status=lambda: None, json=lambda: {'fqdn': 'push.playstation.net'})

    async def _noop(*args, **kwargs):
        return None

    async def _fake_create_session(*args, **kwargs):
        return RemoteSession(session_id, '12345')

    monkeypatch.setattr(negotiation.aiohttp, 'ClientSession', lambda *a, **kw: _FakeAsyncCtx(_FakeWsClient()))
    monkeypatch.setattr(negotiation, 'create_session', _fake_create_session)
    monkeypatch.setattr(negotiation, 'delete_session', _noop)
    monkeypatch.setattr(negotiation, '_request_console', _noop)

    async def _run():
        async with open_remote_peer(_FakeHttpClient(), 'secret-token', 'PS5', duid=expected_duid):
            pass

    with pytest.raises(NegotiationError) as exc_info:
        asyncio.run(_run())

    err = exc_info.value
    assert err.stage == 'console_join'
    assert err.reason == 'session_deleted'
    assert err.members == 2
    assert err.ignored_platform == 1
    assert err.ignored_duid == 1

    with caplog.at_level(logging.WARNING):
        links._log_psn_end_safe(_Task(err), attempt=1)
    assert 'tentativa=1' in caplog.text
    assert 'etapa=console_join' in caplog.text
    assert 'motivo=session_deleted' in caplog.text
    assert 'members=2' in caplog.text
    assert 'ignored_platform=1' in caplog.text
    assert 'ignored_duid=1' in caplog.text
    assert expected_duid not in caplog.text
    assert other_duid not in caplog.text
    assert 'secret-token' not in caplog.text
    assert 'secretOnlineId' not in caplog.text
    assert 'push.playstation.net' not in caplog.text
