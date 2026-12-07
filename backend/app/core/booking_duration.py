"""Piso de duração para novas reservas e configurações de oferta."""
from .errors import unprocessable

MINIMUM_BOOKING_MINUTES = 10
MINIMUM_DURATION_MESSAGE = 'A duração mínima é de 10 minutos.'


def validate_booking_minutes(minutes: int) -> int:
    if type(minutes) is not int:
        raise unprocessable('validation_error', 'Informe uma quantidade inteira de minutos.')
    if minutes < MINIMUM_BOOKING_MINUTES:
        raise unprocessable('validation_error', MINIMUM_DURATION_MESSAGE)
    return minutes
