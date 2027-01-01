from datetime import datetime, timedelta, timezone

import pytest
from app.services import agent_capacity as capacity
from app.core.errors import AppError

NOW = datetime(2026, 12, 2, 8, tzinfo=timezone.utc)


def test_diagnostico_nao_consulta_ofertas(monkeypatch):
    monkeypatch.setattr(capacity, 'for_console', lambda conn, cid: 'agent')
    monkeypatch.setattr(capacity.timeutil, 'now', lambda: NOW)
    seen = []
    monkeypatch.setattr(capacity, 'require_runtime_slot', lambda *args: seen.append(args))
    monkeypatch.setattr(capacity, 'report', lambda *a, **k: pytest.fail('ofertas não devem bloquear diagnóstico'))
    capacity.require_diagnostic_slot(object(), 'console')
    assert seen[0][1:] == ('console', NOW, NOW + timedelta(minutes=20))


def test_oferta_nao_garante_vaga(monkeypatch):
    monkeypatch.setattr(capacity, 'report', lambda *a, **k: pytest.fail('ofertas não devem ser validadas'))
    monkeypatch.setattr(capacity, 'lock_agent', lambda *a: 1)
    monkeypatch.setattr(capacity, 'get_settings', lambda *a: {})
    monkeypatch.setattr(capacity.maintenance, 'preparation_margin', lambda *a: timedelta())
    monkeypatch.setattr(capacity, 'all_', lambda *a: [])
    capacity.validate(object(), 'agent', candidate='console')


def test_transferencia_considera_reservas_do_candidato(monkeypatch):
    monkeypatch.setattr(capacity, 'lock_agent', lambda *a: 1)
    monkeypatch.setattr(capacity, 'get_settings', lambda *a: {})
    monkeypatch.setattr(capacity.maintenance, 'preparation_margin', lambda *a: timedelta())
    monkeypatch.setattr(capacity.timeutil, 'now', lambda: NOW)
    rows = [dict(console_id=code, code=code, starts_at=NOW, blocked_until=NOW + timedelta(hours=1)) for code in ('A', 'B')]
    monkeypatch.setattr(capacity, 'all_', lambda *a: rows)
    with pytest.raises(AppError) as err:
        capacity.validate(object(), 'agent', candidate='B')
    assert err.value.code == 'agent_capacity'


def test_reducao_considera_reservas_reais(monkeypatch):
    monkeypatch.setattr(capacity.timeutil, 'now', lambda: NOW)
    monkeypatch.setattr(capacity, 'lock_agent', lambda *a: 4)
    monkeypatch.setattr(capacity, 'get_settings', lambda *a: {})
    monkeypatch.setattr(capacity.maintenance, 'preparation_margin', lambda *a: timedelta())
    rows = [dict(code=code, starts_at=NOW, blocked_until=NOW + timedelta(hours=1)) for code in ('A', 'B')]
    monkeypatch.setattr(capacity, 'all_', lambda *a: rows)
    with pytest.raises(AppError) as err:
        capacity.validate(object(), 'agent', capacity=1)
    assert err.value.code == 'agent_capacity'
    capacity.validate(object(), 'agent', capacity=2)


def test_continuacao_nao_antecipa_quando_agente_cheio(monkeypatch):
    from app.services import sessions

    r1 = dict(id='r1', game_id='g', starts_at=NOW - timedelta(hours=1), blocked_until=NOW + timedelta(minutes=10))
    r2 = dict(id='r2', game_id='g', console_id='console', starts_at=NOW + timedelta(minutes=5),
              ends_at=NOW + timedelta(minutes=35), blocked_until=NOW + timedelta(minutes=40))

    class Result:
        def __init__(self, row): self.row = row
        def fetchone(self): return self.row

    class Conn:
        def execute(self, query, args):
            if "status='confirmed'" in query and 'for update' in query: return Result(r2)
            if 'select * from reservations where id=' in query: return Result(r1)
            if 'select * from reservations where user_id=' in query: return Result(r2)
            if 'select id from consoles' in query: return Result({'id': 'console'})
            if 'pg_try_advisory_xact_lock' in query: return Result({'acquired': True})
            pytest.fail('não deve alterar a reserva quando o agente está cheio')

    monkeypatch.setattr(sessions.scheduling, 'runtime_slot_available', lambda *args, **kwargs: False)
    monkeypatch.setattr(sessions.agent_capacity, 'for_console', lambda *args: 'agent')
    monkeypatch.setattr(sessions.agent_capacity, 'lock_agent', lambda *args: None)
    s = dict(user_id='u', console_id='console', reservation_id='r1')
    assert sessions._continue_with_next(Conn(), s, NOW) is None


def test_faixas_removem_trechos_lotados():
    from app.services.scheduling import _subtract_intervals
    t = lambda minutes: NOW + timedelta(minutes=minutes)
    assert _subtract_intervals(t(0), t(60), [(t(10), t(20)), (t(15), t(30)), (t(50), t(70))]) == [(t(0), t(10)), (t(30), t(50))]


def test_projecao_ignora_horarios_fora_da_oferta_do_candidato():
    bands = [
        {'starts_at': NOW, 'ends_at': NOW + timedelta(hours=1), 'consoles': ['A', 'B']},
        {'starts_at': NOW + timedelta(hours=1), 'ends_at': NOW + timedelta(hours=2), 'consoles': ['A', 'C']},
        {'starts_at': NOW + timedelta(hours=2), 'ends_at': NOW + timedelta(hours=3), 'consoles': ['C']},
    ]
    result = capacity.candidate_offer_bands({'intervals': bands}, 'C')
    assert [row['offered'] for row in result] == [1, 0]
    assert all('C' in row['consoles'] for row in result)


def test_continuacao_nao_aguarda_agente_em_uso(monkeypatch):
    from app.services import sessions
    r1 = dict(id='r1', game_id='g', starts_at=NOW - timedelta(hours=1), blocked_until=NOW + timedelta(minutes=10))
    r2 = dict(id='r2', game_id='g', console_id='console', starts_at=NOW + timedelta(minutes=5),
              ends_at=NOW + timedelta(minutes=35), blocked_until=NOW + timedelta(minutes=40))
    class Result:
        def __init__(self, row): self.row = row
        def fetchone(self): return self.row
    class Conn:
        def execute(self, query, args):
            if 'select * from reservations where id=' in query: return Result(r1)
            if 'select * from reservations where user_id=' in query: return Result(r2)
            if 'select id from consoles' in query:
                assert 'skip locked' in query
                return Result({'id': 'console'})
            if 'pg_try_advisory_xact_lock' in query: return Result({'acquired': False})
            pytest.fail('não deve aguardar o agente nem alterar a reserva')
    monkeypatch.setattr(sessions.agent_capacity, 'for_console', lambda *args: 'agent')
    assert sessions._continue_with_next(Conn(), dict(user_id='u', console_id='console', reservation_id='r1'), NOW) is None


def test_worker_isola_sessoes_e_continua_apos_falha(monkeypatch):
    from contextlib import contextmanager
    from app import worker
    events = []
    class Result:
        def fetchall(self): return [{'id': 'a'}, {'id': 'b'}, {'id': 'c'}]
    class Conn:
        def execute(self, *args): return Result()
    @contextmanager
    def transaction():
        events.append('begin')
        try:
            yield Conn()
        except Exception:
            events.append('rollback')
            raise
        else:
            events.append('commit')
    def end(conn, now, **kwargs):
        item = kwargs.get('session_id')
        events.append(item or 'pendentes')
        if item == 'b': raise RuntimeError('falha sintética')
        return 1
    monkeypatch.setattr(worker, 'tx', transaction)
    monkeypatch.setattr(worker, '_end_expired_sessions', end)
    monkeypatch.setattr(worker.preparation, 'notify_staff', lambda *args, **kwargs: events.append('alerta'))
    assert worker._end_expired_sessions_isolated(NOW) == 3
    assert events == ['begin', 'commit', 'begin', 'a', 'commit', 'begin', 'b', 'rollback', 'begin', 'alerta', 'commit',
                      'begin', 'c', 'commit', 'begin', 'pendentes', 'commit']
