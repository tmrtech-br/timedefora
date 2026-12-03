import asyncio
from contextlib import asynccontextmanager

import pytest

from remoteplay.psn import negotiation as n
from remoteplay.psn.session_manager import RemoteSession


@pytest.fixture
def peer_env(monkeypatch):
    calls=[]
    events=[(n.SESSION_CREATED,{}, {'onlineId':'synthetic'})]
    account=['42']
    @asynccontextmanager
    async def socket(*a,**kw):
        try: yield object()
        finally: calls.append('close_socket')
    class Client:
        def __init__(self,*a,**kw): pass
        async def __aenter__(self): return self
        async def __aexit__(self,*a): calls.append('close_client')
        ws_connect=staticmethod(socket)
    async def notifications(*a):
        try:
            for event in events: yield event
            await asyncio.Future()
        finally: calls.append('close_notifications')
    async def lookup(*a): return {'fqdn':'synthetic.playstation.net'}
    async def create(*a): return RemoteSession('0a0a0a0a-1212-4343-ba54-111111111111',account[0])
    async def delete(*a): calls.append('delete')
    async def command(*a): calls.append('command')
    for name,value in [('_notifications',notifications),('_json',lookup),('create_session',create),
                       ('delete_session',delete),('_request_console',command)]:
        monkeypatch.setattr(n,name,value)
    monkeypatch.setattr(n.aiohttp,'ClientSession',Client)
    return calls,events,account


@pytest.mark.asyncio
@pytest.mark.parametrize('platform',['PS5','PROSPERO'])
async def test_selects_explicit_ps5_among_members(peer_env,platform):
    calls,events,_=peer_env
    events.append((n.MEMBER_CREATED,{'members':[
        {'deviceUniqueId':'cd'*32,'platform':platform},
        {'deviceUniqueId':'ab'*32,'platform':'PS4'},
        {'deviceUniqueId':'AB'*32,'platform':platform}]},None))
    async with n.open_remote_peer(None,'synthetic','PS5',duid='ab'*32,expected_account='42') as (peer,_):
        assert peer.duid=='ab'*32
    assert calls.count('delete')==1 and 'close_socket' in calls


@pytest.mark.asyncio
async def test_account_mismatch_never_requests_console(peer_env):
    calls,_,account=peer_env
    account[0]='43'
    with pytest.raises(n.NegotiationError):
        async with n.open_remote_peer(None,'synthetic','PS5',duid='ab'*32,expected_account='42'): pass
    assert 'command' not in calls and calls.count('delete')==1


@pytest.mark.asyncio
async def test_peer_cancel_cleans_session_and_socket(peer_env):
    calls,_,_=peer_env
    async def run():
        async with n.open_remote_peer(None,'synthetic','PS5',duid='ab'*32,expected_account='42'): pass
    task=asyncio.create_task(run())
    await asyncio.sleep(0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError): await task
    assert calls.count('delete')==1 and 'close_socket' in calls and 'close_notifications' in calls


@pytest.mark.asyncio
async def test_cleanup_failure_is_not_reported_as_success(peer_env,monkeypatch):
    from remoteplay.psn.session_manager import SessionManagerError
    calls,events,_=peer_env
    events.append((n.MEMBER_CREATED,{'members':[{'deviceUniqueId':'ab'*32,'platform':'PS5'}]},None))
    async def fail(*a): raise SessionManagerError('synthetic private response')
    monkeypatch.setattr(n,'delete_session',fail)
    with pytest.raises(n.NegotiationError,match='Limpeza'):
        async with n.open_remote_peer(None,'synthetic','PS5',duid='ab'*32,expected_account='42'): pass
    assert 'close_socket' in calls
