export const MINIMUM_BOOKING_MINUTES = 10;
export const MINIMUM_DURATION_MESSAGE = 'A duração mínima é de 10 minutos.';
export const validBookingMinutes = (minutes) => Number.isSafeInteger(minutes) && minutes >= MINIMUM_BOOKING_MINUTES;
