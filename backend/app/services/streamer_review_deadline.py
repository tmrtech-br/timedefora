"""Cálculo de data de análise, sem liberação automática ou acesso a configurações."""
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

BRASILIA = ZoneInfo('America/Sao_Paulo')


def deadline_date(held_at: datetime, days: int, day_type: str, holidays: set[date]) -> date:
    """Exclui o dia inicial; feriados devem ser fornecidos pelo calendário validado do ciclo."""
    if held_at.tzinfo is None or held_at.utcoffset() is None:
        raise ValueError('A data da retenção deve ter fuso horário.')
    if type(days) is not int or not 1 <= days <= 365:
        raise ValueError('O prazo deve ser inteiro entre 1 e 365 dias.')
    if day_type not in ('business', 'calendar'):
        raise ValueError('Tipo de prazo inválido.')
    if not isinstance(holidays, set) or any(type(day) is not date for day in holidays):
        raise ValueError('Feriados devem ser um conjunto de datas.')
    day = held_at.astimezone(BRASILIA).date()
    if day_type == 'calendar':
        return day + timedelta(days=days)
    while days:
        day += timedelta(days=1)
        if day.weekday() < 5 and day not in holidays:
            days -= 1
    return day


def checked_deadline(held_at: datetime, days: int, day_type: str, holidays: set[date]) -> date | None:
    """Sem cobertura do calendário, não autoriza processamento automático."""
    end = deadline_date(held_at, days, day_type, holidays)
    if not holidays:
        return None
    years = {day.year for day in holidays}
    start_year = held_at.astimezone(BRASILIA).year
    if not set(range(start_year, end.year + 1)).issubset(years):
        return None
    return end


def eligible_for_automatic_review(*, enabled: bool, platform_delay: bool, incident_open: bool,
                                  cancellation_open: bool, reschedule_open: bool,
                                  due_date: date | None, now: datetime) -> bool:
    """Predicado conservador; o chamador deve revalidar os fatos sob travas antes de liberar."""
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError('O horário atual deve ter fuso horário.')
    if not enabled or not platform_delay or incident_open or cancellation_open or reschedule_open or due_date is None:
        return False
    return now.astimezone(BRASILIA).date() > due_date
