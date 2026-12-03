import asyncio
import base64
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest

from consoleagent.config import AgentConfig
from consoleagent.runtime import target_from
from remoteplay.psn.native import open_authorized_connection


@pytest.mark.asyncio
async def test_authorized_connection_uses_existing_store_and_releases(monkeypatch):
    cfg = AgentConfig('unused', 'synthetic', 'synthetic', ps5_psn_native_enabled=True,
                      consoles={'bench': {'platform':'PS5', 'psn_device_uid':'ab'*32, 'psn_account_id':'record'}})
    target = target_from(cfg, 'bench', {'target': {'route':'internet_psn'}})
    calls = []
    class Store:
        def get(self, key):
            assert key == 'record'
            return {'account_id':base64.b64encode((42).to_bytes(8,'little')).decode(), 'status':'linked'}
        async def access_token(self, key, renew):
            calls.append('token')
            return 'synthetic-token'
    @asynccontextmanager
    async def connection(client, token, receiver, progress, **kw):
        assert token == 'synthetic-token' and kw['platform'] == 'PS5'
        assert kw['duid'] == 'ab'*32 and kw['expected_account'] == '42'
        assert kw['fps'] == 30 and kw['resolution'] == '720p'
        try: yield 'session'
        finally: calls.append('closed')
    monkeypatch.setattr('remoteplay.psn.connection.open_psn_connection', connection)
    for _ in range(2):
        async with open_authorized_connection(None, Store(), target, None, lambda *a: None, enabled=True) as session:
            assert session == 'session'
    assert calls == ['token','closed','token','closed']


@pytest.mark.asyncio
async def test_disabled_path_does_not_read_store():
    class Store:
        def get(self, key): pytest.fail('leitura de credenciais')
    with pytest.raises(ValueError):
        async with open_authorized_connection(None, Store(), None, None, None, enabled=False):
            pytest.fail('abertura')
