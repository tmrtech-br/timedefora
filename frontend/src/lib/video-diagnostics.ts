export type InboundVideoSample = {
  id?: string;
  ssrc?: number;
  codecId?: string;
  jitterBufferDelay?: number;
  jitterBufferEmittedCount?: number;
  totalDecodeTime?: number;
  framesDecoded?: number;
  framesDropped?: number;
  freezeCount?: number;
  totalFreezesDuration?: number;
  frameWidth?: number;
  frameHeight?: number;
};

export type VideoDisplaySample = {
  devicePixelRatio?: number | null;
  displayWidth?: number | null;
  displayHeight?: number | null;
};

export type VideoDiagnostic = {
  jitterBufferMs: number | null;
  decodeMs: number | null;
  framesDropped: number | null;
  freezeCount: number | null;
  totalFreezesDuration: number | null;
  frameWidth: number | null;
  frameHeight: number | null;
  devicePixelRatio: number | null;
  displayWidth: number | null;
  displayHeight: number | null;
};

export type VideoDiagnosticItem = {
  label: string;
  value: string;
};

export function isVideoDiagEnabled(search: string): boolean {
  return new URLSearchParams(search).get('diagvideo') === '1';
}

function finiteNonNeg(value: unknown): number | null {
  return typeof value === 'number' && Number.isFinite(value) && value >= 0 ? value : null;
}

function finitePositive(value: unknown): number | null {
  return typeof value === 'number' && Number.isFinite(value) && value > 0 ? value : null;
}

function roundTo(value: number | null, decimals: number): number | null {
  if (value === null) return null;
  const factor = 10 ** decimals;
  return Math.round(value * factor) / factor;
}

function sameStreamIdentity(prev: InboundVideoSample | null, curr: InboundVideoSample | null): boolean {
  if (!prev || !curr) return false;
  return prev.id === curr.id && prev.ssrc === curr.ssrc && prev.codecId === curr.codecId;
}

function intervalAvgMs(
  prevNum: unknown,
  currNum: unknown,
  prevDen: unknown,
  currDen: unknown,
): number | null {
  const pN = finiteNonNeg(prevNum);
  const cN = finiteNonNeg(currNum);
  const pD = finiteNonNeg(prevDen);
  const cD = finiteNonNeg(currDen);
  if (pN === null || cN === null || pD === null || cD === null) return null;
  const dN = cN - pN;
  const dD = cD - pD;
  if (dN < 0 || dD <= 0) return null;
  const val = (1000 * dN) / dD;
  return Number.isFinite(val) ? Math.round(val * 10) / 10 : null;
}

/**
 * Calcula métricas locais de vídeo por intervalo para o mesmo report/SSRC/codec.
 * Qualquer campo ausente, divisor zero, delta negativo ou troca de SSRC/codec resulta em null.
 */
export function computeVideoDiagnostic(
  prev: InboundVideoSample | null,
  curr: InboundVideoSample | null,
  display?: VideoDisplaySample | null,
): VideoDiagnostic {
  const devicePixelRatio = roundTo(finitePositive(display?.devicePixelRatio), 2);
  const displayWidth = roundTo(finitePositive(display?.displayWidth), 0);
  const displayHeight = roundTo(finitePositive(display?.displayHeight), 0);

  if (!curr) {
    return {
      jitterBufferMs: null,
      decodeMs: null,
      framesDropped: null,
      freezeCount: null,
      totalFreezesDuration: null,
      frameWidth: null,
      frameHeight: null,
      devicePixelRatio,
      displayWidth,
      displayHeight,
    };
  }

  const same = sameStreamIdentity(prev, curr);
  return {
    jitterBufferMs: same && prev
      ? intervalAvgMs(prev.jitterBufferDelay, curr.jitterBufferDelay, prev.jitterBufferEmittedCount, curr.jitterBufferEmittedCount)
      : null,
    decodeMs: same && prev
      ? intervalAvgMs(prev.totalDecodeTime, curr.totalDecodeTime, prev.framesDecoded, curr.framesDecoded)
      : null,
    framesDropped: finiteNonNeg(curr.framesDropped),
    freezeCount: finiteNonNeg(curr.freezeCount),
    totalFreezesDuration: roundTo(finiteNonNeg(curr.totalFreezesDuration), 3),
    frameWidth: finitePositive(curr.frameWidth),
    frameHeight: finitePositive(curr.frameHeight),
    devicePixelRatio,
    displayWidth,
    displayHeight,
  };
}

export function formatVideoDiagnosticItems(diag: VideoDiagnostic): VideoDiagnosticItem[] {
  const val = (n: number | null, unit = '') => (n === null ? 'indisponível' : `${n}${unit}`);
  return [
    { label: 'Jitter buffer médio', value: val(diag.jitterBufferMs, ' ms') },
    { label: 'Decode médio', value: val(diag.decodeMs, ' ms') },
    { label: 'Frames descartados', value: val(diag.framesDropped) },
    { label: 'Congelamentos', value: val(diag.freezeCount) },
    { label: 'Duração congelamentos', value: val(diag.totalFreezesDuration, ' s') },
    {
      label: 'Quadro (vídeo)',
      value: diag.frameWidth !== null && diag.frameHeight !== null
        ? `${diag.frameWidth}×${diag.frameHeight}`
        : 'indisponível',
    },
    { label: 'DPR', value: val(diag.devicePixelRatio) },
    {
      label: 'Tamanho exibido',
      value: diag.displayWidth !== null && diag.displayHeight !== null
        ? `${diag.displayWidth}×${diag.displayHeight} px`
        : 'indisponível',
    },
  ];
}
