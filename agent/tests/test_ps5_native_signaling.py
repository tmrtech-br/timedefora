import asyncio
import json

import httpx
import pytest

from remoteplay.psn.connection import open_psn_connection, reserve_psn_identity
from remoteplay.psn.negotiation import ControlOffer, RemotePeer, SESSION_MESSAGE_CREATED, wait_for_media_offer
from remoteplay.psn.session_manager import RemoteSession


@pytest.mark.asyncio
async def test_ps5_media_ack_uses_ps5_and_ignores_duplicate_offer():
    peer = RemotePeer(RemoteSession('0a0a0a0a-1212-4343-ba54-111111111111', '42'), 'ab'*32, b'', b'')
    sent = []
    def handler(req):
        sent.append(json.loads(req.content)['to'][0]['platform'])
        return httpx.Response(204)
    async def events():
        for req_id in (1, 1, 2):
            payload = {'action': 'OFFER', 'reqId': req_id, 'error': 0,
                       'connRequest': {'candidate': [{'addr': '192.0.2.2', 'port': 9296}]}}
            yield SESSION_MESSAGE_CREATED, {'sessionMessage': {'payload': 'body='+json.dumps(payload)}}, None
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        result = await wait_for_media_offer(client, 'synthetic', peer, events(), ControlOffer({'reqId': 1}, b''), platform='PS5')
    assert result.request['reqId'] == 2
    assert sent == ['PS5']*3


@pytest.mark.asyncio
async def test_disabled_native_connection_never_calls_client():
    class Client:
        def __getattr__(self, name):
            pytest.fail('chamada externa')
    with pytest.raises(ValueError):
        async with open_psn_connection(Client(), 'synthetic', None, lambda *a: None,
                                       platform='PS5', duid='ab'*32, expected_account='42'):
            pytest.fail('não deve abrir')


def test_exclusion_account_and_device_and_release():
    with reserve_psn_identity('42', 'ab'*32):
        for account, duid in [('42', 'cd'*32), ('43', 'ab'*32)]:
            with pytest.raises(ConnectionError):
                with reserve_psn_identity(account, duid):
                    pass
    with reserve_psn_identity('43', 'ab'*32):
        pass


@pytest.mark.asyncio
async def test_cancel_releases_identity():
    entered = asyncio.Event()
    async def task():
        with reserve_psn_identity('42', 'ab'*32):
            entered.set()
            await asyncio.Future()
    pending = asyncio.create_task(task())
    await entered.wait()
    pending.cancel()
    with pytest.raises(asyncio.CancelledError):
        await pending
    with reserve_psn_identity('42', 'ab'*32):
        pass


def test_process_exclusion_and_release(tmp_path, monkeypatch):
    from remoteplay.psn import lease
    import subprocess
    import sys
    monkeypatch.setattr(lease, 'LOCK_ROOT', tmp_path / 'leases')
    code = ('from pathlib import Path; from remoteplay.psn import lease; '
            f'lease.LOCK_ROOT=Path({str(lease.LOCK_ROOT)!r}); '
            'ctx=lease.reserve_process_keys(["synthetic"]); ctx.__enter__(); ctx.__exit__(None,None,None)')
    with lease.reserve_process_keys(['synthetic']):
        result = subprocess.run([sys.executable, '-c', code], capture_output=True)
        assert result.returncode != 0 and b'ConnectionError' in result.stderr
    assert subprocess.run([sys.executable, '-c', code], capture_output=True).returncode == 0


def test_ps4_record_alias_conflicts_with_ps5():
    from remoteplay.psn.connection import reserve_ps4_account
    with reserve_psn_identity('42', 'ab'*32, record_id='record'):
        with pytest.raises(ConnectionError):
            with reserve_ps4_account('record'): pass
