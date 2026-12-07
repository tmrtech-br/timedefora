export interface TiltRect {
  left: number;
  top: number;
  width: number;
  height: number;
}

export interface TiltResult {
  rotateX: number;
  rotateY: number;
  mx: number;
  my: number;
}

export const DEFAULT_MAX_TILT_DEG: number;
export function clamp(value: number, min: number, max: number): number;
export function computeTilt(
  clientX: number,
  clientY: number,
  rect: TiltRect,
  maxTiltDeg?: number,
): TiltResult;
