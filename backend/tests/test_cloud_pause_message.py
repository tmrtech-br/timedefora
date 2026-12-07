"""Testes das mensagens públicas de pausa cloud na preparação (MEL-0070)."""
from datetime import datetime, timezone

from app.core import timeutil
from app.services import preparation


def test_cloud_pause_message_with_retry_shows_local_time_and_texto_aprovado():
    until = datetime(2026, 12, 5, 13, 0, tzinfo=timezone.utc)
    msg = preparation.public_message(f'{preparation.CLOUD_PAUSED}. detalhe interno', retry_at=until)
    hhmm = timeutil.fmt_time(until)
    assert msg == (f'O console está em uma pausa de segurança até {hhmm}. '
                   'Tentar antes desse horário não funciona. O botão volta sozinho.')
    assert 'detalhe interno' not in msg


def test_cloud_pause_message_without_retry_does_not_promise_retry():
    msg = preparation.public_message(preparation.CLOUD_PAUSED, retry_at=None)
    low = msg.casefold()
    assert 'pausa de segurança' in low
    assert 'botão volta sozinho' not in low
    assert 'nova tentativa' not in low
    assert 'equipe foi avisada' in low


def test_cloud_paused_prefix_preserved():
    assert preparation.CLOUD_PAUSED == 'PS5: abertura inconclusiva; tentativas automáticas suspensas'
