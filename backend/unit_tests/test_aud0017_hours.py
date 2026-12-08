"""Testes unitários de validação de horários de funcionamento (AUD-0017)."""
import pytest

from app.core.errors import AppError
from app.routers.owner import HourIn, _valid_hours


def test_valid_hours_accepts_strict_hh_mm():
    result = _valid_hours([
        HourIn(weekday=1, opens_at='09:00', closes_at='18:30'),
        HourIn(weekday=0, opens_at='00:00', closes_at='23:59'),
    ])
    assert result == [
        {'weekday': 1, 'opens_at': '09:00', 'closes_at': '18:30'},
        {'weekday': 0, 'opens_at': '00:00', 'closes_at': '23:59'},
    ]


@pytest.mark.parametrize(
    ('opens_at', 'closes_at'),
    [
        ('10:00+03:00', '11:00'),
        ('10:00', '11:00+03:00'),
        ('10:00+03:00', '11:00+03:00'),
        ('10:00:30', '11:00'),
        ('10:00', '11:00:30'),
        ('10:00', '24:00'),
        ('24:00', '23:59'),
        ('9:00', '11:00'),
        ('09:00', '9:30'),
        ('10:00\n', '11:00'),
    ],
)
def test_valid_hours_rejects_non_strict_formats(opens_at: str, closes_at: str):
    with pytest.raises(AppError) as exc_info:
        _valid_hours([HourIn(weekday=1, opens_at=opens_at, closes_at=closes_at)])
    assert exc_info.value.status == 422
    assert exc_info.value.code == 'validation_error'
    assert exc_info.value.message == 'Horário inválido (use HH:MM).'


@pytest.mark.parametrize(
    ('opens_at', 'closes_at'),
    [
        ('10:00', '10:00'),
        ('12:00', '10:00'),
    ],
)
def test_valid_hours_rejects_open_not_before_close(opens_at: str, closes_at: str):
    with pytest.raises(AppError) as exc_info:
        _valid_hours([HourIn(weekday=1, opens_at=opens_at, closes_at=closes_at)])
    assert exc_info.value.status == 422
    assert exc_info.value.code == 'validation_error'
    assert exc_info.value.message == 'O horário de abertura precisa ser antes do fechamento.'
