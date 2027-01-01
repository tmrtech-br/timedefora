from datetime import date, datetime, timezone

import pytest

from app.services.streamer_review_deadline import checked_deadline, deadline_date, eligible_for_automatic_review


def test_dias_uteis_excluem_inicio_fim_de_semana_e_feriado():
    start = datetime(2026, 12, 24, 14, tzinfo=timezone.utc)
    assert deadline_date(start, 2, 'business', {date(2026, 12, 25)}) == date(2026, 12, 29)


def test_contagem_corrida_usa_data_brasilia_e_vira_ano():
    start = datetime(2027, 1, 1, 1, tzinfo=timezone.utc)
    assert deadline_date(start, 30, 'calendar', set()) == date(2027, 1, 30)


def test_fim_de_semana_inicio_e_feriados_em_anos_diferentes():
    start = datetime(2027, 12, 31, 20, tzinfo=timezone.utc)
    assert deadline_date(start, 2, 'business', {date(2028, 1, 3)}) == date(2028, 1, 5)


def test_dias_corridos_incluem_fins_de_semana_e_feriados():
    start = datetime(2028, 2, 28, 12, tzinfo=timezone.utc)
    assert deadline_date(start, 2, 'calendar', {date(2028, 2, 29)}) == date(2028, 3, 1)


def test_dia_utc_e_dia_em_brasilia_podem_diferir():
    start = datetime(2027, 1, 2, 1, 30, tzinfo=timezone.utc)
    assert deadline_date(start, 1, 'business', set()) == date(2027, 1, 4)


def test_calendario_vazio_e_ano_final_ausente_sao_bloqueados():
    start = datetime(2027, 12, 20, 12, tzinfo=timezone.utc)
    assert checked_deadline(start, 30, 'calendar', set()) is None
    assert checked_deadline(start, 30, 'calendar', {date(2027, 12, 25)}) is None
    assert checked_deadline(start, 30, 'calendar', {date(2027, 12, 25), date(2028, 1, 1)}) == date(2028, 1, 19)


@pytest.mark.parametrize('changed', [
    {'enabled': False}, {'platform_delay': False}, {'incident_open': True},
    {'cancellation_open': True}, {'reschedule_open': True}, {'due_date': None},
    {'now': datetime(2027, 1, 11, 2, 59, tzinfo=timezone.utc)},
])
def test_regra_automatica_exige_requisitos_e_prazo_encerrado(changed):
    arguments = dict(enabled=True, platform_delay=True, incident_open=False,
                     cancellation_open=False, reschedule_open=False, due_date=date(2027, 1, 10),
                     now=datetime(2027, 1, 11, 3, tzinfo=timezone.utc))
    assert eligible_for_automatic_review(**arguments)
    assert not eligible_for_automatic_review(**{**arguments, **changed})


@pytest.mark.parametrize('days,kind,holidays', [(True, 'business', set()), (0, 'business', set()),
    (1, 'outro', set()), (1, 'business', {'2027-01-01'})])
def test_recusa_parametros_invalidos(days, kind, holidays):
    with pytest.raises(ValueError):
        deadline_date(datetime(2027, 1, 1, tzinfo=timezone.utc), days, kind, holidays)


def test_recusa_data_sem_fuso():
    with pytest.raises(ValueError):
        deadline_date(datetime(2027, 1, 1), 10, 'business', set())
