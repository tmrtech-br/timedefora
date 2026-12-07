'use strict';

const DEFAULT_MAX_TILT_DEG = 7;

function clamp(value, min, max) {
  if (!Number.isFinite(value)) return min;
  return Math.min(max, Math.max(min, value));
}

/**
 * Computes 3D tilt angles (degrees) and spotlight coordinates (%) for a card.
 *
 * @param {number} clientX
 * @param {number} clientY
 * @param {{ left: number, top: number, width: number, height: number }} rect
 * @param {number} [maxTiltDeg=7]
 * @returns {{ rotateX: number, rotateY: number, mx: number, my: number }}
 */
function computeTilt(clientX, clientY, rect, maxTiltDeg = DEFAULT_MAX_TILT_DEG) {
  const width = rect && Number.isFinite(rect.width) ? rect.width : 0;
  const height = rect && Number.isFinite(rect.height) ? rect.height : 0;
  if (width <= 0 || height <= 0 || !Number.isFinite(clientX) || !Number.isFinite(clientY)) {
    return { rotateX: 0, rotateY: 0, mx: 50, my: 50 };
  }

  const limit = Number.isFinite(maxTiltDeg) && maxTiltDeg > 0 ? maxTiltDeg : 0;
  const px = clamp((clientX - rect.left) / width, 0, 1);
  const py = clamp((clientY - rect.top) / height, 0, 1);
  const nx = px * 2 - 1;
  const ny = py * 2 - 1;

  const rotateX = ny === 0 || limit === 0 ? 0 : -ny * limit;
  const rotateY = nx === 0 || limit === 0 ? 0 : nx * limit;

  return {
    rotateX,
    rotateY,
    mx: px * 100,
    my: py * 100,
  };
}

module.exports = {
  DEFAULT_MAX_TILT_DEG,
  clamp,
  computeTilt,
};
