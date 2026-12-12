"""Testes unitários e HTTP (TestClient) de validação de horários de funcionamento (AUD-0017 / Card #255)."""
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from app.core.deps import Principal
from app.core.errors import AppError
from app.routers.owner import HourIn, _valid_hours, enrolled_owner, router as owner_router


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
        ('25:00', '11:00'),
        ('10:00', '25:00'),
        ('10:75', '11:00'),
        ('10:00', '10:75'),
        ('abc', '11:00'),
        ('10:00', 'abc'),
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


def _make_owner_hours_client() -> TestClient:
    app = FastAPI()

    @app.exception_handler(AppError)
    async def _handle_app_error(_request, exc: AppError):
        return JSONResponse({'detail': exc.message, 'code': exc.code, **exc.extra}, status_code=exc.status)

    app.include_router(owner_router)
    fake_owner = Principal(
        user_id=str(uuid4()),
        session_id=str(uuid4()),
        username='qa_owner_unit',
        full_name='QA Owner',
        email='qa-owner@example.test',
        status='active',
        email_verified=True,
        roles={'owner'},
        mfa_enabled=False,
        mfa_verified=False,
    )
    app.dependency_overrides[enrolled_owner] = lambda: fake_owner
    return TestClient(app, raise_server_exceptions=False)


@pytest.mark.parametrize(
    'invalid_time',
    ['10:00+03:00', '10:00:30', '25:00', '10:75', 'abc'],
)
def test_put_owner_console_hours_http_returns_422_for_invalid_payloads(invalid_time: str):
    client = _make_owner_hours_client()
    console_id = uuid4()

    resp_open = client.put(
        f'/owner/consoles/{console_id}/hours',
        json={'hours': [{'weekday': 1, 'opens_at': invalid_time, 'closes_at': '18:00'}]},
    )
    assert resp_open.status_code == 422, f'{invalid_time} em opens_at retornou {resp_open.status_code}: {resp_open.text}'
    assert resp_open.json() == {'detail': 'Horário inválido (use HH:MM).', 'code': 'validation_error'}

    resp_close = client.put(
        f'/owner/consoles/{console_id}/hours',
        json={'hours': [{'weekday': 1, 'opens_at': '09:00', 'closes_at': invalid_time}]},
    )
    assert resp_close.status_code == 422, f'{invalid_time} em closes_at retornou {resp_close.status_code}: {resp_close.text}'
    assert resp_close.json() == {'detail': 'Horário inválido (use HH:MM).', 'code': 'validation_error'}
