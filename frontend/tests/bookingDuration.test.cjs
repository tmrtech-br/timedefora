const { test } = require('node:test');
const assert = require('node:assert/strict');

test('minutos, início/fim e mínimo do proprietário respeitam o piso de 10', async () => {
  const { validBookingMinutes, MINIMUM_DURATION_MESSAGE } = await import('../src/lib/bookingDuration.mjs');
  assert.equal(MINIMUM_DURATION_MESSAGE, 'A duração mínima é de 10 minutos.');
  for (const minutes of [0, 1, 9, 9.99, 10.5, NaN]) assert.equal(validBookingMinutes(minutes), false);
  for (const minutes of [10, 11, 60]) assert.equal(validBookingMinutes(minutes), true);
  const start = Date.parse('2026-12-07T10:00:00-03:00');
  assert.equal(validBookingMinutes((Date.parse('2026-12-07T10:09:00-03:00') - start) / 60000), false);
  assert.equal(validBookingMinutes((Date.parse('2026-12-07T10:10:00-03:00') - start) / 60000), true);
});
