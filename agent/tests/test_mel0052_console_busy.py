"""MEL-0052: console que recusa com B10/B12/B13/B26 não recebe tentativas em sequência."""
import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from consoleagent import links, runtime as runtime_module  # noqa: E402
from consoleagent.links import LinkError, PsnLink, _raise_refusal  # noqa: E402
from consoleagent.runtime import ConsoleRuntime, Deps, Target  # noqa: E402
from consoleagent.server import create_app  # noqa: E402
from test_recognize_reuse import H, FakeLink, _cfg, _discover, _stub_open, _target  # noqa: E402

B10 = 'Another Remote Play session is connected to host'
B12 = 'Unknown Error type: 2148567826'
B13 = 'Remote Play busy on host; previous session not released'
B26 = 'Unknown Error type: 2148567846'


class Clock:
    def __init__(self):
        self.now = 1000.0
        self.sleeps = []

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds


@pytest.fixture
def clock(monkeypatch):
    fake = Clock()
    monkeypatch.setattr(runtime_module.time, 'monotonic', fake)
    return fake


class RefusingLink(FakeLink):
    def __init__(self, reason, failures=10**6):
        super().__init__()
        self.reason, self.failures = reason, failures

    def start(self, t, sleep=lambda s: None):
        if self.failures > 0:
            self.starts += 1
            self.failures -= 1
            _raise_refusal('O console recusou a conexão: ', self.reason, t.platform)
        return super().start(t, sleep)


def make(link, clock):
    return ConsoleRuntime(_cfg(), Deps(link=link, discover=_discover, wake=lambda *a: None, sleep=clock.sleep))


def connect(rt, target=None):
    return rt.start_job(target or _target(), 'connect', wait=5.0)


@pytest.mark.parametrize('reason', [B10, B13])
def test_busy_refusal_opens_at_most_three_times_per_click(clock, reason):
    link = RefusingLink(reason)
    job = connect(make(link, clock))
    assert job.state == 'failed'
    assert link.starts == 3
    assert clock.sleeps == [5.0, 10.0]


def test_second_click_does_not_call_console_and_shows_seconds_left(clock):
    link = RefusingLink(B13)
    rt = make(link, clock)
    connect(rt)
    opened = link.starts
    clock.now += 10
    job = connect(rt)
    assert job.state == 'failed'
    assert link.starts == opened
    assert 'O PS4 ainda não liberou a sessão. Tente de novo em 110 s' in job.message


def test_console_is_tried_again_after_the_interval(clock):
    link = RefusingLink(B13, failures=3)
    rt = make(link, clock)
    connect(rt)
    clock.now += 121
    job = connect(rt)
    assert job.state == 'ok'
    assert link.starts == 4


@pytest.mark.parametrize('reason', [B12, B26])
def test_b12_and_b26_have_no_automatic_retry_and_hold_the_same_interval(clock, reason):
    link = RefusingLink(reason)
    rt = make(link, clock)
    connect(rt)
    assert link.starts == 1
    clock.now += 119
    assert 'Tente de novo em 1 s' in connect(rt).message
    assert link.starts == 1
    clock.now += 2
    connect(rt)
    assert link.starts == 2


def test_successful_connection_clears_the_interval(clock):
    link = RefusingLink(B13, failures=2)
    rt = make(link, clock)
    assert connect(rt).state == 'ok'
    assert rt.console_busy_remaining() == 0


def test_interval_of_one_console_does_not_affect_another(clock):
    first, second = RefusingLink(B12), FakeLink()
    connect(make(first, clock))
    other = Target(console_id='c2', route='lan', host='192.168.0.21', platform='PS4',
                   identifier='PS4-119', nickname='PS4-119')
    assert connect(make(second, clock), other).state == 'ok'
    assert second.starts == 1


def _paid(rt, target=None):
    game = {'slug': 'jogo-a', 'title': 'Jogo A', 'reservation_id': 'r1'}
    return rt.start_job(target or _target(), 'prepare', game, wait=5.0)


def test_paid_preparation_waits_for_the_interval_and_completes(clock, monkeypatch):
    link = RefusingLink(B12, failures=1)
    rt = make(link, clock)
    _stub_open(monkeypatch, rt)
    connect(rt)
    clock.now += 80
    clock.sleeps.clear()
    job = _paid(rt)
    assert job.state == 'ok'
    assert link.starts == 2
    assert sum(clock.sleeps) == pytest.approx(40)


@pytest.mark.parametrize('route, grace', [('lan', 90), ('internet_psn', 180)])
def test_paid_preparation_wait_fits_the_api_deadline(clock, monkeypatch, route, grace):
    """A API cancela o preparo que passa do prazo: o intervalo não pode consumir o prazo inteiro."""
    link = RefusingLink(B12, failures=0)
    rt = make(link, clock)
    _stub_open(monkeypatch, rt)
    rt._console_busy_until = clock.now + runtime_module.CONSOLE_BUSY_COOLDOWN_SECONDS
    target = _target() if route == 'lan' else Target(console_id='c1', route=route, host=None, platform='PS5',
                                                     identifier='ps5', nickname='ps5', psn_account_id='acc')
    job = _paid(rt, target)
    assert job.state == 'ok' and link.starts == 1
    cap = runtime_module.PAID_PREPARE_MAX_WAIT_SECONDS[route]
    assert sum(clock.sleeps) == pytest.approx(cap) and cap <= grace / 2


def test_panel_prepare_without_reservation_shows_only_the_wait(clock):
    link = RefusingLink(B12)
    rt = make(link, clock)
    connect(rt)
    job = rt.start_job(_target(), 'prepare', {'slug': 'jogo-a', 'title': 'Jogo A'}, wait=5.0)
    assert job.message == 'O PS4 ainda não liberou a sessão. Tente de novo em 120 s.'
    assert link.starts == 1


@pytest.mark.parametrize('action', ['test/video-audio', 'test/controls'])
def test_panel_tests_answer_with_the_wait_during_the_interval(clock, action):
    link = RefusingLink(B12)
    deps = Deps(link=link, discover=_discover, wake=lambda *a: None, sleep=clock.sleep)
    body = {'method': 'remote_play_direct',
            'target': {'route': 'lan', 'host': '192.168.0.20', 'console_identifier': 'PS4-118',
                       'platform_code': 'PS5'}}
    with TestClient(create_app(_cfg(), deps=deps)) as client:
        client.post('/v1/consoles/c1/connect', json=body, headers=H)
        result = client.post('/v1/consoles/c1/' + action, json=body, headers=H).json()
    assert result['ok'] is False
    assert 'O PS5 ainda não liberou a sessão. Tente de novo em 120 s' in result['message']
    assert link.starts == 1


class RefusingChannel:
    """Canal RUDP falso: responde a abertura com recusa HTTP e RP-Application-Reason."""
    peer = ('10.0.0.2', 9295)

    def __init__(self, reason):
        self.reason = reason

    async def negotiate_cookie(self):
        return 1

    async def request_session(self, counter, request, timeout):
        headers = {'rp-application-reason': self.reason} if self.reason else {}
        return SimpleNamespace(status=403, headers=headers, remote_counter=1, body=b'')

    async def finish_exchange(self, counter):
        pass

    async def send_ack(self, counter):
        pass


def refusal(reason, platform='PS5', step='init'):
    from remoteplay.psn.play_session import authenticate_ps4_control, initialize_ps4_session
    registration = SimpleNamespace(registration_key=b'\1' * 8, session_key=b'\2' * 16)
    channel = RefusingChannel(reason)

    async def run():
        if step == 'init':
            await initialize_ps4_session(channel, registration, platform=platform)
        else:
            await authenticate_ps4_control(channel, registration, b'\3' * 16, platform=platform)
    try:
        asyncio.run(run())
    except ConnectionError as exc:
        return exc
    raise AssertionError('a recusa deveria virar erro')


@pytest.mark.parametrize('step', ['init', 'control'])
@pytest.mark.parametrize('reason, short', [('80108b12', 'B12'), ('80108b13', 'B13'), ('80108b26', 'B26')])
def test_psn_refusal_keeps_code_and_platform(step, reason, short):
    error = refusal(reason, step=step)
    assert 'PS5' in str(error) and 'PS4' not in str(error)
    assert short in str(error)
    assert error.console_code == int(reason, 16)


@pytest.mark.parametrize('reason', [None, 'lixo'])
def test_psn_refusal_without_readable_code_still_names_the_platform(reason):
    error = refusal(reason)
    assert 'O PS5 recusou' in str(error) and 'HTTP 403' in str(error)
    assert error.console_code is None


def test_psn_link_shows_the_refusal_to_the_ps5_panel(monkeypatch):
    error = refusal('80108b13')
    link = PsnLink(ps5_psn_native_enabled=True)

    async def refuse(target):
        raise error
    monkeypatch.setattr(link, '_connect_remote', refuse)
    monkeypatch.setattr(links, '_rp', lambda: (None, None, None))
    monkeypatch.setattr(links, '_make_receiver', lambda *a, **k: SimpleNamespace(close=lambda: None))
    monkeypatch.setattr('remoteplay.psn.native.validate_target', lambda t: None)
    target = Target(console_id='c1', route='internet_psn', host=None, platform='PS5', identifier='ps5',
                    nickname='ps5', psn_account_id='acc')
    with pytest.raises(LinkError) as caught:
        link.start(target)
    assert 'PS5' in str(caught.value) and 'B13' in str(caught.value)
    assert caught.value.console_code == 0x80108B13


def test_psn_busy_refusal_is_not_retried_and_holds_the_interval(clock):
    class PsnRefusing(FakeLink):
        def start(self, t, sleep=lambda s: None):
            self.starts += 1
            error = LinkError('recusa')
            error.console_code = 0x80108B12
            raise error

    link = PsnRefusing()
    rt = make(link, clock)
    target = Target(console_id='c1', route='internet_psn', host=None, platform='PS5', identifier='ps5',
                    nickname='ps5', psn_account_id='acc')
    connect(rt, target)
    assert link.starts == 1
    assert 'O PS5 ainda não liberou a sessão' in connect(rt, target).message
    assert link.starts == 1
