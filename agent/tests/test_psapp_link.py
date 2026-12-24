"""P3: identidade visual, tentativas efêmeras e cofre isolado (sem Sony)."""
from types import SimpleNamespace
from uuid import uuid4
from unittest.mock import Mock
import httpx
import pytest

from consoleagent.psapp_routes import Attempts, Confirm
from consoleagent.presence_app import _Failure
from test_presence_app import setup, reader, REDIRECT_FOR_TEST


def make(setup, *, status=200, online='Player_1', account='123456'):
    def handler(r):
        if r.url.path.endswith('/authorize'):
            return httpx.Response(302, headers={'Location': REDIRECT_FOR_TEST})
        if r.url.path.endswith('/token'):
            return httpx.Response(200, json={'access_token': 'derived-fake', 'refresh_token': 'refresh-fake', 'expires_in': 3600})
        return httpx.Response(status, json={'accountId': account, 'onlineId': online})
    return reader(setup, handler)


def attempt(setup):
    setup[0].delete('record')
    app = make(setup)
    clock = SimpleNamespace(now=0)
    attempts = Attempts(lambda record: app, clock=lambda: clock.now)
    ref = uuid4()
    identity = attempts.identify('record', ref, 'synthetic-npsso')
    return app, attempts, ref, identity, clock


def confirm(ref, **overrides):
    args = dict(attempt_id=ref, account_id='123456', online_id='Player_1', identity_confirmed=True)
    args.update(overrides)
    return Confirm(**args)


def test_identify_only_in_memory_and_confirm_persists_identity(setup):
    app, attempts, ref, identity, clock = attempt(setup)
    assert identity == {'account_id': '123456', 'online_id': 'Player_1'}
    assert app.store.get('record') is None
    result = attempts.confirm('record', confirm(ref))
    assert result == {'ok': True, 'vault_ref': str(ref), **identity}
    saved = app.store.get('record')
    assert saved['online_id'] == 'Player_1' and saved['vault_ref'] == str(ref)
    assert 'npsso' not in repr(saved).lower()
    with pytest.raises(_Failure):
        attempts.confirm('record', confirm(ref))


@pytest.mark.parametrize('change', [{'online_id': 'Wrong_1'}, {'account_id': '999'}, {'identity_confirmed': False}])
def test_visual_confirmation_mismatch_discards_attempt(setup, change):
    app, attempts, ref, identity, clock = attempt(setup)
    with pytest.raises(_Failure):
        attempts.confirm('record', confirm(ref, **change))
    assert app.store.get('record') is None and not attempts.pending


@pytest.mark.parametrize('status', [503, 429])
def test_sony_unavailable_during_confirmation_keeps_vault_empty(setup, status):
    app, attempts, ref, identity, clock = attempt(setup)
    attempts.factory = lambda record: make(setup, status=status)
    with pytest.raises(_Failure):
        attempts.confirm('record', confirm(ref))
    assert app.store.get('record') is None


def test_expiry_and_restart_discard_tokens(setup):
    app, attempts, ref, identity, clock = attempt(setup)
    clock.now = 121
    with pytest.raises(_Failure):
        attempts.confirm('record', confirm(ref))
    assert not attempts.pending and app.store.get('record') is None


def test_revoke_cancels_pending_and_preserves_remote_play(setup):
    app, attempts, ref, identity, clock = attempt(setup)
    remote = setup[1].path.read_bytes()
    assert attempts.remove('record', ref) == {'ok': True}
    with pytest.raises(_Failure):
        attempts.confirm('record', confirm(ref))
    assert setup[1].path.read_bytes() == remote


def test_old_cleanup_cannot_remove_new_vault_revision(setup):
    app, attempts, ref, identity, clock = attempt(setup)
    attempts.confirm('record', confirm(ref))
    with pytest.raises(_Failure):
        attempts.remove('record', uuid4())
    assert app.store.get('record')['vault_ref'] == str(ref)
    attempts.remove('record', ref)
    assert app.store.get('record') is None


def test_legacy_link_requires_visual_confirmation(setup):
    setup[0].delete('record')
    app = make(setup)
    assert not app.link('synthetic-npsso')
    assert app.unavailable_reason == 'identity_confirmation_required'
    assert app.store.get('record') is None


def test_agent_routes_authentication_and_validation_do_not_echo_npsso(setup, monkeypatch):
    from fastapi import FastAPI, APIRouter
    from fastapi.responses import JSONResponse
    from fastapi.testclient import TestClient
    from consoleagent import psapp_routes
    def no_default_store(*args):
        raise AssertionError('O teste deve usar somente o cofre temporário com protector fictício')
    monkeypatch.setattr(psapp_routes, 'shared_store', no_default_store)
    setup[0].delete('record')
    monkeypatch.setattr(psapp_routes, 'AppPresence', lambda *a, **kw: make(setup))
    router = APIRouter(prefix='/v1/psn/accounts')
    def authorize(request):
        if request.headers.get('authorization') != 'Bearer synthetic-agent-key':
            return JSONResponse(status_code=401, content={'code': 'unauthorized'})
    psapp_routes.register(router, authorize, lambda: setup[1],
                          path=setup[0].path, protector=setup[0].protector)
    app = FastAPI()
    app.include_router(router)
    client = TestClient(app)
    record, ref = str(uuid4()), str(uuid4())
    prefix = f'/v1/psn/accounts/{record}/app-link/'
    body = {'attempt_id': ref, 'npsso': 'synthetic-npsso'}
    assert client.post(prefix + 'identify', json=body).status_code == 401
    headers = {'authorization': 'Bearer synthetic-agent-key'}
    r = client.post(prefix + 'identify', json={**body, 'npsso': 'sensitive-' * 600}, headers=headers)
    assert r.status_code == 422 and 'sensitive-' not in r.text
    r = client.post(prefix + 'identify', json=body, headers=headers)
    assert r.status_code == 200 and r.json()['online_id'] == 'Player_1'
    assert not any(s in r.text for s in ('synthetic-npsso', 'derived-fake', 'refresh-fake'))
    r = client.post(prefix + 'confirm', json={'attempt_id': ref, 'account_id': '123456',
        'online_id': 'Player_1', 'identity_confirmed': True}, headers=headers)
    assert r.status_code == 200, r.text
    assert 'vault_ref' not in setup[0].public_get(record)
    r = client.post(prefix + 'revoke', json={'vault_ref': ref}, headers=headers)
    assert r.status_code == 200 and setup[0].get(record) is None


def test_concurrent_confirmations_only_one_writes(setup):
    from concurrent.futures import ThreadPoolExecutor
    app, attempts, ref, identity, clock = attempt(setup)
    def call():
        try:
            return attempts.confirm('record', confirm(ref))['ok']
        except _Failure:
            return False
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(lambda _: call(), range(2))) == [False, True]


def test_inventory_route_auth_vault_revision_and_revocation(setup, monkeypatch):
    from fastapi import FastAPI, APIRouter
    from fastapi.responses import JSONResponse
    from fastapi.testclient import TestClient
    from consoleagent import psapp_routes, inventory
    def no_default_store(*args):
        raise AssertionError('O teste deve usar somente o cofre temporário')
    monkeypatch.setattr(psapp_routes, 'shared_store', no_default_store)
    app = make(setup)
    record, ref = str(uuid4()), str(uuid4())
    app.store.upsert(record, 'Synthetic', vault_ref=ref, status='linked')
    monkeypatch.setattr(psapp_routes, 'AppPresence', lambda *a, **kw: app)
    query = Mock(return_value={'result': 'success', 'codes': []})
    monkeypatch.setattr(inventory, 'query_inventory', query)
    router = APIRouter()
    psapp_routes.register(router, lambda r: None if r.headers.get('authorization') == 'test'
                          else JSONResponse(status_code=401, content={}), lambda: setup[1],
                          path=setup[0].path, protector=setup[0].protector)
    api = FastAPI()
    api.include_router(router)
    client = TestClient(api)
    path = f'/{record}/app-link/inventory'
    body = {'duid': 'device', 'vault_ref': ref}
    assert client.post(path, json=body).status_code == 401
    query.assert_not_called()
    headers = {'authorization': 'test'}
    assert client.post(path, json={**body, 'vault_ref': str(uuid4())}, headers=headers).json()['result'] == 'unavailable'
    query.assert_not_called()
    assert client.post(path, json=body, headers=headers).json() == {'result': 'success', 'codes': []}
    query.assert_called_once_with(app, 'device')
    def revoked(*args):
        app.store.delete(record)
        return {'result': 'success', 'codes': ['PPSA12345']}
    query.side_effect = revoked
    assert client.post(path, json=body, headers=headers).json() == {
        'result': 'unavailable', 'codes': [], 'reason': 'link_changed'}


def test_expiration_timer_discards_derived_credentials_without_new_request(setup):
    app, attempts, ref, identity, clock = attempt(setup)
    key = ('record', str(ref))
    attempts._expire(key, attempts.pending[key][0])
    assert not attempts.pending and not attempts.expirations
    assert app.store.get('record') is None


def test_slow_sony_for_one_account_does_not_block_other_accounts():
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event, Lock
    from contextlib import nullcontext
    entered, release = Event(), Event()
    async def slow(*args, **kwargs):
        entered.set()
        assert release.wait(10)
        return {'account_id': '123', 'online_id': 'Player_1'}, {'access_token': 'fake'}
    async def fast(*args, **kwargs):
        return {'account_id': '456', 'online_id': 'Player_2'}, {'access_token': 'fake'}
    apps = {key: SimpleNamespace(_gate=SimpleNamespace(lock=Lock(), blocked_until=0),
                                _vault_lock=nullcontext, _link=fn, _clock=lambda: 0)
            for key, fn in [('slow', slow), ('fast', fast)]}
    attempts = Attempts(apps.get)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(attempts.identify, 'slow', uuid4(), 'synthetic-npsso')
        try:
            assert entered.wait(2)
            second = pool.submit(attempts.identify, 'fast', uuid4(), 'synthetic-npsso')
            assert second.result(timeout=2)['account_id'] == '456'
        finally:
            release.set()
        assert first.result(timeout=2)['account_id'] == '123'
        for key in list(attempts.pending):
            attempts._expire(key, attempts.pending[key][0])


def sony(setup, *, account='123456', profile_status=200):
    """Contrato observado: a conta não traz onlineId; ele vem do perfil."""
    def handler(r):
        if r.url.path.endswith('/authorize'):
            return httpx.Response(302, headers={'Location': REDIRECT_FOR_TEST})
        if r.url.path.endswith('/token'):
            return httpx.Response(200, json={'access_token': 'derived-fake', 'refresh_token': 'refresh-fake', 'expires_in': 3600})
        if r.url.path.endswith('/accounts/me'):
            return httpx.Response(200, json={'accountId': account, 'accountDevices': []})
        assert r.url.path.endswith('/users/123456/profiles')
        return httpx.Response(profile_status, json={'onlineId': 'Player_1'})
    return reader(setup, handler)


def test_online_id_comes_from_profile_not_account_query(setup):
    setup[0].delete('record')
    attempts = Attempts(lambda record: sony(setup))
    ref = uuid4()
    assert attempts.identify('record', ref, 'synthetic-npsso') == {'account_id': '123456', 'online_id': 'Player_1'}
    assert attempts.confirm('record', confirm(ref))['ok']


def test_other_account_never_queries_profile(setup):
    setup[0].delete('record')
    attempts = Attempts(lambda record: sony(setup, account='999'))
    with pytest.raises(_Failure, match='account_mismatch'):
        attempts.identify('record', uuid4(), 'synthetic-npsso')


def test_legacy_record_without_vault_ref_is_adopted_for_same_account(setup):
    assert 'vault_ref' not in setup[0].get('record')
    attempts = Attempts(lambda record: sony(setup))
    ref = uuid4()
    attempts.identify('record', ref, 'synthetic-npsso')
    attempts.confirm('record', confirm(ref))
    saved = setup[0].get('record')
    assert saved['vault_ref'] == str(ref) and saved['access_token'] == 'derived-fake'


@pytest.mark.parametrize('fields', [{'vault_ref': 'other-revision'}, {'account_id': 'another-account'}])
def test_foreign_record_still_requires_revocation(setup, fields):
    setup[0].update('record', **fields)
    before = setup[0].get('record')
    attempts = Attempts(lambda record: sony(setup))
    ref = uuid4()
    attempts.identify('record', ref, 'synthetic-npsso')
    with pytest.raises(_Failure, match='revoke_required'):
        attempts.confirm('record', confirm(ref))
    assert setup[0].get('record') == before


def test_route_failure_logs_only_safe_reason(setup, monkeypatch, caplog):
    from fastapi import FastAPI, APIRouter
    from fastapi.testclient import TestClient
    from consoleagent import psapp_routes
    monkeypatch.setattr(psapp_routes, 'AppPresence', lambda *a, **kw: sony(setup, profile_status=404))
    router = APIRouter()
    psapp_routes.register(router, lambda request: None, lambda: setup[1],
                          path=setup[0].path, protector=setup[0].protector)
    app = FastAPI()
    app.include_router(router)
    record = str(uuid4())
    response = TestClient(app).post(f'/{record}/app-link/identify',
                                    json={'attempt_id': str(uuid4()), 'npsso': 'synthetic-npsso'})
    assert response.status_code == 503
    assert 'etapa=identify motivo=profile_http_404' in caplog.text
    assert not any(s in caplog.text for s in ('synthetic-npsso', 'derived-fake', 'refresh-fake'))


def test_purge_removes_any_vault_revision_of_that_account_only(setup):
    """Card 513: conta excluída apaga o token sem depender da revisão que o servidor conhece."""
    app, attempts, ref, identity, clock = attempt(setup)
    attempts.confirm('record', confirm(ref))
    app.store.upsert('outra', 'PS App', access_token='fake', status='linked', vault_ref=str(uuid4()))
    remote = setup[1].path.read_bytes()
    assert attempts.purge('record') == {'ok': True, 'purged': True}
    assert app.store.get('record') is None and app.store.get('outra') is not None
    assert setup[1].path.read_bytes() == remote
    assert attempts.purge('record') == {'ok': True, 'purged': True}   # repetição é concluída


def test_purge_discards_pending_attempt(setup):
    app, attempts, ref, identity, clock = attempt(setup)
    attempts.purge('record')
    with pytest.raises(_Failure):
        attempts.confirm('record', confirm(ref))
    assert app.store.get('record') is None
