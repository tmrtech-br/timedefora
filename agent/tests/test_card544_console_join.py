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


@pytest.mark.parametrize('budget, expected_pause', [(300, 120), (120, 60), (40, 30)])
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
    job = Job('prepare', 'jogo-a', started=clock.now, reservation_id='r1',
              preparation_game={'preparation_remaining_seconds': budget + 65})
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
    job = Job('prepare', 'jogo', started=clock.now, reservation_id='r1', preparation_game={'preparation_remaining_seconds': 300})
    target = Target(console_id='c1', route='internet_psn', host=None, platform='PS5',
                    identifier='ps5', nickname='ps5', psn_account_id='acc')
    with pytest.raises(LinkError):
        rt._bringup(target, job)
    assert clock.sleeps == [15, 30]


def test_expired_reservation_does_not_open_console(clock, monkeypatch):
    monkeypatch.setattr('consoleagent.runtime.time.time', clock)
    link = FakeLink()
    rt = make(link, clock)
    job = Job('prepare', 'jogo', started=clock.now, reservation_id='r1', preparation_game={'preparation_remaining_seconds': 0})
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
    job = Job('prepare', 'jogo', started=clock.now, reservation_id='r1', preparation_game={'preparation_remaining_seconds': 300})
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
        job = Job('prepare', 'jogo', started=clock.now, reservation_id=reservation,
                  preparation_game={'preparation_remaining_seconds': 300})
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
    assert 'prazo' in public_message('Prazo de preparação esgotado antes de o console ficar pronto. Último andamento: ' + job.message).lower()
    text = _job(job)['message'] + ' Última falha: Sem imagem do console dentro do prazo.'
    assert 'pode estar ocupado' in public_message(text)


def test_remaining_duration_ignores_agent_wall_clock_and_running_identity(clock, monkeypatch):
    monkeypatch.setattr('consoleagent.runtime.time.time', lambda: 9999999999.0)
    link = FakeLink()
    rt = make(link, clock)
    _stub_open(monkeypatch, rt)
    target = Target(console_id='c1', route='internet_psn', host=None, platform='PS5',
                    identifier='ps5', nickname='ps5', psn_account_id='acc')
    game = {'slug': 'jogo', 'title': 'Jogo', 'reservation_id': 'r1', 'preparation_remaining_seconds': 180}
    first = rt.start_job(target, 'prepare', game, wait=5)
    assert first.state == 'ok', first.message
    assert rt._identity(target, 'prepare', game) == rt._identity(
        target, 'prepare', {**game, 'preparation_remaining_seconds': 10})


def test_ready_paid_preparation_recovers_after_initial_deadline(clock, monkeypatch):
    link = FakeLink()
    rt = make(link, clock)
    _stub_open(monkeypatch, rt)
    target = Target(console_id='c1', route='internet_psn', host=None, platform='PS5',
                    identifier='ps5', nickname='ps5', psn_account_id='acc')
    game = {'slug': 'jogo', 'title': 'Jogo', 'reservation_id': 'r1', 'preparation_remaining_seconds': 10}
    first = rt.start_job(target, 'prepare', game, wait=5)
    assert first.state == 'ok', first.message
    link.stop()
    clock.now += 20
    recovered = rt.start_job(target, 'connect', wait=5)
    assert recovered.state == 'ok', recovered.message
    assert recovered.reservation_id == 'r1'
    assert link.starts == 2


def test_polling_with_new_remaining_duration_does_not_restart_or_extend_job(clock, monkeypatch):
    import threading
    rt = make(FakeLink(), clock)
    entered, release = threading.Event(), threading.Event()
    def running(target, job, *args):
        entered.set()
        release.wait(5)
    monkeypatch.setattr(rt, '_run', running)
    target = Target(console_id='c1', route='internet_psn', host=None, platform='PS5',
                    identifier='ps5', nickname='ps5', psn_account_id='acc')
    game = {'slug': 'jogo', 'reservation_id': 'r1', 'preparation_remaining_seconds': 120}
    try:
        first = rt.start_job(target, 'prepare', game, wait=0)
        assert entered.wait(1)
        clock.now += 10
        repeated = rt.start_job(target, 'prepare', {**game, 'preparation_remaining_seconds': 110}, wait=0)
        assert repeated is first
        assert repeated.started == 1000
        assert repeated.preparation_game['preparation_remaining_seconds'] == 120
        assert not first.cancelled.is_set()
        other = rt.start_job(target, 'prepare', {**game, 'reservation_id': 'r2'}, wait=0)
        assert other is not first and other.step == 'ocupado'
        assert first.reservation_id == 'r1' and not first.cancelled.is_set()
    finally:
        release.set()
        first.thread.join(5)


def test_next_reservation_takes_over_ready_unused_prepare(clock, monkeypatch):
    from test_recognize_reuse import _target
    link = FakeLink()
    rt = make(link, clock)
    _stub_open(monkeypatch, rt)
    first = rt.start_job(_target(), 'prepare', {'slug': 'jogo', 'reservation_id': 'r1'}, wait=5)
    assert first.state == 'ok', first.message
    rt.retire_session('s-no-show')
    second = rt.start_job(_target(), 'prepare', {'slug': 'jogo', 'reservation_id': 'r2'}, wait=5)
    assert (second.state, second.step) == ('ok', 'pronto'), second.message


def test_remaining_duration_decreases_until_backend_dispatch(monkeypatch):
    from datetime import datetime, timedelta, timezone
    from types import SimpleNamespace
    from app.services import preparation
    now = datetime(2026, 1, 1, tzinfo=timezone.utc)
    monkeypatch.setattr(preparation.timeutil, 'now', lambda: now)
    monkeypatch.setattr(preparation.profile_guard, 'require_prepared', lambda *args: None)
    monkeypatch.setattr(preparation, '_persist_attempt', lambda *args: 'pending')
    seen = []
    adapter = SimpleNamespace(prepare_console=lambda ref, payload: seen.append(payload) or SimpleNamespace())
    payload = {'reservation_id': 'r1', '_preparation_deadline': now + timedelta(seconds=27)}
    assert preparation._execute_attempt('r1', {}, adapter, object(), payload, ('p1', 1)) == 'pending'
    assert seen[0]['preparation_remaining_seconds'] == 27
    assert '_preparation_deadline' not in seen[0]


def test_claim_carries_actual_reservation_limit(monkeypatch):
    from datetime import datetime, timedelta, timezone
    from types import SimpleNamespace
    from app.services import launch_scripts, preparation, psapp_flow
    now = datetime(2026, 1, 1, tzinfo=timezone.utc)
    end = now + timedelta(seconds=50)
    reservation = {'id': 'r1', 'console_id': 'c1', 'status': 'confirmed', 'starts_at': now,
                   'ends_at': end, 'game_id': 'g1', 'code': 'R'}
    prep = {'id': 'p1', 'status': 'pending', 'attempts': 0, 'last_message': ''}
    class Connection:
        def execute(self, sql, args=()):
            if 'select console_id, rescheduled_from from reservations' in sql:
                row = {'console_id': 'c1', 'rescheduled_from': None}
            elif 'select * from reservations' in sql:
                row = reservation
            elif 'returning attempts' in sql:
                row = {'attempts': 1}
            elif 'select id, slug, title from games' in sql:
                row = {'id': 'g1', 'slug': 'jogo'}
            else:
                row = None
            return SimpleNamespace(fetchone=lambda: row)
    monkeypatch.setattr(preparation.maintenance, 'lock', lambda *a, **kw: None)
    monkeypatch.setattr(preparation, '_row', lambda *a: prep)
    monkeypatch.setattr(preparation, 'grace', lambda *a: timedelta(minutes=3))
    monkeypatch.setattr(preparation, 'lead', lambda *a: timedelta(minutes=1))
    monkeypatch.setattr(preparation, '_console_busy', lambda *a: False)
    monkeypatch.setattr(preparation, 'blocked_by_maintenance', lambda *a: False)
    monkeypatch.setattr(psapp_flow, 'require_console_link', lambda *a: None)
    monkeypatch.setattr(preparation, 'console_ref', lambda *a: SimpleNamespace(method='test', settings={}))
    monkeypatch.setattr(preparation.profile_guard, 'enabled', lambda *a: False)
    monkeypatch.setattr(launch_scripts, 'game_payload', lambda *a: {'slug': 'jogo'})
    monkeypatch.setattr(preparation, 'get_adapter', lambda *a: SimpleNamespace(timeout=5))
    monkeypatch.setattr(preparation.agent_audit, 'record', lambda *a, **kw: None)
    result = preparation._claim(Connection(), 'r1', now)
    assert result[3]['_preparation_deadline'] == end


def test_backend_forwards_deadline_to_agent(monkeypatch):
    from types import SimpleNamespace
    from app.gamebridge.agent_client import DirectRemotePlayAdapter
    adapter = DirectRemotePlayAdapter()
    monkeypatch.setattr(adapter, '_announces', lambda *args: True)
    sent = []
    def call(ref, action, payload):
        sent.append(payload)
        return {'ok': False, 'message': 'preparando', 'state': 'connecting', 'data': {}}
    monkeypatch.setattr(adapter, '_call', call)
    adapter.prepare_console(SimpleNamespace(settings={}), {'reservation_id': 'r1', 'preparation_remaining_seconds': 1234.0})
    assert sent[0]['game']['preparation_remaining_seconds'] == 1234.0
    assert sent[0]['game']['reservation_id'] == 'r1'


@pytest.mark.parametrize('supported', [False, True])
def test_budget_only_sent_to_agents_that_announce_capability(monkeypatch, supported):
    from types import SimpleNamespace
    from app.gamebridge.agent_client import DirectRemotePlayAdapter
    adapter = DirectRemotePlayAdapter()
    sent = []
    monkeypatch.setattr(adapter, '_announces', lambda ref, capability: supported and capability == 'preparation_budget_v1')
    monkeypatch.setattr(adapter, '_call', lambda ref, action, payload: sent.append(payload) or
                        {'ok': False, 'message': 'preparando', 'state': 'connecting', 'data': {}})
    ref = SimpleNamespace(settings={})
    for duration in (120, 117):
        adapter.prepare_console(ref, {'slug': 'jogo', 'reservation_id': 'r1',
                                      'preparation_remaining_seconds': duration})
    if supported:
        assert [x['game']['preparation_remaining_seconds'] for x in sent] == [120, 117]
    else:
        # A identidade do agente anterior inclui todas as chaves de game exceto reservation_id.
        assert sent[0]['game'] == sent[1]['game']
        assert 'preparation_remaining_seconds' not in sent[0]['game']


def test_legacy_api_without_budget_does_not_probe_new_capability(monkeypatch):
    from types import SimpleNamespace
    from app.gamebridge.agent_client import DirectRemotePlayAdapter
    adapter = DirectRemotePlayAdapter()
    def unexpected(*args):
        raise AssertionError('campo ausente não exige sonda')
    monkeypatch.setattr(adapter, '_announces', unexpected)
    monkeypatch.setattr(adapter, '_call', lambda *args: {'ok': False, 'message': 'preparando', 'data': {}})
    adapter.prepare_console(SimpleNamespace(settings={}), {'slug': 'jogo', 'reservation_id': 'r1'})


@pytest.mark.parametrize('capabilities, expected', [([], False), (None, False), (['preparation_budget_v1'], True)])
def test_capability_probe_requires_explicit_valid_announcement(monkeypatch, capabilities, expected):
    from types import SimpleNamespace
    from app.gamebridge import agent_client
    adapter = agent_client.DirectRemotePlayAdapter()
    sent = []
    monkeypatch.setattr(adapter, '_check', lambda ref: None)
    monkeypatch.setattr(agent_client.endpoint_http, 'get', lambda *args, **kwargs:
                        SimpleNamespace(status_code=200, json=lambda: {'capabilities': capabilities}))
    monkeypatch.setattr(adapter, '_call', lambda ref, action, payload: sent.append(payload) or
                        {'ok': False, 'message': 'preparando', 'data': {}})
    ref = SimpleNamespace(settings={}, agent_endpoint='http://agente.invalid', agent_token='ficticio')
    adapter.prepare_console(ref, {'reservation_id': 'r1', 'preparation_remaining_seconds': 10})
    assert ('preparation_remaining_seconds' in sent[0]['game']) is expected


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
    job = Job('prepare', 'jogo', started=clock.now, reservation_id='r1', preparation_game={'preparation_remaining_seconds': 10})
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
              preparation_game={'preparation_remaining_seconds': 0})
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
    job = Job('prepare', 'jogo', started=clock.now, reservation_id='r1', preparation_game={'preparation_remaining_seconds': 300})
    target = Target(console_id='c1', route='internet_psn', host=None, platform='PS5',
                    identifier='ps5', nickname='ps5', psn_account_id='acc')
    rt._bringup(target, job)
    assert link.starts == 3
    assert sum(clock.sleeps) == 135
