"""BUG-0042: relógio controlado, somente unidades sem banco."""
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock

import pytest
from app.core import timeutil

NOW = datetime(2026, 12, 2, tzinfo=timezone.utc)

@pytest.fixture(autouse=True)
def freeze():
    timeutil.set_now(NOW)
    yield
    timeutil.set_now(None)


@pytest.mark.parametrize('result,expected', [('erro_confirmado', False), ('ok', True), ('inconclusivo', None), (None, None)])
def test_only_confirmed_agent_evidence_changes_clock(result, expected):
    from app.services.console_error_guard import billing_status
    data = {'session_id': 's', 'session_active': True, 'streaming': True,
            'console_error': {'result': result, 'seconds': 8}}
    status = billing_status(data, 's')
    assert (None if status is None else status['streaming']) is expected
    if status:
        assert status['outages'] == []
        assert status['seconds_without_video'] == 8
    assert billing_status({**data, 'session_id': 'other'}, 's') is None


def test_screenshot_access_requires_staff_even_for_owner():
    from app.services.console_error_guard import evidence_visible
    row = {'staff_only': True, 'expires_at': NOW + timedelta(minutes=5)}
    assert not evidence_visible(row, False)
    assert evidence_visible(row, True)
    timeutil.set_now(NOW + timedelta(minutes=5))
    assert not evidence_visible(row, True)


def test_default_is_disabled():
    from app.services.settings_store import DEFAULTS
    assert DEFAULTS['console_error_guard_enabled'] is False


@pytest.mark.parametrize('lock', [False, True])
@pytest.mark.parametrize('player_count', [0, 2, 3])
def test_private_evidence_does_not_consume_player_attachment_limit(monkeypatch, lock, player_count):
    from types import SimpleNamespace
    from app.routers import play
    from app.core.errors import AppError
    limit = play.support_attachments.MAX_ATTACHMENTS_PER_TICKET
    assert limit == 3
    rows = [{'staff_only': False, 'purged_at': None} for _ in range(player_count)]
    rows += [{'staff_only': True, 'purged_at': None} for _ in range(limit)]
    rows += [{'staff_only': False, 'purged_at': NOW}]

    def one(conn, sql, params):
        if 'count(*)' in sql:
            return {'n': sum(row['purged_at'] is None and
                             (not row['staff_only'] if 'not staff_only' in sql.lower() else True)
                             for row in rows)}
        return dict(id='ticket', user_id='owner', hidden_by_user_at=None, status='open')

    monkeypatch.setattr(play, 'one', one)
    validate = lambda: play._validate_ticket_for_attachment(
        Mock(), 'ticket', None, SimpleNamespace(user_id='owner', is_staff=False), lock=lock)
    if player_count >= limit:
        with pytest.raises(AppError) as exc:
            validate()
        assert exc.value.code == 'attachment_limit'
    else:
        validate()


@pytest.mark.parametrize('result,pauses', [('inconclusivo', False), ('erro_confirmado', True), ('ok', True)])
def test_api_routes_agent_observation_to_existing_ledger(monkeypatch, result, pauses):
    from contextlib import nullcontext
    from app.services import console_reconnect as r, console_error_guard as guard
    conn = Mock()
    session = dict(id='s', user_id='u', status='active', profile_guard_enabled=False, console_observed_at=None)
    monkeypatch.setattr(r, 'tx', lambda: nullcontext(conn))
    monkeypatch.setattr(r, 'lock_session', lambda *a, **k: session)
    monkeypatch.setattr(r, 'get_settings', lambda c: {'console_error_guard_enabled': True})
    report = Mock()
    monkeypatch.setattr(guard, 'report_inconclusive', report)
    apply = Mock()
    monkeypatch.setattr(r, '_apply_status', apply)
    data = dict(session_id='s', session_active=True, streaming=True,
                console_error=dict(result=result, seconds=4))
    r.apply_console_status('s', data, NOW)
    assert apply.called is pauses
    if pauses:
        assert apply.call_args.args[1]['streaming'] is (result == 'ok')
    # A declaração de outra sessão não tem efeito mesmo que diga erro confirmado.
    apply.reset_mock()
    r.apply_console_status('s', {**data, 'session_id': 'forged'}, NOW)
    apply.assert_not_called()


@pytest.mark.parametrize('result', ['ok', 'inconclusivo'])
def test_guest_loss_reaches_ledger_with_error_guard(monkeypatch, result):
    from contextlib import nullcontext
    from app.services import console_reconnect as r, console_error_guard as guard
    conn = Mock()
    conn.execute.return_value.fetchone.return_value = {'player_count': 2}
    session = dict(id='s', reservation_id='r', user_id='u', status='active',
                   profile_guard_enabled=False, console_observed_at=None)
    monkeypatch.setattr(r, 'tx', lambda: nullcontext(conn))
    monkeypatch.setattr(r, 'lock_session', lambda *a, **k: session)
    monkeypatch.setattr(r, 'get_settings', lambda c: {'console_error_guard_enabled': True})
    monkeypatch.setattr(guard, 'report_inconclusive', Mock())
    apply = Mock()
    monkeypatch.setattr(r, '_apply_status', apply)
    data = dict(session_id='s', session_active=True, streaming=False,
                guest_seat_state='lost', guest_lost_seconds=12,
                console_error=dict(result=result, seconds=0))
    r.apply_console_status('s', data, NOW)
    assert apply.call_args.args[1]['streaming'] is False
    assert apply.call_args.args[1]['seconds_without_video'] == 12


@pytest.mark.parametrize('result', ['inconclusivo', None])
def test_recovered_multiplayer_seat_does_not_depend_on_screen_result(result):
    from app.services.console_error_guard import billing_status
    data = {'session_id': 's', 'session_active': True, 'streaming': True,
            'guest_seat_state': 'active', 'seconds_without_video': 0,
            'console_error': {'result': result, 'seconds': 0}}
    assert billing_status(data, 's', multiplayer=True, guest_recovery=True)['streaming'] is True


def test_confirmed_console_error_still_overrides_recovered_guest():
    from app.services.console_error_guard import billing_status
    data = {'session_id': 's', 'session_active': True, 'streaming': True,
            'guest_seat_state': 'active', 'seconds_without_video': 0,
            'console_error': {'result': 'erro_confirmado', 'seconds': 10}}
    assert billing_status(data, 's', multiplayer=True, guest_recovery=True)['streaming'] is False


@pytest.mark.parametrize('result', ['inconclusivo', None])
def test_recovered_guest_reaches_console_ledger_with_error_guard(monkeypatch, result):
    from contextlib import nullcontext
    from app.services import console_reconnect as reconnect, console_error_guard as guard
    conn = Mock()
    conn.execute.return_value.fetchone.return_value = {'player_count': 2}
    session = dict(id='s', reservation_id='r', user_id='u', status='active',
                   profile_guard_enabled=False, console_observed_at=None, console_down_since=NOW-timedelta(seconds=20))
    monkeypatch.setattr(reconnect, 'tx', lambda: nullcontext(conn))
    monkeypatch.setattr(reconnect, 'lock_session', lambda *a, **kw: session)
    monkeypatch.setattr(reconnect, 'get_settings', lambda c: {'console_error_guard_enabled': True})
    monkeypatch.setattr(guard, 'report_inconclusive', Mock())
    apply = Mock()
    monkeypatch.setattr(reconnect, '_apply_status', apply)
    reconnect.apply_console_status('s', {'session_id': 's', 'session_active': True, 'streaming': True,
        'guest_seat_state': 'active', 'seconds_without_video': 0,
        'console_error': {'result': result, 'seconds': 0}}, NOW)
    assert apply.call_args.args[1]['streaming'] is True


def test_recovered_guest_closes_outage_after_browser_video_confirmation(monkeypatch):
    from contextlib import nullcontext
    from app.services import console_reconnect as reconnect, console_error_guard as guard, sessions
    conn = Mock()
    since = NOW - timedelta(seconds=20)
    session = dict(id='s', reservation_id='r', user_id='u', status='active',
                   first_connected_at=NOW-timedelta(minutes=2), contract_starts_at=NOW-timedelta(minutes=2),
                   console_down_since=since, console_reconnect_deadline=NOW+timedelta(seconds=30),
                   console_observed_at=None, console_agent_video_at=None, console_video_generation=0,
                   adapter_method='remote_play_native', profile_guard_enabled=False)
    recovered = {**session, 'console_agent_video_at': NOW, 'console_video_generation': 1}
    def execute(sql, params=()):
        if 'select player_count from reservations' in sql:
            row = {'player_count': 2}
        elif "ev.details->>'source'='guest'" in sql:
            row = {'guest': True}
        elif 'update game_sessions set console_agent_video_at=' in sql:
            row = recovered
        else:
            row = None
        return SimpleNamespace(fetchone=lambda: row)
    from types import SimpleNamespace
    conn.execute.side_effect = execute
    monkeypatch.setattr(reconnect, 'tx', lambda: nullcontext(conn))
    monkeypatch.setattr(reconnect, 'lock_session', lambda *a, **kw: session)
    monkeypatch.setattr(reconnect, 'get_settings', lambda c: {'console_error_guard_enabled': True})
    monkeypatch.setattr(reconnect, 'get_adapter', lambda *a: Mock(simulated=False))
    monkeypatch.setattr(reconnect, 'must_release', lambda *a: False)
    monkeypatch.setattr(reconnect, '_screen_check', lambda *a: None)
    monkeypatch.setattr(guard, 'report_inconclusive', Mock())
    ended, credit = Mock(), Mock()
    monkeypatch.setattr(sessions, 'end_session', ended)
    monkeypatch.setattr(reconnect, '_credit_outage', credit)
    reconnect.apply_console_status('s', {'session_id': 's', 'session_active': True, 'streaming': True,
        'guest_seat_state': 'active', 'seconds_without_video': 0,
        'console_error': {'result': 'inconclusivo', 'seconds': 0}}, NOW)
    ended.assert_not_called()
    credit.assert_not_called()
    assert reconnect.finish_player_recovery(conn, recovered, NOW, confirmed=True)
    credit.assert_called_once_with(conn, recovered, NOW)


def test_console_error_then_inconclusive_then_error_never_resumes_guest_session(monkeypatch):
    from contextlib import nullcontext
    from app.services import console_reconnect as reconnect, console_error_guard as guard, sessions
    conn = Mock()
    def execute(sql, params=()):
        row = {'player_count': 2} if 'select player_count' in sql else None
        return SimpleNamespace(fetchone=lambda: row)
    from types import SimpleNamespace
    conn.execute.side_effect = execute
    s = dict(id='s', reservation_id='r', user_id='u', status='active',
             profile_guard_enabled=False, console_observed_at=None, console_down_since=NOW-timedelta(seconds=40))
    monkeypatch.setattr(reconnect, 'tx', lambda: nullcontext(conn))
    monkeypatch.setattr(reconnect, 'lock_session', lambda *a, **kw: s)
    monkeypatch.setattr(reconnect, 'get_settings', lambda c: {'console_error_guard_enabled': True})
    monkeypatch.setattr(guard, 'report_inconclusive', Mock())
    monkeypatch.setattr(sessions, '_event', Mock())
    apply = Mock()
    monkeypatch.setattr(reconnect, '_apply_status', apply)
    for result in ('erro_confirmado', 'inconclusivo', 'erro_confirmado'):
        reconnect.apply_console_status('s', {'session_id': 's', 'session_active': True, 'streaming': True,
            'guest_seat_state': 'active', 'seconds_without_video': 0,
            'console_error': {'result': result, 'seconds': 0}}, NOW)
    assert apply.call_count == 2
    assert all(call.args[1]['streaming'] is False for call in apply.call_args_list)


def test_disabled_api_preserves_legacy_path(monkeypatch):
    from contextlib import nullcontext
    from app.services import console_reconnect as r
    conn = Mock()
    conn.execute.return_value.fetchone.return_value = {'profile_guard_enabled': False}
    monkeypatch.setattr(r, 'tx', lambda: nullcontext(conn))
    monkeypatch.setattr(r, 'get_settings', lambda c: {'console_error_guard_enabled': False})
    apply = Mock()
    monkeypatch.setattr(r, '_apply_status', apply)
    data = dict(session_id='s', session_active=True, streaming=True)
    r.apply_console_status('s', data, NOW)
    assert apply.call_args.args[1] is data


@pytest.mark.parametrize('seconds,valid', [(True, False), (-1, False), (float('nan'), False), (float('inf'), False), (86401, False), (0, True)])
def test_invalid_agent_duration_never_creates_credit(seconds, valid):
    from app.services.console_error_guard import billing_status
    data = dict(session_id='s', session_active=True, console_error=dict(result='erro_confirmado', seconds=seconds))
    assert (billing_status(data, 's') is not None) is valid


def test_expired_screenshot_is_purged_even_with_open_ticket(monkeypatch):
    from contextlib import nullcontext
    from app.services import support_attachments as a
    conn = Mock()
    monkeypatch.setattr(a, 'tx', lambda: nullcontext(conn))
    monkeypatch.setattr(a, 'get_settings', lambda c: {})
    query = Mock(return_value=[dict(id='a', storage_key='private')])
    monkeypatch.setattr(a, 'all_', query)
    delete = Mock()
    monkeypatch.setattr(a, 'delete_object', delete)
    assert a.purge_expired(NOW) == 1
    assert 'a.expires_at <= %s' in query.call_args.args[1]
    assert query.call_args.args[2][0] == NOW
    delete.assert_called_once_with('private')


def test_failure_offers_choices_without_automatic_refund(monkeypatch):
    from types import SimpleNamespace
    from app.services import sessions, recovery, payments
    conn = Mock()
    conn.execute.return_value.fetchone.return_value = {'title': 'Jogo'}
    conn.execute.return_value.fetchall.return_value = []  # card 449: sem episódio de lotação
    s = dict(id='s', status='active', user_id='u', reservation_id='r', console_id='c', uncredited_seconds=30)
    monkeypatch.setattr(sessions, 'lock_session', lambda *a: s)
    monkeypatch.setattr(sessions, 'used_seconds', lambda *a: 120)
    for name in ('_event', 'incident'):
        monkeypatch.setattr(sessions, name, Mock())
    monkeypatch.setattr(sessions.owner_settlements, 'refresh', Mock())
    for name in ('recompute_queue', 'compact_queue'):
        monkeypatch.setattr(sessions.scheduling, name, Mock())
    monkeypatch.setattr(sessions.notifications, 'notify', Mock())
    refund = Mock(side_effect=AssertionError('estorno automático proibido'))
    monkeypatch.setattr(payments, 'create_refund', refund)
    monkeypatch.setattr(payments, '_request_refund', refund)
    sessions.end_session(conn, s, 'failure')
    sessions.incident.assert_called_once_with(conn, s)
    monkeypatch.setattr(recovery, 'eligibility', lambda *a: dict(minutes=8, refund_cents=800, payment_id=None))
    monkeypatch.setattr(recovery, 'preparation_cleanup_pending', lambda *a: False)
    slot = SimpleNamespace(start=NOW+timedelta(hours=1), console_code='c', console_name='Console', console_id='c')
    game = dict(game_id='g', title='Jogo', slug='jogo', cover_url=None)
    monkeypatch.setattr(recovery.scheduling, 'recovery_queue_slots', lambda *a: [(game, slot)])
    choices = recovery.options(conn, dict(game_id='g'))
    assert choices['refund_cents'] == 800 and choices['minutes'] == 8
    assert choices['same_game'] and choices['suggestions']
    refund.assert_not_called()


@pytest.mark.parametrize('expired', [False, True])
def test_existing_deadline_and_credit_are_used(monkeypatch, expired):
    from app.services import console_reconnect as r, sessions
    conn = Mock()
    session = dict(id='s', status='active', first_connected_at=NOW-timedelta(minutes=5),
                   contract_starts_at=NOW-timedelta(minutes=5), console_down_since=NOW-timedelta(seconds=120),
                   console_reconnect_deadline=NOW if expired else NOW+timedelta(seconds=1),
                   console_observed_at=None, adapter_method='remote_play_native')
    # Main waits for browser video-ready before crediting an open outage.
    session.update(console_agent_video_at=None, console_video_generation=0)
    recovered = {**session, 'console_agent_video_at': NOW, 'console_video_generation': 1}
    conn.execute.return_value.fetchone.return_value = recovered
    monkeypatch.setattr(r, 'lock_session', lambda *a, **k: session)
    monkeypatch.setattr(r, 'get_adapter', lambda *a: Mock(simulated=False))
    monkeypatch.setattr(r, 'must_release', lambda *a: False)
    end, credit = Mock(), Mock()
    monkeypatch.setattr(sessions, 'end_session', end)
    monkeypatch.setattr(r, '_credit_outage', credit)
    status = dict(session_id='s', session_active=True, streaming=not expired, seconds_without_video=120)
    assert r._apply_status('s', status, NOW, existing_conn=conn)
    if expired:
        end.assert_called_once_with(conn, session, 'failure')
        credit.assert_not_called()
    else:
        credit.assert_not_called()
        assert r.finish_player_recovery(conn, recovered, NOW, confirmed=True)
        credit.assert_called_once_with(conn, recovered, NOW)
        end.assert_not_called()


def test_evidence_storage_is_sanitized_private_and_notified_only_to_staff(monkeypatch):
    from contextlib import nullcontext
    import base64
    from app.services import console_error_guard as g, console_reconnect as r, support_attachments as a, preparation, settings_store
    conn = Mock()
    session = dict(id='s', status='active', user_id='u', reservation_id='r')
    conn.execute.return_value.fetchone.return_value = session
    monkeypatch.setattr(g, 'tx', lambda: nullcontext(conn))
    monkeypatch.setattr(settings_store, 'get_settings', lambda c: {'console_error_guard_enabled': True})
    monkeypatch.setattr(g, '_reported', lambda *a: False)
    monkeypatch.setattr(r, 'lock_session', lambda *a: session)
    monkeypatch.setattr(a, 'validate_and_sanitize_image', lambda raw: (b'sanitized', 'image/png', 'png', 'hash'))
    save = Mock()
    monkeypatch.setattr(a, 'save_object', save)
    inserts = []
    def insert(c, table, fields):
        inserts.append((table, fields))
        return {'id': 'ticket'}
    monkeypatch.setattr(g, 'insert', insert)
    staff = Mock()
    monkeypatch.setattr(preparation, 'notify_staff', staff)
    g.report_inconclusive('s', dict(session_id='s', session_active=True,
        console_error=dict(result='inconclusivo', screenshot=base64.b64encode(b'raw').decode())))
    assert save.call_args.args[1] == b'sanitized'
    attachment = inserts[1][1]
    assert attachment['staff_only'] is True and attachment['expires_at'] == NOW+timedelta(hours=24)
    assert inserts[0][1]['category'] == 'tecnico'
    assert inserts[0][1]['technical_context'].obj == {'console_error_session': 's'}
    assert staff.call_args.args[1] == 'staff_console_diagnostic'
    assert staff.call_args.args[2] == {}


def test_download_denies_player_owner_before_reading_object(monkeypatch):
    from contextlib import nullcontext
    from types import SimpleNamespace
    from app.routers import play
    from app.core.errors import AppError
    conn = Mock()
    row = dict(purged_at=None, staff_only=True, expires_at=NOW+timedelta(hours=24), ticket_user_id='owner')
    monkeypatch.setattr(play, 'tx', lambda: nullcontext(conn))
    monkeypatch.setattr(play, 'one', lambda *a: row)
    read = Mock(side_effect=AssertionError('print lido pelo jogador'))
    monkeypatch.setattr(play.support_attachments, 'read_object', read)
    with pytest.raises(AppError) as exc:
        play.download_ticket_attachment('a', SimpleNamespace(user_id='owner', is_staff=False))
    assert exc.value.status == 404
    read.assert_not_called()


@pytest.mark.parametrize('supports', [False, True])
def test_opt_in_requires_compatible_agent(monkeypatch, supports):
    import httpx
    from app.core import endpoint_http
    from app.gamebridge.agent_client import DirectRemotePlayAdapter
    from app.gamebridge.contract import ConsoleRef, AdapterError
    capabilities = ['strict_pairing_v1'] + (['console_error_guard'] if supports else [])
    monkeypatch.setattr(endpoint_http, 'get', lambda *a, **k: httpx.Response(200, json={'capabilities': capabilities}))
    post = Mock(return_value=httpx.Response(200, json={'ok': True}))
    monkeypatch.setattr(endpoint_http, 'post', post)
    ref = ConsoleRef('s', 'PS4', 'remote_play_direct', agent_endpoint='https://agent.invalid',
                     agent_token='synthetic', settings={'console_error_guard_enabled': True})
    if supports:
        DirectRemotePlayAdapter().get_stream_status(ref, 'session')
        post.assert_called_once()
    else:
        with pytest.raises(AdapterError):
            DirectRemotePlayAdapter().get_stream_status(ref, 'session')
        post.assert_not_called()


def test_inconclusive_reports_staff_even_without_captured_frame(monkeypatch):
    from contextlib import nullcontext
    from app.services import console_error_guard as guard, console_reconnect, preparation, settings_store
    conn = Mock()
    session = dict(id='s', status='active', user_id='u', reservation_id='r')
    conn.execute.return_value.fetchone.return_value = session
    monkeypatch.setattr(guard, 'tx', lambda: nullcontext(conn))
    monkeypatch.setattr(settings_store, 'get_settings', lambda c: {'console_error_guard_enabled': True})
    monkeypatch.setattr(guard, '_reported', lambda *a: None)
    monkeypatch.setattr(console_reconnect, 'lock_session', lambda *a: session)
    insert = Mock(return_value={'id': 'ticket'})
    monkeypatch.setattr(guard, 'insert', insert)
    staff = Mock()
    monkeypatch.setattr(preparation, 'notify_staff', staff)
    guard.report_inconclusive('s', dict(session_id='s', session_active=True, console_error=dict(result='inconclusivo')))
    assert insert.call_count == 1 and insert.call_args.args[1] == 'support_tickets'
    assert staff.call_args.args[1] == 'staff_console_diagnostic'


def test_inconclusive_can_credit_confirmed_closed_history_without_opening_new_pause(monkeypatch):
    from contextlib import nullcontext
    from app.services import console_reconnect as reconnect, console_error_guard as guard
    conn = Mock()
    session = dict(id='s', user_id='u', status='active', profile_guard_enabled=False, console_observed_at=None)
    monkeypatch.setattr(reconnect, 'tx', lambda: nullcontext(conn))
    monkeypatch.setattr(reconnect, 'lock_session', lambda *a, **k: session)
    monkeypatch.setattr(reconnect, 'get_settings', lambda c: {'console_error_guard_enabled': True})
    monkeypatch.setattr(guard, 'report_inconclusive', Mock())
    history = [dict(sequence=1, started_seconds_ago=10, ended_seconds_ago=5)]
    credit = Mock()
    apply = Mock()
    monkeypatch.setattr(reconnect, 'apply_guarded_history', credit)
    monkeypatch.setattr(reconnect, '_apply_status', apply)
    data = dict(session_id='s', session_active=True, console_error=dict(result='inconclusivo', outages=history))
    reconnect.apply_console_status('s', data, NOW)
    credit.assert_called_once_with(conn, session, history, NOW)
    apply.assert_not_called()

@pytest.mark.parametrize('seconds', [40, None, -1, True, '0'])
def test_guest_recovery_requires_zero_console_error_seconds(seconds):
    from app.services.console_error_guard import billing_status
    data = {'session_id': 's', 'session_active': True, 'streaming': True,
            'guest_seat_state': 'active', 'seconds_without_video': 0,
            'console_error': {'result': 'inconclusivo', 'seconds': seconds}}
    assert billing_status(data, 's', multiplayer=True, guest_recovery=True) is None


def test_recovery_worker_logs_location_without_exception_message(monkeypatch, caplog):
    from contextlib import nullcontext
    from app.services import console_reconnect as reconnect, preparation
    conn = Mock()
    conn.execute.return_value.fetchall.return_value = [{'id': 's'}]
    monkeypatch.setattr(reconnect, 'tx', lambda: nullcontext(conn))
    def fail(*args, **kwargs):
        raise ValueError('segredo privado')
    monkeypatch.setattr(reconnect, 'lock_session', fail)
    monkeypatch.setattr(preparation, 'notify_staff', Mock())
    assert reconnect.resolve_console_outages(NOW)
    assert 'test_console_error_guard_unit.py' in caplog.text
    assert 'segredo privado' not in caplog.text
