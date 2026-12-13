"""Sessões simuladas: exclusão PSN conclui antes da próxima abertura."""
from contextlib import asynccontextmanager
from types import SimpleNamespace as NS

import pytest

from remoteplay.psn import negotiation as n
from remoteplay.psn.media import MediaNegotiationError
from remoteplay.psn.session_manager import RemoteSession, SessionManagerError


@pytest.fixture
def peer(monkeypatch):
    events = []
    session = RemoteSession('00000000-0000-0000-0000-000000000320', '12345')

    @asynccontextmanager
    async def context(*args, **kwargs):
        yield NS(ws_connect=context)

    async def create(*args):
        events.append('create')
        return session

    async def delete(*args):
        assert args[-1] == session.session_id
        events.append('delete')

    async def noop(*args):
        pass

    async def notifications(*args):
        yield n.SESSION_CREATED, {}, {'onlineId': 'offline-test'}
        yield n.MEMBER_CREATED, {'members': [{'deviceUniqueId': 'a' * 64, 'platform': 'PS4'}]}, {}

    async def lookup(*args):
        return {'fqdn': 'push.playstation.net'}

    monkeypatch.setattr(n, '_json', lookup)
    monkeypatch.setattr(n.aiohttp, 'ClientSession', context)
    monkeypatch.setattr(n, 'create_session', create)
    monkeypatch.setattr(n, 'delete_session', delete)
    monkeypatch.setattr(n, '_request_console', noop)
    monkeypatch.setattr(n, '_notifications', notifications)
    return events


@pytest.mark.asyncio
@pytest.mark.parametrize('stage', ['control', 'media'])
async def test_pending_session_deleted_after_downstream_failure(peer, stage):
    failure = (n.NegotiationError('control_offer', 'Sem oferta', reason='timeout')
               if stage == 'control' else MediaNegotiationError('Sem vídeo'))
    for _ in range(2):
        with pytest.raises(type(failure)) as error:
            async with n.open_remote_peer(None, 'offline-token', 'PS4'):
                raise failure
        assert error.value is failure
    assert peer == ['create', 'delete', 'create', 'delete']


@pytest.mark.asyncio
async def test_cleanup_not_confirmed_is_not_retryable(peer, monkeypatch):
    async def refused(*args):
        raise SessionManagerError('offline')

    monkeypatch.setattr(n, 'delete_session', refused)
    with pytest.raises(n.NegotiationError, match='Limpeza da sessão PSN não confirmada') as error:
        async with n.open_remote_peer(None, 'offline-token', 'PS4'):
            raise MediaNegotiationError('Sem vídeo')
    assert error.value.stage == 'cleanup'
    assert error.value.retryable is False


@pytest.mark.asyncio
async def test_console_not_joined_has_distinct_message_and_deletes(peer, monkeypatch):
    async def notifications(*args):
        yield n.SESSION_CREATED, {}, {'onlineId': 'offline-test'}
        raise TimeoutError

    monkeypatch.setattr(n, '_notifications', notifications)
    with pytest.raises(n.NegotiationError, match='notificação de entrada') as error:
        async with n.open_remote_peer(None, 'offline-token', 'PS4'):
            pytest.fail('Console não entrou')
    assert error.value.stage == 'console_join'
    assert peer == ['create', 'delete']
