"""Sessões simuladas: exclusão PSN conclui antes da próxima abertura."""
from contextlib import asynccontextmanager
import asyncio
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


@pytest.mark.asyncio
@pytest.mark.parametrize('refused', [False, True])
@pytest.mark.parametrize('stage', ['media', 'control'])
async def test_real_link_releases_reservation_after_cleanup(peer, monkeypatch, caplog, refused, stage):
    from consoleagent import links
    from remoteplay.psn import accounts, connection
    from test_psn_revisao import psn_target

    async def token(*args):
        return 'offline'
    monkeypatch.setattr(accounts, 'shared_store', lambda path: NS(access_token=token))
    if refused:
        async def delete(*args):
            raise SessionManagerError('secret-account-token')
        monkeypatch.setattr(n, 'delete_session', delete)
    original = (MediaNegotiationError('secret-account-token') if stage == 'media'
                else n.NegotiationError('control_offer', 'secret-account-token', reason='timeout'))

    @asynccontextmanager
    async def opened(*args, **kwargs):
        async with n.open_remote_peer(None, 'offline', 'PS4'):
            with pytest.raises(connection.PsnAccountBusy):
                with connection.reserve_ps4_account(psn_target().psn_account_id):
                    pass
            raise original
            yield

    monkeypatch.setattr(connection, 'open_ps4_connection', opened)
    link = links.PsnLink()
    try:
        with pytest.raises(n.NegotiationError if refused else type(original)) as error:
            await link._connect_remote(psn_target())
        if refused:
            assert error.value.__cause__ is original
            assert error.value.retryable is False
            assert ('sem_video' if stage == 'media' else 'control_offer') in str(error.value)
            assert 'secret-account-token' not in str(error.value)
            assert 'secret-account-token' not in caplog.text
        with connection.reserve_ps4_account(psn_target().psn_account_id):
            pass
    finally:
        await link._stop_remote()


@pytest.mark.asyncio
async def test_cleanup_refusal_preserves_cancellation(peer, monkeypatch, caplog):
    async def refused(*args):
        raise SessionManagerError('secret-account-token')
    monkeypatch.setattr(n, 'delete_session', refused)
    with pytest.raises(asyncio.CancelledError):
        async with n.open_remote_peer(None, 'offline', 'PS4'):
            raise asyncio.CancelledError('secret-account-token')
    assert 'causa_original=cancelamento' in caplog.text
    assert 'secret-account-token' not in caplog.text
