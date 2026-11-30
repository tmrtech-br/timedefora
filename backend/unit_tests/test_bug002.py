"""Guardas de preparação sem PostgreSQL; os fluxos HTTP ficam nos testes de integração."""
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.services import console_power, preparation


class Result:
    def __init__(self, row=None):
        self.row = row

    def fetchone(self):
        return self.row


def test_pending_payment_never_calls_adapter(monkeypatch):
    now = datetime(2026, 12, 2, 12, tzinfo=timezone.utc)
    calls = []
    class Conn:
        def execute(self, query, args=None):
            if 'select r.*' in query:
                assert "r.status='confirmed'" in query
                return Result()
            if 'from reservations r join games' in query:
                return Result(dict(id='r', console_id='c', starts_at=now,
                                   status='pending_payment', game_id='g', slug='a', title='A'))
            if 'from reservations where console_id' in query:
                return Result()
            raise AssertionError('Caminho de checkout alcançou o hardware')

    @contextmanager
    def tx():
        yield Conn()

    monkeypatch.setattr(console_power, 'tx', tx)
    monkeypatch.setattr(preparation, 'tx', tx)
    monkeypatch.setattr(preparation, 'lead', lambda _: timedelta(minutes=5))
    monkeypatch.setattr(console_power, 'get_settings', lambda _: {'prep_lead_minutes': 5})
    monkeypatch.setattr(console_power.maintenance if hasattr(console_power, 'maintenance') else preparation.maintenance,
                        'status', lambda _: {'state': 'inactive'})
    monkeypatch.setattr(console_power, 'console_ref', lambda *a: SimpleNamespace(method='real'))
    monkeypatch.setattr(console_power, '_busy', lambda *a: False)
    from app.services import launch_scripts
    monkeypatch.setattr(launch_scripts, 'game_payload', lambda *a: {'slug': 'a'})
    def prepare(*a):
        calls.append(True)
        return SimpleNamespace(message='preparando')
    monkeypatch.setattr(console_power, 'get_adapter', lambda _: SimpleNamespace(prepare_console=prepare))
    monkeypatch.setattr(preparation.timeutil, 'now', lambda: now)
    console_power.wake_for_reservation('r')
    assert calls == []


def test_confirmation_refresh_uses_official_lead(monkeypatch):
    now = datetime(2026, 12, 2, 12, tzinfo=timezone.utc)
    calls = []
    class Conn:
        def execute(self, query, args):
            assert args[1] == now + timedelta(minutes=5)
            return Result({'id': 'paid'})

    @contextmanager
    def tx():
        yield Conn()

    monkeypatch.setattr(preparation, 'tx', tx)
    monkeypatch.setattr(preparation, 'lead', lambda _: timedelta(minutes=5))
    monkeypatch.setattr(preparation.timeutil, 'now', lambda: now)
    monkeypatch.setattr(preparation, 'ensure_now', calls.append)
    preparation.refresh_due('paid')
    assert calls == ['paid']


def test_player_clock_compensates_preparation_delay(monkeypatch):
    now = datetime(2026, 12, 2, 12, tzinfo=timezone.utc)
    r = dict(id='r', code='R', starts_at=now, confirmed_at=now,
             ends_at=now + timedelta(minutes=10), blocked_until=now + timedelta(minutes=12))
    writes = []
    class Conn:
        def execute(self, query, args):
            writes.append((query, args))
    monkeypatch.setattr(preparation.scheduling, 'push_queue_after', lambda *a, **kw: None)
    preparation._start_clock(Conn(), r, {'created_at': now}, now + timedelta(seconds=40))
    assert writes[0][1][0] == r['ends_at'] + timedelta(seconds=40)
