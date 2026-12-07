export const RIGHT_STICK_DEADZONE = 0.06;
export const RIGHT_STICK_EXPONENT = 1.5;

/**
 * Aplica zona morta e curva de potência a um eixo normalizado em [-1, 1].
 * Para |v| <= deadzone retorna 0; acima disso, sign(v) * ((|v| - deadzone) / (1 - deadzone)) ^ exponent.
 */
export function applyStickCurve(
  value: number,
  deadzone = RIGHT_STICK_DEADZONE,
  exponent = RIGHT_STICK_EXPONENT,
): number {
  if (!Number.isFinite(value)) return 0;
  const clamped = Math.max(-1, Math.min(1, value));
  const abs = Math.abs(clamped);
  if (abs <= deadzone) return 0;
  const normalized = (abs - deadzone) / (1 - deadzone);
  return Math.sign(clamped) * Math.pow(normalized, exponent);
}

/** Arredonda eixo para duas casas decimais evitando -0. */
export function roundStickAxis(value: number): number {
  if (!Number.isFinite(value)) return 0;
  const rounded = Math.round(value * 100) / 100;
  return rounded === 0 ? 0 : rounded;
}

/**
 * Mapeia (dx, dy) do analógico virtual: esquerdo linear, direito com zona morta 0,06 e potência 1,5.
 */
export function mapStickAxes(side: 'left' | 'right', dx: number, dy: number): [number, number] {
  if (side === 'left') {
    return [roundStickAxis(dx), roundStickAxis(dy)];
  }
  return [roundStickAxis(applyStickCurve(dx)), roundStickAxis(applyStickCurve(dy))];
}
