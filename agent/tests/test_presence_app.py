"""Presença App: somente identidades fictícias e transporte em memória."""
import base64
import time
from concurrent.futures import ThreadPoolExecutor

import httpx
import pytest

from consoleagent.presence_app import AppPresence, APP_PATH, main
from remoteplay.psn.accounts import PsnAccountStore, DEFAULT_PATH


class Protector:
    def encrypt(self, value):
        return bytes(b ^ 42 for b in value)

    decrypt = encrypt


@pytest.fixture
def setup(tmp_path):
    app = PsnAccountStore(tmp_path / 'app', Protector())
    remote = PsnAccountStore(tmp_path / 'remote', Protector())
    account = base64.b64encode((123456).to_bytes(8, 'little')).decode()
    remote.upsert('record', 'fake', account_id=account, status='linked')
    app.upsert('record', 'fake', account_id=account, status='linked',
               access_token='fake-access', refresh_token='fake-refresh', expires_at=time.time()+3600)
    return app, remote


def reader(setup, handler, **kw):
    app, remote = setup
    return AppPresence('record', store=app, remote_store=remote,
                       transport=httpx.MockTransport(handler), **kw)


def payload(status='online', titles=None):
    return {'basicPresence': {'primaryPlatformInfo': {'onlineStatus': status, 'platform': 'PS5'},
                             'gameTitleInfoList': titles or []}}


class Clock:
    def __init__(self):
        self.now = 0
        self.sleeps = []

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds


def test_second_read_waits_for_fresh_title(setup):
    clock = Clock()
    calls = []
    def handler(r):
        calls.append(clock())
        titles = [] if len(calls) == 1 else [{'npTitleId': 'PPSA12345_00'}]
        return httpx.Response(200, json=payload(titles=titles))
    p = reader(setup, handler, clock=clock, sleep=clock.sleep)
    assert p.read().title_id == ''
    clock.now = 2
    assert p.read().title_id == 'PPSA12345'
    assert calls == [0, 3]
    assert clock.sleeps == [1]
    assert p.unavailable_reason == ''


@pytest.mark.parametrize('status', [403, 429])
@pytest.mark.parametrize('retry,deadline', [('', 300), ('900', 900)])
def test_server_cooldown_returns_without_sleep_or_network(setup, status, retry, deadline):
    clock = Clock()
    calls = []
    def handler(r):
        calls.append(clock())
        if len(calls) == 1:
            return httpx.Response(status, headers={'Retry-After': retry})
        return httpx.Response(200, json=payload())
    p = reader(setup, handler, clock=clock, sleep=clock.sleep)
    assert p.read() is None
    clock.now = 2
    assert p.read() is None
    assert p.unavailable_reason == 'cooldown'
    assert not p.link('fake-npsso')
    assert p.unavailable_reason == 'cooldown'
    assert clock.sleeps == [] and calls == [0]
    clock.now = deadline
    assert p.read() is not None
    assert calls == [0, deadline] and clock.sleeps == []


def test_link_ignores_normal_read_interval(setup):
    clock = Clock()
    calls = []
    def handler(r):
        calls.append(r.url.path)
        if r.url.path.endswith('/authorize'):
            return httpx.Response(302, headers={'Location': REDIRECT_FOR_TEST})
        if r.url.path.endswith('/token'):
            return httpx.Response(200, json={'access_token': 'fake-linked', 'refresh_token': 'fake-r', 'expires_in': 3600})
        if r.url.path.endswith('/me'):
            return httpx.Response(200, json={'accountId': '123456'})
        if r.url.path.endswith('/profiles'):
            return httpx.Response(200, json={'onlineId': 'Player_1'})
        return httpx.Response(200, json=payload())
    p = reader(setup, handler, clock=clock, sleep=clock.sleep)
    assert p.read() is not None
    assert p.link('fake-npsso', confirm_identity=lambda identity: identity == {'account_id': '123456', 'online_id': 'Player_1'})
    assert len(calls) == 5 and clock.sleeps == []


@pytest.mark.parametrize('status,titles,online,title', [
    ('online', [{'npTitleId': 'PPSA12345_00', 'titleName': 'Fictício'}], True, 'PPSA12345'),
    ('online', [], True, ''),
    ('offline', [{'npTitleId': 'PPSA12345'}], False, ''),
])
def test_presence(setup, status, titles, online, title):
    p = reader(setup, lambda r: httpx.Response(200, json=payload(status, titles))).read()
    assert (p.online, p.title_id, p.source, p.account) == (online, title, 'psn_app', '')


@pytest.mark.parametrize('body', [{}, [], {'basicPresence': []}, payload('secret-status'),
    payload(titles=[{}, {}]), payload(titles=[{'npTitleId': []}])])
def test_strange_response(setup, body):
    p = reader(setup, lambda r: httpx.Response(200, json=body))
    assert p.read() is None
    assert p.unavailable_reason == 'invalid_response'


@pytest.mark.parametrize('status', [401, 403, 429, 500, 503])
def test_http_and_cooldown(setup, status):
    calls = []
    now = [0]
    def handler(r):
        calls.append(r)
        return httpx.Response(status, headers={'Retry-After': '900'}, text='fake-secret')
    p = reader(setup, handler, clock=lambda: now[0])
    assert p.read() is None
    assert p.unavailable_reason == f'http_{status}'
    now[0] = 31
    p.read()
    assert len(calls) == (1 if status in (403, 429) else 2)
    assert setup[0].get('record')['status'] == 'linked'


@pytest.mark.parametrize('status,error,expired', [(200, '', False), (400, 'invalid_grant', True),
    (401, '', True), (403, '', False), (429, '', False), (503, '', False)])
def test_refresh(setup, status, error, expired):
    setup[0].update('record', expires_at=0)
    calls = []
    def handler(r):
        calls.append(r)
        if r.url.path.endswith('/token'):
            assert b'fake-refresh' in r.content
            return httpx.Response(status, json={'error': error, 'access_token': 'fake-new',
                                                 'expires_in': 3600, 'refresh_token': 'fake-rotated'})
        assert r.headers['authorization'] == 'Bearer fake-new'
        return httpx.Response(200, json=payload())
    p = reader(setup, handler)
    assert (p.read() is not None) == (status == 200)
    saved = setup[0].get('record')
    assert (saved['status'] == 'expired') == expired
    if status == 200:
        assert saved['refresh_token'] == 'fake-rotated'
    assert len(calls) == (2 if status == 200 else 1)


@pytest.mark.parametrize('status,expected', [(200, 'success'), (400, 'unavailable'), (503, 'unavailable')])
def test_card327_inventory_renews_expired_token_before_query(setup, status, expected, caplog):
    from consoleagent.inventory import query_inventory
    setup[0].update('record', expires_at=time.time() - 4100)
    paths = []
    def handler(request):
        paths.append(request.url.path)
        if request.url.path.endswith('/token'):
            return httpx.Response(status, json={'error': 'invalid_grant', 'access_token': 'fake-new',
                'refresh_token': 'fake-rotated', 'expires_in': 3600})
        assert request.headers['authorization'] == 'Bearer fake-new'
        return httpx.Response(200, json={'clients': [{'duid': 'device', 'platform': 'PS5',
            'systemData': {'installedTitles': {'titles': [{'npTitleId': 'PPSA12345_00'}]}}}]})
    result = query_inventory(reader(setup, handler), 'device')
    assert result['result'] == expected
    assert paths[0].endswith('/token')
    assert len(paths) == (2 if status == 200 else 1)
    saved = setup[0].get('record')
    if status == 200:
        assert saved['refresh_token'] == 'fake-rotated'
        assert saved['expires_at'] > time.time()
        assert result['codes'] == ['PPSA12345']
    else:
        assert result['reason'] == ('link_expired' if status == 400 else 'sony_unavailable')
        assert saved['status'] == ('expired' if status == 400 else 'linked')
    if status == 503:
        assert 'http_503' in caplog.text
    assert all(secret not in caplog.text for secret in ('fake-access', 'fake-refresh', 'fake-new', 'fake-rotated'))


@pytest.mark.parametrize('account,ok', [('123456', True), ('654321', False), ('bad', False), (True, False)])
def test_link_identity(setup, account, ok):
    before = setup[0].get('record')
    def handler(r):
        if r.url.path.endswith('/authorize'):
            assert r.headers['cookie'] == 'npsso=fake-npsso'
            return httpx.Response(302, headers={'Location':
                'com.scee.psxandroid.scecompcall://redirect?code=fake-code'})
        if r.url.path.endswith('/token'):
            return httpx.Response(200, json={'access_token': 'fake-linked', 'refresh_token': 'fake-r', 'expires_in': 3600})
        return httpx.Response(200, json={'accountId': account, 'onlineId': 'Player_1'})
    p = reader(setup, handler)
    assert p.link('fake-npsso', confirm_identity=lambda identity: True) is ok
    assert setup[1].get('record')['account_id'] == before['account_id']
    if not ok:
        assert setup[0].get('record') == before


def test_no_secret_logs_or_exceptions(setup, caplog, capsys):
    caplog.set_level('DEBUG')
    def handler(r):
        raise RuntimeError('fake-access fake-refresh fake-npsso fake-code 123456 fake-online')
    p = reader(setup, handler)
    assert p.read() is None
    assert not p.link('fake-npsso')
    assert main(['link', 'record', '--npsso', 'fake-npsso']) == 2
    output = caplog.text + str(capsys.readouterr())
    for secret in ('fake-access', 'fake-refresh', 'fake-npsso', 'fake-code', '123456', 'fake-online'):
        assert secret not in output


def test_shared_refresh_and_query_limit(setup):
    setup[0].update('record', expires_at=0)
    calls = []
    query_times = []
    clock = Clock()
    def handler(r):
        calls.append(r.url.path)
        if r.url.path.endswith('/token'):
            time.sleep(.03)
            return httpx.Response(200, json={'access_token': 'fake-new', 'expires_in': 3600})
        query_times.append(clock())
        return httpx.Response(200, json=payload())
    readers = [reader(setup, handler, clock=clock, sleep=clock.sleep) for _ in range(5)]
    with ThreadPoolExecutor(5) as pool:
        results = list(pool.map(lambda p: p.read(), readers))
    assert all(p is not None for p in results)
    assert len(calls) == 6
    assert query_times == [0, 3, 6, 9, 12]
    assert clock.sleeps == [3, 3, 3, 3]
    assert APP_PATH != DEFAULT_PATH and APP_PATH.parent == DEFAULT_PATH.parent


def test_real_httpx_diagnostics_are_private(setup, caplog):
    caplog.set_level('DEBUG')
    def handler(r):
        # Simula também o DEBUG de baixo nível com cabeçalhos da resposta.
        import logging
        logging.getLogger('httpcore.http11').debug('fake-access fake-refresh fake-online')
        return httpx.Response(200, json=payload())
    p = reader(setup, handler)
    assert p.read() is not None
    for secret in ('123456', 'fake-access', 'fake-refresh', 'fake-online'):
        assert secret not in caplog.text


@pytest.mark.parametrize('kind', ['timeout', 'malformed', 'missing_refresh'])
def test_refresh_temporary_failures_keep_link(setup, kind):
    setup[0].update('record', expires_at=0)
    def handler(r):
        if kind == 'timeout':
            raise httpx.ReadTimeout('fake-refresh', request=r)
        if kind == 'malformed':
            return httpx.Response(200, content=b'not-json')
        return httpx.Response(200, json={'access_token': 'fake-new', 'expires_in': -1})
    p = reader(setup, handler)
    assert p.read() is None
    assert setup[0].get('record')['status'] == 'linked'
    assert setup[0].get('record')['refresh_token'] == 'fake-refresh'


@pytest.mark.parametrize('account', [None, '', '123456', 'AAAA', base64.b64encode(b'123456789').decode()])
def test_invalid_remote_identity_never_queries(setup, account):
    setup[1].update('record', account_id=account)
    calls = []
    p = reader(setup, lambda r: calls.append(r))
    assert not p.link('fake-npsso')
    assert not calls


def test_changed_remote_identity_blocks_existing_app_link(setup):
    setup[1].update('record', account_id=base64.b64encode((654321).to_bytes(8, 'little')).decode())
    calls = []
    p = reader(setup, lambda r: calls.append(r))
    assert p.read() is None
    assert p.unavailable_reason == 'not_linked'
    assert not calls


@pytest.mark.parametrize('location', ['https://example.invalid/?code=fake-code',
    'com.scee.psxandroid.scecompcall://redirect?code=a&code=b',
    'com.scee.psxandroid.scecompcall://redirect?error=denied',
    'com.scee.psxandroid.scecompcall://redirect/other?code=a'])
def test_redirect_validation_and_no_follow(setup, location):
    calls = []
    def handler(r):
        calls.append(r)
        return httpx.Response(302, headers={'Location': location})
    p = reader(setup, handler)
    assert not p.link('fake-npsso')
    assert len(calls) == 1


def test_network_configuration(setup, monkeypatch):
    from consoleagent import presence_app
    real = httpx.AsyncClient
    options = []
    def factory(**kwargs):
        options.append(kwargs)
        return real(**kwargs)
    monkeypatch.setattr(presence_app.httpx, 'AsyncClient', factory)
    assert reader(setup, lambda r: httpx.Response(200, json=payload())).read()
    assert options[0]['follow_redirects'] is False
    assert options[0]['trust_env'] is False
    assert options[0]['timeout'] == 8


def test_cli_link_and_remove_only_app_vault(setup, monkeypatch, capsys):
    from consoleagent import presence_app
    original_remote = setup[1].path.read_bytes()
    def handler(r):
        if r.url.path.endswith('/authorize'):
            return httpx.Response(302, headers={'Location': REDIRECT_FOR_TEST})
        if r.url.path.endswith('/token'):
            return httpx.Response(200, json={'access_token': 'fake-linked', 'refresh_token': 'fake-r', 'expires_in': 3600})
        return httpx.Response(200, json={'accountId': '123456', 'onlineId': 'Player_1'})
    p = reader(setup, handler)
    monkeypatch.setattr(presence_app, 'AppPresence', lambda record: p)
    monkeypatch.setattr(presence_app, '_clipboard', lambda: 'fake-npsso')
    monkeypatch.setattr('builtins.input', lambda prompt: 'SIM')
    assert main(['link', 'record', '--clipboard']) == 0
    raw = setup[0].path.read_bytes()
    assert b'fake-linked' not in raw and b'fake-r' not in raw
    assert main(['remove', 'record']) == 0
    assert setup[0].get('record') is None
    assert setup[1].path.read_bytes() == original_remote
    assert capsys.readouterr().out == 'ok\nok\n'


REDIRECT_FOR_TEST = 'com.scee.psxandroid.scecompcall://redirect?code=fake-code'


@pytest.mark.parametrize('fails', [False, True])
def test_clipboard_always_cleared(monkeypatch, fails):
    import sys
    from types import SimpleNamespace
    from consoleagent.presence_app import _clipboard
    events = []
    class Root:
        def withdraw(self):
            pass
        def clipboard_get(self):
            if fails:
                raise RuntimeError('fake-npsso')
            return '{"npsso":"fake-npsso"}'
        def clipboard_clear(self):
            events.append('clear')
        def update(self):
            events.append('update')
        def destroy(self):
            events.append('destroy')
    monkeypatch.setitem(sys.modules, 'tkinter', SimpleNamespace(Tk=Root))
    if fails:
        with pytest.raises(RuntimeError):
            _clipboard()
    else:
        assert _clipboard() == 'fake-npsso'
    assert events == ['clear', 'update', 'destroy']


def test_cli_getpass_refuses_visible_fallback(monkeypatch, capsys):
    import warnings
    from consoleagent import presence_app
    def fallback(prompt):
        warnings.warn('fake-npsso', presence_app.getpass.GetPassWarning)
        pytest.fail('Must not proceed to visible input')
    monkeypatch.setattr(presence_app.getpass, 'getpass', fallback)
    assert main(['link', 'record']) == 1
    assert capsys.readouterr().out == 'local_error\n'


def test_renewal_rejection_remains_expired(setup):
    setup[0].update('record', expires_at=0)
    now = [0]
    calls = []
    def handler(r):
        calls.append(r)
        return httpx.Response(400, json={'error': 'invalid_grant'})
    p = reader(setup, handler, clock=lambda: now[0])
    assert p.read() is None
    now[0] += 31
    assert p.read() is None
    assert p.unavailable_reason == 'link_expired'
    assert len(calls) == 1


def test_vault_operations_exclude_other_processes(setup):
    import os
    import subprocess
    import sys
    p = reader(setup, lambda r: pytest.fail('No network while vault is busy'))
    script = '''
import sys
from consoleagent.presence_app import AppPresence
from types import SimpleNamespace
p = AppPresence('other', store=SimpleNamespace(path=sys.argv[1]))
try:
    with p._vault_lock():
        print('acquired')
except Exception:
    print('busy')
'''
    with p._vault_lock():
        result = subprocess.run([sys.executable, '-c', script, str(setup[0].path)],
                                capture_output=True, text=True, timeout=10, env=os.environ.copy())
    assert result.returncode == 0
    assert result.stdout.strip() == 'busy'
    with p._vault_lock():
        pass  # A trava é liberada mesmo sem remover o arquivo de coordenação.


def test_link_missing_online_id_never_writes_vault(setup):
    before = setup[0].path.read_bytes()
    def handler(r):
        if r.url.path.endswith('/authorize'):
            return httpx.Response(302, headers={'Location': REDIRECT_FOR_TEST})
        if r.url.path.endswith('/token'):
            return httpx.Response(200, json={'access_token': 'fake-new', 'refresh_token': 'fake-r', 'expires_in': 3600})
        return httpx.Response(200, json={'accountId': '123456', 'onlineId': ''})
    assert not reader(setup, handler).link('fake-npsso')
    assert setup[0].path.read_bytes() == before
