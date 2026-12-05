import { expect, test } from '@playwright/test';
import {
  computeVideoDiagnostic,
  formatVideoDiagnosticItems,
  isVideoDiagEnabled,
  type InboundVideoSample,
} from '../src/lib/video-diagnostics';

test.describe('Diagnóstico local de vídeo (?diagvideo=1)', () => {
  test('desligado por padrão e ligado apenas com ?diagvideo=1', () => {
    expect(isVideoDiagEnabled('')).toBe(false);
    expect(isVideoDiagEnabled('?foo=bar')).toBe(false);
    expect(isVideoDiagEnabled('?diagvideo=0')).toBe(false);
    expect(isVideoDiagEnabled('?diagvideo=true')).toBe(false);
    expect(isVideoDiagEnabled('?diagvideo=1')).toBe(true);
    expect(isVideoDiagEnabled('?foo=1&diagvideo=1')).toBe(true);
  });

  test('calcula deltas médios em ms no mesmo report/SSRC/codec e lê métricas diretas', () => {
    const prev: InboundVideoSample = {
      id: 'IT01V1',
      ssrc: 12345,
      codecId: 'COT01_96',
      jitterBufferDelay: 0.1,
      jitterBufferEmittedCount: 100,
      totalDecodeTime: 1.0,
      framesDecoded: 200,
      framesDropped: 1,
      freezeCount: 0,
      totalFreezesDuration: 0,
      frameWidth: 1920,
      frameHeight: 1080,
    };
    const curr: InboundVideoSample = {
      id: 'IT01V1',
      ssrc: 12345,
      codecId: 'COT01_96',
      jitterBufferDelay: 0.16,
      jitterBufferEmittedCount: 104,
      totalDecodeTime: 1.3,
      framesDecoded: 260,
      framesDropped: 2,
      freezeCount: 1,
      totalFreezesDuration: 0.45,
      frameWidth: 1920,
      frameHeight: 1080,
    };

    const res = computeVideoDiagnostic(prev, curr, {
      devicePixelRatio: 1.5,
      displayWidth: 1280.4,
      displayHeight: 720.6,
    });

    expect(res).toEqual({
      jitterBufferMs: 15,
      decodeMs: 5,
      framesDropped: 2,
      freezeCount: 1,
      totalFreezesDuration: 0.45,
      frameWidth: 1920,
      frameHeight: 1080,
      devicePixelRatio: 1.5,
      displayWidth: 1280,
      displayHeight: 721,
    });

    // Não expõe ID, SSRC, codecId, token, endereço ou SDP
    expect(Object.keys(res)).not.toContain('id');
    expect(Object.keys(res)).not.toContain('ssrc');
    expect(Object.keys(res)).not.toContain('codecId');
  });

  test('primeira amostra, campo ausente, divisor zero e delta negativo retornam null, nunca 0', () => {
    const base: InboundVideoSample = {
      id: 'IT01V1',
      ssrc: 12345,
      codecId: 'COT01_96',
      jitterBufferDelay: 0.5,
      jitterBufferEmittedCount: 100,
      totalDecodeTime: 2.0,
      framesDecoded: 100,
    };

    // Primeira amostra (prev === null) -> deltas indisponíveis (null) e campos ausentes -> null
    const first = computeVideoDiagnostic(null, base, {});
    expect(first.jitterBufferMs).toBeNull();
    expect(first.decodeMs).toBeNull();
    expect(first.framesDropped).toBeNull();
    expect(first.freezeCount).toBeNull();
    expect(first.totalFreezesDuration).toBeNull();
    expect(first.frameWidth).toBeNull();
    expect(first.frameHeight).toBeNull();
    expect(first.devicePixelRatio).toBeNull();
    expect(first.displayWidth).toBeNull();
    expect(first.displayHeight).toBeNull();

    // Divisor zero (delta emittedCount === 0 e delta framesDecoded === 0) -> null
    const zeroDiv = computeVideoDiagnostic(base, {
      ...base,
      jitterBufferDelay: 0.6,
      totalDecodeTime: 2.2,
    });
    expect(zeroDiv.jitterBufferMs).toBeNull();
    expect(zeroDiv.decodeMs).toBeNull();

    // Delta negativo (reset de contador) -> null
    const reset = computeVideoDiagnostic(base, {
      ...base,
      jitterBufferDelay: 0.1,
      jitterBufferEmittedCount: 10,
      totalDecodeTime: 0.2,
      framesDecoded: 10,
    });
    expect(reset.jitterBufferMs).toBeNull();
    expect(reset.decodeMs).toBeNull();

    // Sem inbound-rtp (curr === null) -> tudo null exceto display válido
    const noInbound = computeVideoDiagnostic(base, null, {
      devicePixelRatio: 2,
      displayWidth: 800,
      displayHeight: 450,
    });
    expect(noInbound.jitterBufferMs).toBeNull();
    expect(noInbound.decodeMs).toBeNull();
    expect(noInbound.framesDropped).toBeNull();
    expect(noInbound.devicePixelRatio).toBe(2);
    expect(noInbound.displayWidth).toBe(800);
    expect(noInbound.displayHeight).toBe(450);
  });

  test('troca de report, SSRC ou codec torna deltas indisponíveis (null)', () => {
    const prev: InboundVideoSample = {
      id: 'IT01V1',
      ssrc: 111,
      codecId: 'codec-a',
      jitterBufferDelay: 0.1,
      jitterBufferEmittedCount: 100,
      totalDecodeTime: 1.0,
      framesDecoded: 100,
    };

    const changedSsrc = computeVideoDiagnostic(prev, {
      ...prev,
      ssrc: 222,
      jitterBufferDelay: 0.2,
      jitterBufferEmittedCount: 120,
      totalDecodeTime: 1.2,
      framesDecoded: 120,
    });
    expect(changedSsrc.jitterBufferMs).toBeNull();
    expect(changedSsrc.decodeMs).toBeNull();

    const changedCodec = computeVideoDiagnostic(prev, {
      ...prev,
      codecId: 'codec-b',
      jitterBufferDelay: 0.2,
      jitterBufferEmittedCount: 120,
      totalDecodeTime: 1.2,
      framesDecoded: 120,
    });
    expect(changedCodec.jitterBufferMs).toBeNull();
    expect(changedCodec.decodeMs).toBeNull();

    const changedReport = computeVideoDiagnostic(prev, {
      ...prev,
      id: 'IT01V2',
      jitterBufferDelay: 0.2,
      jitterBufferEmittedCount: 120,
      totalDecodeTime: 1.2,
      framesDecoded: 120,
    });
    expect(changedReport.jitterBufferMs).toBeNull();
    expect(changedReport.decodeMs).toBeNull();
  });

  test('formata itens para exibição local com indisponível quando null', () => {
    const items = formatVideoDiagnosticItems(computeVideoDiagnostic(null, null, null));
    expect(items.length).toBe(8);
    expect(items.every((item) => item.value === 'indisponível')).toBe(true);
  });
});
