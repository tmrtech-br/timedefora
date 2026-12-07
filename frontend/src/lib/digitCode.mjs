/**
 * Pure helpers for digit-by-digit code inputs (6-digit MFA/email, 8-digit console PIN).
 * Keeps the external value as a single string while supporting sparse middle deletion.
 */

/** @param {string} raw */
export function onlyDigits(raw) {
  return String(raw ?? '').replace(/\D/g, '');
}

/**
 * Converts a string value into a fixed-length array of single-digit strings.
 * @param {string} value
 * @param {number} length
 * @returns {string[]}
 */
export function toSlots(value, length) {
  const digits = onlyDigits(value).slice(0, length);
  return Array.from({ length }, (_, i) => digits[i] ?? '');
}

/**
 * Joins slots back into a single string.
 * @param {string[]} slots
 * @returns {string}
 */
export function fromSlots(slots) {
  return slots.join('');
}

/**
 * Applies a single-character or multi-character input change at `index`.
 * Returns the updated slots and the next index to focus.
 * @param {string[]} slots
 * @param {number} index
 * @param {string} rawInput
 * @returns {{ slots: string[], focusIndex: number }}
 */
export function applyInputChange(slots, index, rawInput) {
  const length = slots.length;
  const digits = onlyDigits(rawInput);
  if (!digits) {
    const next = [...slots];
    next[index] = '';
    return { slots: next, focusIndex: index };
  }
  if (digits.length === 1) {
    const next = [...slots];
    next[index] = digits;
    return { slots: next, focusIndex: Math.min(length - 1, index + 1) };
  }
  return applyPaste(slots, index, digits);
}

/**
 * Distributes pasted digits into slots, ignoring non-digits (spaces, dashes, letters).
 * If pasted digits >= length, fills from index 0; otherwise fills from `index`.
 * @param {string[]} slots
 * @param {number} index
 * @param {string} rawText
 * @returns {{ slots: string[], focusIndex: number, accepted: boolean }}
 */
export function applyPaste(slots, index, rawText) {
  const length = slots.length;
  const digits = onlyDigits(rawText);
  if (!digits) {
    return { slots, focusIndex: index, accepted: false };
  }
  const next = [...slots];
  const start = digits.length >= length ? 0 : Math.max(0, Math.min(index, length - 1));
  const slice = digits.slice(0, length - start);
  for (let i = 0; i < slice.length; i++) {
    next[start + i] = slice[i];
  }
  const nextEmpty = next.findIndex((d, i) => i >= start + slice.length && !d);
  const focusIndex = nextEmpty !== -1 ? nextEmpty : Math.min(length - 1, start + slice.length);
  return { slots: next, focusIndex, accepted: true };
}

/**
 * Handles Backspace at `index`.
 * Clears current slot if filled; otherwise moves to previous slot and clears it.
 * @param {string[]} slots
 * @param {number} index
 * @returns {{ slots: string[], focusIndex: number }}
 */
export function applyBackspace(slots, index) {
  const next = [...slots];
  if (next[index]) {
    next[index] = '';
    return { slots: next, focusIndex: index };
  }
  if (index > 0) {
    next[index - 1] = '';
    return { slots: next, focusIndex: index - 1 };
  }
  return { slots: next, focusIndex: 0 };
}
