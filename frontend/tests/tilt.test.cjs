'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const { DEFAULT_MAX_TILT_DEG, computeTilt } = require('../src/lib/tiltMath.js');

const rect = { left: 100, top: 200, width: 200, height: 100 };

test('DEFAULT_MAX_TILT_DEG stays within 6 to 8 degrees', () => {
  assert.ok(DEFAULT_MAX_TILT_DEG >= 6 && DEFAULT_MAX_TILT_DEG <= 8);
});

test('computeTilt returns neutral angles and centered spotlight at card center', () => {
  const res = computeTilt(200, 250, rect, 7);
  assert.deepEqual(res, { rotateX: 0, rotateY: 0, mx: 50, my: 50 });
});

test('computeTilt tilts toward edges within configured maxTilt', () => {
  assert.deepEqual(computeTilt(100, 200, rect, 7), { rotateX: 7, rotateY: -7, mx: 0, my: 0 });
  assert.deepEqual(computeTilt(300, 200, rect, 7), { rotateX: 7, rotateY: 7, mx: 100, my: 0 });
  assert.deepEqual(computeTilt(100, 300, rect, 7), { rotateX: -7, rotateY: -7, mx: 0, my: 100 });
  assert.deepEqual(computeTilt(300, 300, rect, 7), { rotateX: -7, rotateY: 7, mx: 100, my: 100 });
});

test('computeTilt clamps pointer coordinates outside card bounds', () => {
  const res = computeTilt(999, -50, rect, 6);
  assert.deepEqual(res, { rotateX: 6, rotateY: 6, mx: 100, my: 0 });
});

test('computeTilt returns neutral values for zero or invalid dimensions', () => {
  assert.deepEqual(computeTilt(150, 220, { left: 0, top: 0, width: 0, height: 100 }, 7), {
    rotateX: 0,
    rotateY: 0,
    mx: 50,
    my: 50,
  });
  assert.deepEqual(computeTilt(Number.NaN, 220, rect, 7), {
    rotateX: 0,
    rotateY: 0,
    mx: 50,
    my: 50,
  });
});
