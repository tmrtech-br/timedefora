"""Testes das mensagens públicas de pausa cloud na preparação."""
from datetime import datetime, timezone

from app.services import preparation


def test_cloud_pause_message_with_retry_does_not_instruct_client():
    until = datetime(2026, 12, 5, 10, 0, tzinfo=timezone.utc)
    msg = preparation.public_message(f'{preparation.CLOUD_PAUSED}. detalhe interno', retry_at=until)
    low = msg.casefold()
    assert 'aguarde' not in low
    assert 'tente novamente' not in low
    assert 'tentar novamente' not in low
    assert 'deve verificar' not in low
    assert 'pausadas até' in low
    assert 'equipe foi avisada' in low


def test_cloud_pause_message_without_retry_does_not_promise_retry():
    msg = preparation.public_message(preparation.CLOUD_PAUSED, retry_at=None)
    low = msg.casefold()
    assert 'aguarde' not in low
    assert 'nova tentativa' not in low
    assert 'tentando novamente' not in low
    assert 'pausadas' in low
    assert 'equipe foi avisada' in low


def test_cloud_paused_prefix_preserved():
    assert preparation.CLOUD_PAUSED == 'PS5: abertura inconclusiva; tentativas automáticas suspensas'
