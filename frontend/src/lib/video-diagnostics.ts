export type InboundVideoSample = {
  id?: string;
  ssrc?: number;
  codecId?: string;
  timestamp?: number;
  bytesReceived?: number;
  framesPerSecond?: number;
  framesReceived?: number;
  jitterBufferDelay?: number;
  jitterBufferEmittedCount?: number;
  totalDecodeTime?: number;
  framesDecoded?: number;
  framesDropped?: number;
  qpSum?: number;
  keyFramesDecoded?: number;
  pliCount?: number;
  nackCount?: number;
  firCount?: number;
  packetsLost?: number;
  jitter?: number;
  freezeCount?: number;
  totalFreezesDuration?: number;
  frameWidth?: number;
  frameHeight?: number;
  decoderImplementation?: string;
  powerEfficientDecoder?: boolean;
};

export type CodecVideoSample = {
  mimeType?: string;
  sdpFmtpLine?: string;
};

export type VideoDisplaySample = {
  devicePixelRatio?: number | null;
  displayWidth?: number | null;
  displayHeight?: number | null;
};

export type VideoDiagnostic = {
  jitterBufferMs: number | null;
  jitterBufferDelay: number | null;
  decodeMs: number | null;
  jitterMs: number | null;
  framesPerSecond: number | null;
  bitrateKbps: number | null;
  qpAvg: number | null;
  qpSum: number | null;
  framesDecoded: number | null;
  framesReceived: number | null;
  framesDropped: number | null;
  keyFramesDecoded: number | null;
  pliCount: number | null;
  nackCount: number | null;
  firCount: number | null;
  packetsLost: number | null;
  freezeCount: number | null;
  totalFreezesDuration: number | null;
  frameWidth: number | null;
  frameHeight: number | null;
  devicePixelRatio: number | null;
  displayWidth: number | null;
  displayHeight: number | null;
  physicalDisplayWidth: number | null;
  physicalDisplayHeight: number | null;
  scaleFactor: number | null;
  codec: string | null;
  profileLevelId: string | null;
  decoderImplementation: string | null;
  powerEfficientDecoder: boolean | null;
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

function intervalRatio(
  prevNum: unknown,
  currNum: unknown,
  prevDen: unknown,
  currDen: unknown,
  decimals = 1,
): number | null {
  const pN = finiteNonNeg(prevNum);
  const cN = finiteNonNeg(currNum);
  const pD = finiteNonNeg(prevDen);
  const cD = finiteNonNeg(currDen);
  if (pN === null || cN === null || pD === null || cD === null) return null;
  const dN = cN - pN;
  const dD = cD - pD;
  if (dN < 0 || dD <= 0) return null;
  const val = dN / dD;
  return Number.isFinite(val) ? roundTo(val, decimals) : null;
}

function intervalBitrateKbps(
  prevBytes: unknown,
  currBytes: unknown,
  prevTsMs: unknown,
  currTsMs: unknown,
): number | null {
  const pB = finiteNonNeg(prevBytes);
  const cB = finiteNonNeg(currBytes);
  const pT = finiteNonNeg(prevTsMs);
  const cT = finiteNonNeg(currTsMs);
  if (pB === null || cB === null || pT === null || cT === null) return null;
  const dBytes = cB - pB;
  const dtSec = (cT - pT) / 1000;
  if (dBytes < 0 || dtSec <= 0) return null;
  const kbps = (dBytes * 8) / dtSec / 1000;
  return Number.isFinite(kbps) ? Math.round(kbps) : null;
}

function intervalFps(
  prevFrames: unknown,
  currFrames: unknown,
  prevTsMs: unknown,
  currTsMs: unknown,
): number | null {
  const pF = finiteNonNeg(prevFrames);
  const cF = finiteNonNeg(currFrames);
  const pT = finiteNonNeg(prevTsMs);
  const cT = finiteNonNeg(currTsMs);
  if (pF === null || cF === null || pT === null || cT === null) return null;
  const dFrames = cF - pF;
  const dtSec = (cT - pT) / 1000;
  if (dFrames < 0 || dtSec <= 0) return null;
  const fps = dFrames / dtSec;
  return Number.isFinite(fps) ? roundTo(fps, 1) : null;
}

const CODEC_RE = /^[A-Za-z0-9_./-]{2,32}$/;
const PROFILE_LEVEL_RE = /(?:^|;)\s*profile-level-id=([0-9a-fA-F]{6})(?:\s*;|$)/i;
const DECODER_RE = /^[A-Za-z0-9 _.:/+()-]{1,64}$/;

export function extractProfileLevelId(sdpFmtpLine: unknown): string | null {
  if (typeof sdpFmtpLine !== 'string') return null;
  const match = PROFILE_LEVEL_RE.exec(sdpFmtpLine);
  return match ? match[1].toLowerCase() : null;
}

function sanitizeCodec(mimeType: unknown): string | null {
  if (typeof mimeType !== 'string') return null;
  const trimmed = mimeType.trim();
  return CODEC_RE.test(trimmed) ? trimmed : null;
}

function sanitizeDecoder(decoder: unknown): string | null {
  if (typeof decoder !== 'string') return null;
  const trimmed = decoder.trim();
  return DECODER_RE.test(trimmed) ? trimmed : null;
}

/**
 * Calcula métricas locais de vídeo por intervalo para o mesmo report/SSRC/codec.
 * Qualquer campo ausente, divisor zero, delta negativo ou troca de SSRC/codec resulta em null.
 */
export function computeVideoDiagnostic(
  prev: InboundVideoSample | null,
  curr: InboundVideoSample | null,
  display?: VideoDisplaySample | null,
  codecInfo?: CodecVideoSample | null,
): VideoDiagnostic {
  const rawDpr = finitePositive(display?.devicePixelRatio);
  const rawDispW = finitePositive(display?.displayWidth);
  const rawDispH = finitePositive(display?.displayHeight);
  const devicePixelRatio = roundTo(rawDpr, 2);
  const displayWidth = roundTo(rawDispW, 0);
  const displayHeight = roundTo(rawDispH, 0);
  const physicalDisplayWidth = rawDispW !== null && rawDpr !== null ? Math.round(rawDispW * rawDpr) : null;
  const physicalDisplayHeight = rawDispH !== null && rawDpr !== null ? Math.round(rawDispH * rawDpr) : null;

  if (!curr) {
    return {
      jitterBufferMs: null,
      jitterBufferDelay: null,
      decodeMs: null,
      jitterMs: null,
      framesPerSecond: null,
      bitrateKbps: null,
      qpAvg: null,
      qpSum: null,
      framesDecoded: null,
      framesReceived: null,
      framesDropped: null,
      keyFramesDecoded: null,
      pliCount: null,
      nackCount: null,
      firCount: null,
      packetsLost: null,
      freezeCount: null,
      totalFreezesDuration: null,
      frameWidth: null,
      frameHeight: null,
      devicePixelRatio,
      displayWidth,
      displayHeight,
      physicalDisplayWidth,
      physicalDisplayHeight,
      scaleFactor: null,
      codec: null,
      profileLevelId: null,
      decoderImplementation: null,
      powerEfficientDecoder: null,
    };
  }

  const same = sameStreamIdentity(prev, curr);
  const frameWidth = finitePositive(curr.frameWidth);
  const frameHeight = finitePositive(curr.frameHeight);
  const scaleFactor = (
    frameWidth !== null && frameHeight !== null
    && physicalDisplayWidth !== null && physicalDisplayHeight !== null
  )
    ? roundTo(Math.min(physicalDisplayWidth / frameWidth, physicalDisplayHeight / frameHeight), 2)
    : null;

  const directFps = roundTo(finiteNonNeg(curr.framesPerSecond), 1);
  const framesPerSecond = directFps ?? (
    same && prev ? intervalFps(prev.framesDecoded, curr.framesDecoded, prev.timestamp, curr.timestamp) : null
  );
  const jitterRaw = finiteNonNeg(curr.jitter);

  return {
    jitterBufferMs: same && prev
      ? intervalAvgMs(prev.jitterBufferDelay, curr.jitterBufferDelay, prev.jitterBufferEmittedCount, curr.jitterBufferEmittedCount)
      : null,
    jitterBufferDelay: roundTo(finiteNonNeg(curr.jitterBufferDelay), 3),
    decodeMs: same && prev
      ? intervalAvgMs(prev.totalDecodeTime, curr.totalDecodeTime, prev.framesDecoded, curr.framesDecoded)
      : null,
    jitterMs: jitterRaw !== null ? roundTo(jitterRaw * 1000, 1) : null,
    framesPerSecond,
    bitrateKbps: same && prev
      ? intervalBitrateKbps(prev.bytesReceived, curr.bytesReceived, prev.timestamp, curr.timestamp)
      : null,
    qpAvg: same && prev
      ? intervalRatio(prev.qpSum, curr.qpSum, prev.framesDecoded, curr.framesDecoded, 1)
      : null,
    qpSum: finiteNonNeg(curr.qpSum),
    framesDecoded: finiteNonNeg(curr.framesDecoded),
    framesReceived: finiteNonNeg(curr.framesReceived),
    framesDropped: finiteNonNeg(curr.framesDropped),
    keyFramesDecoded: finiteNonNeg(curr.keyFramesDecoded),
    pliCount: finiteNonNeg(curr.pliCount),
    nackCount: finiteNonNeg(curr.nackCount),
    firCount: finiteNonNeg(curr.firCount),
    packetsLost: finiteNonNeg(curr.packetsLost),
    freezeCount: finiteNonNeg(curr.freezeCount),
    totalFreezesDuration: roundTo(finiteNonNeg(curr.totalFreezesDuration), 3),
    frameWidth,
    frameHeight,
    devicePixelRatio,
    displayWidth,
    displayHeight,
    physicalDisplayWidth,
    physicalDisplayHeight,
    scaleFactor,
    codec: sanitizeCodec(codecInfo?.mimeType),
    profileLevelId: extractProfileLevelId(codecInfo?.sdpFmtpLine),
    decoderImplementation: sanitizeDecoder(curr.decoderImplementation),
    powerEfficientDecoder: typeof curr.powerEfficientDecoder === 'boolean' ? curr.powerEfficientDecoder : null,
  };
}

/** Converte o diagnóstico em payload snake_case sanitizado (zero PII) para envio amostrado. */
export function videoDiagnosticToReportPayload(diag: VideoDiagnostic): Record<string, number | string | boolean | null> {
  return {
    frame_width: diag.frameWidth,
    frame_height: diag.frameHeight,
    display_width: diag.displayWidth,
    display_height: diag.displayHeight,
    device_pixel_ratio: diag.devicePixelRatio,
    physical_display_width: diag.physicalDisplayWidth,
    physical_display_height: diag.physicalDisplayHeight,
    scale_factor: diag.scaleFactor,
    frames_per_second: diag.framesPerSecond,
    bitrate_kbps: diag.bitrateKbps,
    qp_avg: diag.qpAvg,
    qp_sum: diag.qpSum,
    frames_decoded: diag.framesDecoded,
    frames_received: diag.framesReceived,
    frames_dropped: diag.framesDropped,
    key_frames_decoded: diag.keyFramesDecoded,
    pli_count: diag.pliCount,
    nack_count: diag.nackCount,
    fir_count: diag.firCount,
    packets_lost: diag.packetsLost,
    freeze_count: diag.freezeCount,
    total_freezes_duration: diag.totalFreezesDuration,
    jitter_ms: diag.jitterMs,
    jitter_buffer_ms: diag.jitterBufferMs,
    jitter_buffer_delay: diag.jitterBufferDelay,
    decode_ms: diag.decodeMs,
    codec: diag.codec,
    profile_level_id: diag.profileLevelId,
    decoder_implementation: diag.decoderImplementation,
    power_efficient_decoder: diag.powerEfficientDecoder,
  };
}

export function formatVideoDiagnosticItems(diag: VideoDiagnostic): VideoDiagnosticItem[] {
  const val = (n: number | null, unit = '') => (n === null ? 'indisponível' : `${n}${unit}`);
  const codecVal = diag.codec
    ? (diag.profileLevelId ? `${diag.codec} (${diag.profileLevelId})` : diag.codec)
    : 'indisponível';
  const decoderVal = diag.decoderImplementation
    ? `${diag.decoderImplementation}${diag.powerEfficientDecoder === true ? ' · HW' : diag.powerEfficientDecoder === false ? ' · SW' : ''}`
    : diag.powerEfficientDecoder === true
      ? 'eficiente (HW)'
      : diag.powerEfficientDecoder === false
        ? 'não eficiente (SW)'
        : 'indisponível';
  const displayVal = diag.displayWidth !== null && diag.displayHeight !== null
    ? (diag.physicalDisplayWidth !== null && diag.physicalDisplayHeight !== null
      ? `${diag.displayWidth}×${diag.displayHeight} px (${diag.physicalDisplayWidth}×${diag.physicalDisplayHeight} físicos)`
      : `${diag.displayWidth}×${diag.displayHeight} px`)
    : 'indisponível';
  const rtcpVal = (diag.pliCount !== null || diag.nackCount !== null || diag.firCount !== null)
    ? `PLI ${diag.pliCount ?? '—'} · NACK ${diag.nackCount ?? '—'}${diag.firCount !== null ? ` · FIR ${diag.firCount}` : ''}`
    : 'indisponível';

  return [
    {
      label: 'Quadro (vídeo)',
      value: diag.frameWidth !== null && diag.frameHeight !== null
        ? `${diag.frameWidth}×${diag.frameHeight}`
        : 'indisponível',
    },
    { label: 'Tamanho exibido', value: displayVal },
    { label: 'DPR', value: val(diag.devicePixelRatio) },
    { label: 'Fator de escala', value: val(diag.scaleFactor, '×') },
    { label: 'FPS', value: val(diag.framesPerSecond) },
    { label: 'Bitrate', value: val(diag.bitrateKbps, ' kbps') },
    { label: 'QP médio', value: val(diag.qpAvg) },
    { label: 'Codec / perfil', value: codecVal },
    { label: 'Decodificador', value: decoderVal },
    { label: 'Keyframes decod.', value: val(diag.keyFramesDecoded) },
    { label: 'Quadros recebidos', value: val(diag.framesReceived) },
    { label: 'Frames descartados', value: val(diag.framesDropped) },
    { label: 'Pacotes perdidos', value: val(diag.packetsLost) },
    { label: 'RTCP (PLI / NACK)', value: rtcpVal },
    { label: 'Jitter', value: val(diag.jitterMs, ' ms') },
    { label: 'Jitter buffer médio', value: val(diag.jitterBufferMs, ' ms') },
    { label: 'Decode médio', value: val(diag.decodeMs, ' ms') },
    { label: 'Congelamentos', value: val(diag.freezeCount) },
    { label: 'Duração congelamentos', value: val(diag.totalFreezesDuration, ' s') },
  ];
}
