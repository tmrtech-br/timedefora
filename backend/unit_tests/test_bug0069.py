"""Bloqueio cloud sem banco, rede ou console."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from app.gamebridge.contract import AdapterResult
from app.services import preparation
import pytest


@pytest.mark.parametrize('deadline_expired', [False, True])
def test_finish_preserves_cloud_quarantine_and_claim_does_not_resubmit(monkeypatch, deadline_expired):
    now = datetime(2026, 12, 3, 18, tzinfo=timezone.utc)
    until = now + timedelta(minutes=10)
    r = dict(id='r', code='R', console_id='c', status='confirmed', starts_at=now, game_id='g', rescheduled_from=None)
    p = dict(id='p', status='pending', last_message='', attempt_until=None)
    writes = []
    notices = []
    failures = []

    class Conn:
        def execute(self, sql, args=None):
            if sql == 'select key, value from global_settings':
                return SimpleNamespace(fetchall=lambda: [])  # PS App desabilitado por padrão.
            if sql.startswith('update console_preparations set last_message='):
                writes.append(args)
                p.update(last_message=args[0], attempt_until=args[1])
            if 'from reservations where id=' in sql:
                return SimpleNamespace(fetchone=lambda: r)
            if 'from consoles where id=' in sql:
                return SimpleNamespace(fetchone=lambda: {'id': 'c'})
            if 'agent_cleanup_pending' in sql:
                return SimpleNamespace(fetchone=lambda: None)
            if 'from console_preparations p join reservations' in sql:
                return SimpleNamespace(fetchone=lambda: p if p['attempt_until'] > now else None)
            if 'attempts=attempts+1' in sql:
                raise AssertionError('preparo reenviado durante bloqueio')
            return SimpleNamespace(fetchone=lambda: None)

    monkeypatch.setattr(preparation.agent_capacity, 'for_console', lambda *a: None)
    monkeypatch.setattr(preparation, 'console_ref', lambda *a: SimpleNamespace(settings={}))
    monkeypatch.setattr(preparation, 'deadline', lambda *a: now + timedelta(minutes=3))
    monkeypatch.setattr(preparation, 'blocked_by_maintenance', lambda *a: False)
    monkeypatch.setattr(preparation.maintenance, 'lock', lambda *a, **kw: None)
    monkeypatch.setattr(preparation, '_row', lambda *a: p)
    monkeypatch.setattr(preparation, 'lead', lambda *a: timedelta(minutes=5))
    monkeypatch.setattr(preparation, '_console_busy', lambda *a: False)
    monkeypatch.setattr(preparation, 'notify_staff', lambda *a, **kw: notices.append(a[2]))
    monkeypatch.setattr(preparation, '_fail', lambda *a, **kw: failures.append(kw))
    if deadline_expired:
        monkeypatch.setattr(preparation, 'deadline', lambda *a: now)
    res = AdapterResult(ok=False, simulated=False, message='falhou', data={'cloud_launch': 'unconfirmed',
                                                        'cloud_blocked_until': until.timestamp()})
    assert preparation._finish(Conn(), r, p, SimpleNamespace(simulated=False), res, None, now) == ('failed' if deadline_expired else 'pending')
    assert p['attempt_until'] == until
    assert 'tentativas automáticas suspensas' in p['last_message']
    assert '03/12/2026 às 15:10' in p['last_message']
    assert until.isoformat() not in p['last_message']
    if deadline_expired:
        assert failures == [{'completed_attempt': False}]
    else:
        # Um console ocupado não pode apagar o marcador persistido da pausa cloud.
        monkeypatch.setattr(preparation, '_console_busy', lambda *a: True)
        assert preparation._claim(Conn(), 'r', now) == 'pending'
        assert len(writes) == 1
        monkeypatch.setattr(preparation, '_console_busy', lambda *a: False)
        for _ in range(4):
            assert preparation._claim(Conn(), 'r', now) == 'pending'
        assert len(writes) == 1
        # Outra reserva/jogo do mesmo console herda o prazo, sem novo envio.
        other = dict(id='p2', status='pending', last_message='', attempt_until=None)
        monkeypatch.setattr(preparation, '_row', lambda *a: other)
        r.update(id='r2', game_id='g2')
        assert preparation._claim(Conn(), 'r2', now) == 'pending'
        assert writes[-1] == (p['last_message'], until, 'p2')
    assert len(notices) == 1 and '03/12/2026 às 15:10' in notices[0]['detalhe']


def test_pause_expires_and_does_not_confuse_running_attempt():
    now = datetime(2026, 12, 3, tzinfo=timezone.utc)
    p = dict(status='pending', last_message=preparation.CLOUD_PAUSED, attempt_until=now + timedelta(seconds=1))
    assert preparation.cloud_pause_until(p, now) == p['attempt_until']
    assert preparation.cloud_pause_until(p, p['attempt_until']) is None
    assert preparation.cloud_pause_until({**p, 'last_message': 'Em andamento'}, now) is None


@pytest.mark.parametrize('reservation_minutes, ends_before_release', [(30, False), (5, True)])
def test_waiting_room_exposes_pause_without_scheduling_prepare(monkeypatch, reservation_minutes, ends_before_release):
    from contextlib import contextmanager
    from fastapi import BackgroundTasks
    from app.routers import play
    from app.services import consoles
    now = datetime(2026, 12, 3, 18, tzinfo=timezone.utc)
    until = now + timedelta(minutes=10)
    r = dict(id='r', user_id='u', console_id='c', game_id='g', status='confirmed', starts_at=now,
             ends_at=now + timedelta(minutes=reservation_minutes))
    prep = dict(status='pending', last_message=preparation.CLOUD_PAUSED, created_at=now, attempt_until=until)
    @contextmanager
    def tx():
        yield object()
    def one(conn, sql, args):
        if 'from reservations' in sql:
            return r
        if 'console_preparations' in sql:
            return prep
        return None
    monkeypatch.setattr(play, 'tx', tx)
    monkeypatch.setattr(play, 'one', one)
    monkeypatch.setattr(play.timeutil, 'now', lambda: now)
    monkeypatch.setattr(play, '_reservation_view', lambda *a: {})
    def public_queue(conn, console_id, viewer_id, *, game_id):
        assert (console_id, viewer_id, game_id) == ('c', 'u', 'g')
        return []
    monkeypatch.setattr(play.scheduling, 'public_queue', public_queue)
    monkeypatch.setattr(play.recovery, 'eligibility', lambda *a: None)
    monkeypatch.setattr(consoles, 'console_ref', lambda *a: SimpleNamespace(settings={}, platform_code='PS5'))
    monkeypatch.setattr(preparation, 'deadline', lambda *a: now + timedelta(minutes=3))
    background = BackgroundTasks()
    result = play.waiting_room('r', background, SimpleNamespace(user_id='u'))
    assert result['preparation']['status'] == 'blocked'
    assert result['preparation']['retry_at'] == until.isoformat()
    assert result['preparation']['ends_before_release'] is ends_before_release   # MEL-0070
    message = result['preparation']['message']
    # MEL-0070: texto aprovado pelo dono, com o horário local (HH:MM) em que o botão volta.
    assert message == ('O console está em uma pausa de segurança até 15:10. '
                       'Tentar antes desse horário não funciona. O botão volta sozinho.')
    assert 'unconfirmed' not in message and until.isoformat() not in message
    assert not result['can_join'] and background.tasks == []
    assert result['spectator']['configured'] is False
    assert result['spectator']['broadcast_allowed'] is False
    assert result['spectator']['enabled'] is False


def test_public_cloud_pause_never_exposes_old_raw_message():
    raw = f'{preparation.CLOUD_PAUSED} até 2026-12-03T18:10:00+00:00 token=segredo'
    message = preparation.public_message(raw)
    assert 'pausa de segurança' in message
    assert 'A equipe foi avisada' in message
    assert 'segredo' not in message and '2026-12-03T' not in message


def test_cloud_pause_staff_message_keeps_verification_instruction():
    until = datetime(2026, 12, 3, 18, 10, tzinfo=timezone.utc)
    staff_msg = preparation._cloud_pause_message(until)
    assert 'Não foi possível confirmar se o jogo abriu no PS5.' in staff_msg
    assert 'A equipe deve verificar a tela do console.' in staff_msg
    assert '03/12/2026 às 15:10' in staff_msg


def test_public_cloud_pause_uses_local_date_across_midnight():
    until = datetime(2026, 12, 5, 1, 10, tzinfo=timezone.utc)
    message = preparation.public_message(preparation.CLOUD_PAUSED, retry_at=until)
    assert 'até 22:10.' in message
