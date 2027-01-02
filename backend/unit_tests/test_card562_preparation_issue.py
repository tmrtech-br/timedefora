from app.services import preparation
from app.gamebridge.contract import AdapterError, AdapterResult
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import Mock
from contextlib import contextmanager
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
import pytest


def test_issue_only_for_known_pending_failures():
    assert preparation.public_issue('pending', 'O console demorou para responder (pode estar reconectando).') == 'O serviço que controla o console demorou a responder. Vamos tentar novamente.'
    assert preparation.public_issue('pending', 'Não foi possível falar com o computador que controla o console.') == 'Não foi possível conectar ao serviço que controla o console. Vamos tentar novamente.'
    assert preparation.public_issue('pending', 'Há outro trabalho em andamento neste console.') == 'O console está ocupado. Vamos tentar novamente.'
    assert preparation.public_issue('pending', 'O console pode estar ocupado ou houve uma falha de conexão.') == 'O console não respondeu ou está ocupado. Vamos tentar novamente.'
    assert preparation.public_issue('pending', 'Conectando ao console pelo Remote Play') is None
    assert preparation.public_issue('ready', 'O console demorou para responder') is None
    assert preparation.public_issue('failed', 'O console demorou para responder') is None


def test_issue_does_not_expose_internal_error_details():
    issue = preparation.public_issue('pending', 'O console demorou para responder. token=segredo')
    assert 'segredo' not in issue


def test_retryable_agent_failure_stays_pending_on_repetition(monkeypatch):
    now = datetime(2026, 12, 27, tzinfo=timezone.utc)
    monkeypatch.setattr(preparation.agent_capacity, 'for_console', lambda *a: None)
    monkeypatch.setattr(preparation, 'console_ref', lambda *a: SimpleNamespace(settings={}))
    monkeypatch.setattr(preparation, 'deadline', lambda *a: now + timedelta(minutes=3))
    fail = Mock()
    monkeypatch.setattr(preparation, '_fail', fail)
    conn = Mock()
    error = AdapterError('agent_unreachable', 'O console demorou para responder (pode estar reconectando).')
    for _ in range(2):
        assert preparation._finish(conn, {'console_id': 'c'}, {'id': 'p'}, SimpleNamespace(simulated=False), None, error, now) == 'pending'
    fail.assert_not_called()
    assert conn.execute.call_count == 2


def test_late_prepare_result_is_discarded_after_reservation_cancelled(monkeypatch):
    original = {'console_id': 'c', 'game_id': 'g', 'starts_at': 'start'}
    reservation = {**original, 'status': 'cancelled'}
    prep = {'id': 'p', 'attempts': 1, 'status': 'pending'}
    conn = Mock()
    def execute(sql, *args):
        row = reservation if 'select * from reservations' in sql else prep if 'select * from console_preparations' in sql else None
        return SimpleNamespace(fetchone=lambda: row)
    conn.execute.side_effect = execute
    @contextmanager
    def transaction():
        yield conn
    monkeypatch.setattr(preparation, 'tx', transaction)
    monkeypatch.setattr(preparation.maintenance, 'lock', Mock())
    monkeypatch.setattr(preparation.agent_audit, 'record', Mock())
    finish = Mock()
    monkeypatch.setattr(preparation, '_finish', finish)
    assert preparation._persist_attempt('r', original, None, None, ('p', 1), None, None) == 'discarded'
    finish.assert_not_called()


def test_busy_preparation_never_updates_row_or_revokes_existing_spectators(monkeypatch):
    from app.services import psapp_flow
    now = datetime(2026, 12, 27, tzinfo=timezone.utc)
    r = {'id': 'r', 'console_id': 'c', 'status': 'confirmed', 'starts_at': now, 'code': 'R', 'rescheduled_from': None}
    p = {'id': 'p', 'status': 'pending', 'last_message': 'erro anterior', 'attempt_until': None}
    sql = []
    conn = Mock()
    def execute(statement, *args):
        sql.append(statement)
        row = r if 'from reservations where id=' in statement else None
        return SimpleNamespace(fetchone=lambda: row)
    conn.execute.side_effect = execute
    monkeypatch.setattr(preparation.maintenance, 'lock', Mock())
    monkeypatch.setattr(preparation, '_row', lambda *a: p)
    monkeypatch.setattr(preparation, 'deadline', lambda *a: now + timedelta(minutes=3))
    monkeypatch.setattr(preparation, 'lead', lambda *a: timedelta(minutes=5))
    monkeypatch.setattr(preparation, 'blocked_by_maintenance', lambda *a: False)
    monkeypatch.setattr(preparation, 'console_ref', lambda *a: SimpleNamespace(settings={}))
    barrier = Barrier(2)
    def busy(*args):
        barrier.wait(timeout=5)
        return True
    monkeypatch.setattr(preparation, '_console_busy', busy)
    monkeypatch.setattr(psapp_flow, 'require_console_link', Mock())
    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(lambda _: preparation._claim(conn, 'r', now), range(2)))
    assert outcomes == ['pending', 'pending']
    assert not any('update console_preparations' in statement.lower() for statement in sql)
    assert p['last_message'] == 'erro anterior'


@pytest.mark.parametrize('raw, expected', [
    ('acordando: Console não respondeu em 10.1.2.3 (desligado)', 'O console não respondeu. Vamos tentar novamente.'),
    ('aguardando: Prazo total de conexão PSN esgotado. token=segredo', 'A conexão com o console demorou demais. Vamos tentar novamente.'),
    ('O PS4 ainda não liberou a sessão. Tente de novo em 10 s.', 'O console está ocupado. Vamos tentar novamente.'),
    ('O PS5 ainda não liberou a sessão. Tente de novo em 10 s.', 'O console está ocupado. Vamos tentar novamente.'),
    ('Há outro trabalho em andamento neste console.', 'O console está ocupado. Vamos tentar novamente.'),
    ('O console ainda está ocupado liberando a sessão de Uso Remoto anterior (0x80108B13 / B13).', 'O console está ocupado. Vamos tentar novamente.'),
    ('Console não ligou após o comando de acordar', 'O console não respondeu. Vamos tentar novamente.'),
    ('Inconclusivo: sem quadro atual do console no agente. acordando: Console não respondeu em 10.1.2.3', 'O console não respondeu. Vamos tentar novamente.'),
    ('Inconclusivo: sem quadro atual do console no agente. token=segredo', 'Não foi possível confirmar a imagem do console. Vamos tentar novamente.'),
])
def test_real_agent_errors_are_sanitized(raw, expected):
    assert preparation.public_issue('pending', raw) == expected
    envelope = f'Em andamento (4s): conectando ao console… Última falha: {raw}'
    previous = preparation.public_previous_issue('pending', envelope)
    assert previous == f'A tentativa anterior falhou: {expected[0].lower() + expected[1:].removesuffix(" Vamos tentar novamente.")} Tentando novamente.'
    assert '10.1.2.3' not in previous and 'segredo' not in previous


def test_previous_error_in_active_progress_does_not_hide_progress():
    raw = 'Em andamento (4s): conectando ao console… Última falha: Console não respondeu em 10.1.2.3'
    assert preparation.public_issue('pending', raw) is None
    assert preparation.public_previous_issue('pending', raw) == 'A tentativa anterior falhou: o console não respondeu. Tentando novamente.'
    assert preparation.public_previous_issue('pending', raw.replace('conectando ao console', 'abrindo o jogo')) is None
    assert preparation.public_previous_issue('pending', raw.replace('conectando ao console', 'abrindo "Jogo" — passo 1')) is None
    assert preparation.public_previous_issue('pending', raw.replace('conectando ao console', 'abrindo conexão')) is not None
    assert preparation.public_previous_issue('ready', raw) is None
    assert preparation.public_previous_issue('pending', raw, stage='media_video') is None
    assert preparation.public_previous_issue('pending', 'Em andamento (4s): conectando… Última falha: token=segredo') is None


def test_finish_exposes_sanitized_previous_error_from_real_envelope(monkeypatch):
    now = datetime(2026, 12, 27, tzinfo=timezone.utc)
    monkeypatch.setattr(preparation.agent_capacity, 'for_console', lambda *a: None)
    monkeypatch.setattr(preparation, 'console_ref', lambda *a: SimpleNamespace(settings={}))
    monkeypatch.setattr(preparation, 'deadline', lambda *a: now + timedelta(minutes=3))
    conn = Mock()
    result = AdapterResult(False, False, message='Em andamento (4s): conectando ao console…',
                           data={'running': True, 'previous_error': 'acordando: Console não respondeu em 10.1.2.3 token=segredo'})
    assert preparation._finish(conn, {'console_id': 'c'}, {'id': 'p'}, SimpleNamespace(simulated=False), result, None, now) == 'pending'
    stored = conn.execute.call_args.args[1][0]
    assert preparation.public_issue('pending', stored) is None
    assert preparation.public_previous_issue('pending', stored) == 'A tentativa anterior falhou: o console não respondeu. Tentando novamente.'


def test_unknown_error_is_not_exposed_or_invented():
    assert preparation.public_issue('pending', 'falha desconhecida token=segredo em 10.1.2.3') is None


@pytest.mark.parametrize('attempts', [0, 1])
def test_busy_deadline_does_not_invent_cleanup_or_outage(attempts):
    raw = preparation._timeout_message({'attempts': attempts, 'last_message': 'Console ocupado por outra sessão.'})
    public = preparation.public_message(raw)
    assert 'limpeza' not in public.casefold()
    assert 'indisponíveis' not in raw.casefold()
    assert 'prazo' in public.casefold()


def test_busy_public_message_does_not_claim_cleanup():
    assert 'limpeza' not in preparation.public_message('Console ocupado por outra sessão.').casefold()


def test_cleanup_and_unknown_reasons_are_not_confused():
    raw = preparation._timeout_message({'attempts': 0, 'last_message': preparation.CLEANUP_BLOCKED})
    assert 'limpeza pendente' in preparation.public_message(raw).casefold()
    assert preparation.public_message('diagnóstico desconhecido de limpeza') == 'O console ainda não ficou pronto. A equipe foi avisada.'
