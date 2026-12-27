"""Sinais da negociação PSN usados na investigação do card 544."""
import pytest

from consoleagent.links import LinkError, _copy_psn_diagnostics
from consoleagent.runtime import Cancelled, Fail, Job, Target
from remoteplay.psn.negotiation import NegotiationError
from test_mel0052_console_busy import FakeLink, _paid, _stub_open, clock, make


@pytest.mark.parametrize('stage, reason, members', [
    ('console_join', 'timeout', 0),
    ('console_join', 'timeout', 1),
    ('push_connect', 'timeout', 0),
    ('console_join', 'channel_closed', 0),
])
def test_psn_failure_diagnostics_do_not_claim_a_busy_console(stage, reason, members):
    source = NegotiationError(stage, 'falha simulada', reason=reason, members=members)
    error = LinkError('falha simulada')
    _copy_psn_diagnostics(source, error)
    assert (error.stage, error.reason, error.members) == (stage, reason, members)
    assert error.console_code is None
    assert not getattr(error, 'busy_session', False)


def test_paid_ps5_recovers_after_one_join_timeout(clock, monkeypatch):
    class OnceTimedOut(FakeLink):
        def start(self, target, sleep=lambda seconds: None):
            if self.starts == 0:
                self.starts += 1
                error = LinkError('tempo de conexão esgotado')
                error.stage, error.reason = 'console_join', 'timeout'
                raise error
            return super().start(target, sleep)

    link = OnceTimedOut()
    rt = make(link, clock)
    _stub_open(monkeypatch, rt)
    target = Target(console_id='c1', route='internet_psn', host=None, platform='PS5',
                    identifier='ps5', nickname='ps5', psn_account_id='acc')
    job = _paid(rt, target)
    assert job.state == 'ok', job.message
    assert link.starts == 2
    assert sum(clock.sleeps) == 15


@pytest.mark.parametrize('budget, expected_pause', [(300, 120), (120, 60), (40, 0)])
def test_repeated_join_timeouts_wait_within_paid_deadline(clock, monkeypatch, budget, expected_pause):
    class TwiceTimedOut(FakeLink):
        def start(self, target, sleep=lambda seconds: None):
            if self.starts < 2:
                self.starts += 1
                clock.sleep(25)
                error = LinkError('tempo de conexão esgotado')
                error.stage, error.reason = 'console_join', 'timeout'
                raise error
            return super().start(target, sleep)

    monkeypatch.setattr('consoleagent.runtime.time.time', clock)
    link = TwiceTimedOut()
    rt = make(link, clock)
    _stub_open(monkeypatch, rt)
    target = Target(console_id='c1', route='internet_psn', host=None, platform='PS5',
                    identifier='ps5', nickname='ps5', psn_account_id='acc')
    job = Job('prepare', 'jogo-a', reservation_id='r1',
              preparation_game={'preparation_deadline': clock.now + budget + 65})
    rt._bringup(target, job)
    assert link.starts == 3
    assert sum(clock.sleeps) == 65 + expected_pause


def test_other_failure_breaks_timeout_sequence(clock, monkeypatch):
    class MixedLink(FakeLink):
        def start(self, target, sleep=lambda seconds: None):
            self.starts += 1
            error = LinkError('falha simulada')
            error.stage, error.reason = [('console_join', 'timeout'), ('push_connect', 'timeout'),
                                         ('console_join', 'timeout')][self.starts - 1]
            raise error

    monkeypatch.setattr('consoleagent.runtime.time.time', clock)
    link = MixedLink()
    rt = make(link, clock)
    job = Job('prepare', 'jogo', reservation_id='r1', preparation_game={'preparation_deadline': clock.now + 300})
    target = Target(console_id='c1', route='internet_psn', host=None, platform='PS5',
                    identifier='ps5', nickname='ps5', psn_account_id='acc')
    with pytest.raises(LinkError):
        rt._bringup(target, job)
    assert clock.sleeps == [15, 30]


def test_expired_reservation_does_not_open_console(clock, monkeypatch):
    monkeypatch.setattr('consoleagent.runtime.time.time', clock)
    link = FakeLink()
    rt = make(link, clock)
    job = Job('prepare', 'jogo', reservation_id='r1', preparation_game={'preparation_deadline': clock.now})
    target = Target(console_id='c1', route='internet_psn', host=None, platform='PS5',
                    identifier='ps5', nickname='ps5', psn_account_id='acc')
    with pytest.raises(Fail, match='prazo'):
        rt._bringup(target, job)
    assert link.starts == 0


def test_pause_is_cancellable(clock, monkeypatch):
    class TimeoutLink(FakeLink):
        def start(self, target, sleep=lambda seconds: None):
            self.starts += 1
            error = LinkError('falha simulada')
            error.stage, error.reason = 'console_join', 'timeout'
            raise error

    monkeypatch.setattr('consoleagent.runtime.time.time', clock)
    link = TimeoutLink()
    rt = make(link, clock)
    job = Job('prepare', 'jogo', reservation_id='r1', preparation_game={'preparation_deadline': clock.now + 300})
    rt._current.job = job
    def sleep(seconds):
        if seconds > 15:
            job.cancelled.set()
        clock.sleep(seconds)
    rt.d.sleep = sleep
    target = Target(console_id='c1', route='internet_psn', host=None, platform='PS5',
                    identifier='ps5', nickname='ps5', psn_account_id='acc')
    with pytest.raises(Cancelled):
        rt._bringup(target, job)
    assert link.starts == 2
    assert 'pode estar ocupado ou houve uma falha de conexão' in job.message


def test_timeout_count_does_not_cross_preparations_or_consoles(clock, monkeypatch):
    class OncePerPreparation(FakeLink):
        def start(self, target, sleep=lambda seconds: None):
            self.starts += 1
            if self.starts % 2:
                error = LinkError('falha simulada')
                error.stage, error.reason = 'console_join', 'timeout'
                raise error
            self.starts -= 1
            return super().start(target, sleep)

    monkeypatch.setattr('consoleagent.runtime.time.time', clock)
    target = Target(console_id='c1', route='internet_psn', host=None, platform='PS5',
                    identifier='ps5', nickname='ps5', psn_account_id='acc')
    link = OncePerPreparation()
    rt = make(link, clock)
    for console, reservation in [('c1', 'r1'), ('c1', 'r2'), ('c2', 'r3')]:
        link.starts = 0
        job = Job('prepare', 'jogo', reservation_id=reservation,
                  preparation_game={'preparation_deadline': clock.now + 300})
        target.console_id = console
        rt._bringup(target, job)
        assert link.starts == 2
        link.stop()
    assert clock.sleeps == [15, 15, 15]


def test_waiting_message_reaches_client_without_internal_details():
    from app.services.preparation import public_message
    from consoleagent.server import _job
    job = Job('prepare', 'jogo', step='aguardando nova tentativa de conexão',
              message='O console pode estar ocupado ou houve uma falha de conexão. Estamos aguardando para tentar novamente.')
    message = public_message(_job(job)['message'])
    assert 'pode estar ocupado ou houve uma falha de conexão' in message
    assert 'console_join' not in message
    assert 'prazo' in public_message('Prazo esgotado. Último andamento: ' + job.message).lower()


def test_backend_forwards_deadline_to_agent(monkeypatch):
    from types import SimpleNamespace
    from app.gamebridge.agent_client import DirectRemotePlayAdapter
    adapter = DirectRemotePlayAdapter()
    sent = []
    def call(ref, action, payload):
        sent.append(payload)
        return {'ok': False, 'message': 'preparando', 'state': 'connecting', 'data': {}}
    monkeypatch.setattr(adapter, '_call', call)
    adapter.prepare_console(SimpleNamespace(settings={}), {'reservation_id': 'r1', 'preparation_deadline': 1234.0})
    assert sent[0]['game']['preparation_deadline'] == 1234.0
    assert sent[0]['game']['reservation_id'] == 'r1'


def test_expiration_during_retry_gap_prevents_another_opening(clock, monkeypatch):
    class TimeoutLink(FakeLink):
        def start(self, target, sleep=lambda seconds: None):
            self.starts += 1
            error = LinkError('falha simulada')
            error.stage, error.reason = 'console_join', 'timeout'
            raise error
    monkeypatch.setattr('consoleagent.runtime.time.time', clock)
    link = TimeoutLink()
    rt = make(link, clock)
    job = Job('prepare', 'jogo', reservation_id='r1', preparation_game={'preparation_deadline': clock.now + 10})
    target = Target(console_id='c1', route='internet_psn', host=None, platform='PS5',
                    identifier='ps5', nickname='ps5', psn_account_id='acc')
    with pytest.raises(Fail, match='prazo'):
        rt._bringup(target, job)
    assert link.starts == 1


def test_expired_prepare_deadline_does_not_block_active_reconnection(clock, monkeypatch):
    monkeypatch.setattr('consoleagent.runtime.time.time', clock)
    link = FakeLink()
    rt = make(link, clock)
    job = Job('connect', 'jogo', reservation_id='r1', reconnect_session='s1',
              preparation_game={'preparation_deadline': clock.now - 1})
    target = Target(console_id='c1', route='internet_psn', host=None, platform='PS5',
                    identifier='ps5', nickname='ps5', psn_account_id='acc')
    rt._bringup(target, job)
    assert link.starts == 1


def test_two_configured_attempts_still_allow_one_retry_after_pause(clock, monkeypatch):
    class TimeoutLink(FakeLink):
        def start(self, target, sleep=lambda seconds: None):
            if self.starts < 2:
                self.starts += 1
                error = LinkError('falha simulada')
                error.stage, error.reason = 'console_join', 'timeout'
                raise error
            return super().start(target, sleep)
    monkeypatch.setattr('consoleagent.runtime.time.time', clock)
    link = TimeoutLink()
    rt = make(link, clock)
    rt.cfg.psn_connect_attempts = 2
    job = Job('prepare', 'jogo', reservation_id='r1', preparation_game={'preparation_deadline': clock.now + 300})
    target = Target(console_id='c1', route='internet_psn', host=None, platform='PS5',
                    identifier='ps5', nickname='ps5', psn_account_id='acc')
    rt._bringup(target, job)
    assert link.starts == 3
    assert sum(clock.sleeps) == 135
