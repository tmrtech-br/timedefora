"""Correção C1: formatos reais e retentativas protegidas, só com dublês."""
import asyncio
from contextlib import asynccontextmanager
from dataclasses import replace
from types import SimpleNamespace as NS

import httpx
import pytest

from consoleagent import identity, links
from consoleagent.runtime import ConsoleRuntime, Deps, Job
from remoteplay.psn import accounts, connection, oauth
from test_psn_revisao import Cipher, FlakyPsnLink, cfg, psn_target

SECRET = 'never-print-token-or-account'


def target():
    return replace(psn_target(), protected_identity=True, expected_account_id='42',
                   approved_mac='001122334455', approved_duid='ab' * 32)


@pytest.fixture
def remote(monkeypatch, tmp_path):
    store = accounts.PsnAccountStore(tmp_path / 'vault', protector=Cipher())
    monkeypatch.setattr(accounts, 'shared_store', lambda path: store)
    monkeypatch.setattr('pyremoteplay.controller.Controller', lambda session: NS(start=lambda: None, stop=lambda: None))
    calls = []

    @asynccontextmanager
    async def opened(client, token, receiver, progress, **options):
        calls.append(('open', token))
        # Session Manager supplies decimal, unlike account_info/the vault.
        connection.check_identity(options['identity_target'], account='42', duid='ab' * 32, mac='001122334455')
        yield NS(stop_event=asyncio.Event())

    monkeypatch.setattr(connection, 'open_ps4_connection', opened)
    return store, calls


async def actual_profile():
    async with httpx.AsyncClient(transport=httpx.MockTransport(
        lambda request: httpx.Response(200, json={'user_id': '42', 'online_id': 'synthetic'})
    )) as client:
        return await oauth.account_info(client, 'synthetic-token')


@pytest.mark.asyncio
async def test_real_account_info_record_can_open_protected_psn(remote):
    store, calls = remote
    profile = await actual_profile()
    assert profile['account_id'] == 'KgAAAAAAAAA='
    store.upsert('acc', 'QA', **profile, access_token='synthetic-token', expires_at=9999999999, status='linked')
    link = links.PsnLink()
    try:
        await link._connect_remote(target())
        assert calls == [('open', 'synthetic-token')]
    finally:
        await link._stop_remote()


@pytest.mark.asyncio
@pytest.mark.parametrize('value', ['', '42', 'invalid-base64', 'Kg==', 'KwAAAAAAAAA='])
async def test_invalid_or_different_vault_account_stays_closed(remote, value):
    store, calls = remote
    store.upsert('acc', 'QA', account_id=value, access_token=SECRET, expires_at=9999999999, status='linked')
    with pytest.raises(identity.IdentityError):
        await links.PsnLink()._connect_remote(target())
    assert not calls


@pytest.mark.parametrize('asynchronous', [False, True])
@pytest.mark.parametrize('retryable', [False, True])
def test_guard_keeps_transport_type_and_retryability(asynchronous, retryable, caplog):
    error = links.LinkError(SECRET)
    error.retryable = retryable
    def fail(self, t):
        raise error
    async def fail_async(self, t):
        raise error
    call = identity.guarded(fail_async if asynchronous else fail)
    with pytest.raises(links.LinkError) as exc:
        if asynchronous:
            asyncio.run(call(None, target()))
        else:
            call(None, target())
    assert exc.value.retryable is retryable
    assert SECRET not in str(exc.value) + caplog.text
    assert 'identidade' not in str(exc.value).lower()
    assert exc.value.__suppress_context__


@pytest.mark.asyncio
@pytest.mark.parametrize('error,expected_type,retryable', [
    (ConnectionError(SECRET), links.LinkError, True),
    (RuntimeError(SECRET), links.LinkError, True),
    (ValueError(SECRET), links.LinkError, False),
    (identity.IdentityError('Verificação de identidade: divergente.'), identity.IdentityError, False),
])
async def test_remote_task_preserves_error_class(remote, monkeypatch, caplog, error, expected_type, retryable):
    store, calls = remote
    store.upsert('acc', 'QA', **(await actual_profile()), access_token='synthetic-token', expires_at=9999999999, status='linked')

    @asynccontextmanager
    async def failing(*args, **kwargs):
        calls.append('failure')
        raise error
        yield

    monkeypatch.setattr(connection, 'open_ps4_connection', failing)
    with pytest.raises(expected_type) as exc:
        await links.PsnLink()._connect_remote(target())
    assert exc.value.retryable is retryable
    assert calls == ['failure']
    assert SECRET not in str(exc.value) + caplog.text


@pytest.mark.parametrize('identity_failure', [False, True])
def test_bringup_retries_transport_only_and_keeps_same_account(identity_failure):
    class ProtectedLink(FlakyPsnLink):
        @identity.guarded
        def start(self, t, sleep=None):
            seen.append((t.psn_account_id, t.expected_account_id))
            if identity_failure:
                raise identity.IdentityError('Verificação de identidade: divergente.')
            super().start(t, sleep)

    seen = []
    link = ProtectedLink(1)
    rt = ConsoleRuntime(cfg(psn_connect_attempts=3), Deps(link=link, sleep=lambda seconds: None))
    if identity_failure:
        with pytest.raises(identity.IdentityError):
            rt._bringup(target(), Job('connect', None))
        assert seen == [('acc', '42')]
    else:
        assert 'Conectado' in rt._bringup(target(), Job('connect', None))
        assert seen == [('acc', '42'), ('acc', '42')]


def test_psn_start_does_not_reclassify_identity_failure(monkeypatch):
    link = links.PsnLink()
    monkeypatch.setattr(link, 'stop', lambda: None)
    monkeypatch.setattr(links, '_rp', lambda: (None, None, None))
    monkeypatch.setattr(links, '_make_receiver', lambda *a, **k: None)
    future = NS(result=lambda **kw: identity.reject('divergente'))
    def schedule(coro, loop):
        coro.close()
        return future
    monkeypatch.setattr(links.asyncio, 'run_coroutine_threadsafe', schedule)
    monkeypatch.setattr(link, '_ensure_loop', lambda: None)
    with pytest.raises(identity.IdentityError, match="divergente"):
        link.start(target(), sleep=lambda seconds: None)

@pytest.mark.parametrize('retryable', [True, False])
def test_psn_start_preserves_explicit_transport_retryability(monkeypatch, retryable):
    link = links.PsnLink()
    monkeypatch.setattr(link, 'stop', lambda: None)
    monkeypatch.setattr(links, '_rp', lambda: (None, None, None))
    monkeypatch.setattr(links, '_make_receiver', lambda *a, **k: None)
    error = RuntimeError(SECRET)
    error.retryable = retryable
    def result(**kwargs):
        raise error
    def schedule(coro, loop):
        coro.close()
        return NS(result=result)
    monkeypatch.setattr(links.asyncio, 'run_coroutine_threadsafe', schedule)
    monkeypatch.setattr(link, '_ensure_loop', lambda: None)
    with pytest.raises(links.LinkError) as exc:
        link.start(target(), sleep=lambda seconds: None)
    assert exc.value.retryable is retryable
    assert SECRET not in str(exc.value)


@pytest.mark.asyncio
async def test_credentials_import_keeps_oauth_base64_and_peer_stays_decimal(remote):
    from fastapi import FastAPI
    from consoleagent.psn_routes import create_psn_router
    from remoteplay.psn.session_manager import parse_created
    store, calls = remote
    profile = await actual_profile()
    app = FastAPI()
    app.include_router(create_psn_router('synthetic-auth', data_path=store.path, protector=Cipher()))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
        result = await client.post('/v1/psn/accounts/acc/import/credentials',
            headers={'Authorization': 'Bearer synthetic-auth'},
            json={'label': 'QA', **profile, 'access_token': 'synthetic-token',
                  'refresh_token': 'synthetic-refresh', 'expires_at': 9999999999})
    assert result.status_code == 200
    assert store.get('acc')['account_id'] == profile['account_id']
    peer = parse_created({'remotePlaySessions': [{
        'sessionId': '00000000-0000-0000-0000-000000000042', 'members': [{'accountId': 42}],
    }]})
    assert peer.account_id == '42'
    link = links.PsnLink()
    try:
        await link._connect_remote(target())
        assert calls == [('open', 'synthetic-token')]
    finally:
        await link._stop_remote()
