import { expect, test } from '@playwright/test';
import {
  computeVideoDiagnostic,
  extractProfileLevelId,
  formatVideoDiagnosticItems,
  isVideoDiagEnabled,
  videoDiagnosticToReportPayload,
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

  test('calcula deltas médios, fator de escala, bitrate, QP, RTCP e codec/decoder sem expor identificadores', () => {
    const prev: InboundVideoSample = {
      id: 'IT01V1',
      ssrc: 12345,
      codecId: 'COT01_96',
      timestamp: 1000,
      bytesReceived: 100_000,
      framesReceived: 205,
      jitterBufferDelay: 0.1,
      jitterBufferEmittedCount: 100,
      totalDecodeTime: 1.0,
      framesDecoded: 200,
      framesDropped: 1,
      qpSum: 6000,
      keyFramesDecoded: 2,
      pliCount: 1,
      nackCount: 3,
      firCount: 0,
      packetsLost: 0,
      jitter: 0.012,
      freezeCount: 0,
      totalFreezesDuration: 0,
      frameWidth: 1280,
      frameHeight: 720,
    };
    const curr: InboundVideoSample = {
      id: 'IT01V1',
      ssrc: 12345,
      codecId: 'COT01_96',
      timestamp: 3000,
      bytesReceived: 1_100_000,
      framesPerSecond: 30,
      framesReceived: 266,
      jitterBufferDelay: 0.16,
      jitterBufferEmittedCount: 104,
      totalDecodeTime: 1.3,
      framesDecoded: 260,
      framesDropped: 2,
      qpSum: 8100,
      keyFramesDecoded: 4,
      pliCount: 2,
      nackCount: 5,
      firCount: 1,
      packetsLost: 1,
      jitter: 0.015,
      freezeCount: 1,
      totalFreezesDuration: 0.45,
      frameWidth: 1280,
      frameHeight: 720,
      decoderImplementation: 'D3D11VideoDecoder',
      powerEfficientDecoder: true,
    };

    const res = computeVideoDiagnostic(
      prev,
      curr,
      { devicePixelRatio: 1.5, displayWidth: 1280, displayHeight: 720 },
      { mimeType: 'video/H264', sdpFmtpLine: 'level-asymmetry-allowed=1;packetization-mode=1;profile-level-id=42001f' },
    );

    expect(res).toEqual({
      jitterBufferMs: 15,
      jitterBufferDelay: 0.16,
      decodeMs: 5,
      jitterMs: 15,
      framesPerSecond: 30,
      bitrateKbps: 4000,
      qpAvg: 35,
      qpSum: 8100,
      framesDecoded: 260,
      framesReceived: 266,
      framesDropped: 2,
      keyFramesDecoded: 4,
      pliCount: 2,
      nackCount: 5,
      firCount: 1,
      packetsLost: 1,
      freezeCount: 1,
      totalFreezesDuration: 0.45,
      frameWidth: 1280,
      frameHeight: 720,
      devicePixelRatio: 1.5,
      displayWidth: 1280,
      displayHeight: 720,
      physicalDisplayWidth: 1920,
      physicalDisplayHeight: 1080,
      scaleFactor: 1.5,
      codec: 'video/H264',
      profileLevelId: '42001f',
      decoderImplementation: 'D3D11VideoDecoder',
      powerEfficientDecoder: true,
    });

    // Não expõe ID, SSRC, codecId, token, endereço ou SDP
    expect(Object.keys(res)).not.toContain('id');
    expect(Object.keys(res)).not.toContain('ssrc');
    expect(Object.keys(res)).not.toContain('codecId');

    const payload = videoDiagnosticToReportPayload(res);
    expect(payload.scale_factor).toBe(1.5);
    expect(payload.bitrate_kbps).toBe(4000);
    expect(payload.qp_avg).toBe(35);
    expect(payload.profile_level_id).toBe('42001f');
    expect(payload.power_efficient_decoder).toBe(true);
  });

  test('primeira amostra, campo ausente, divisor zero e delta negativo retornam null, nunca 0', () => {
    const base: InboundVideoSample = {
      id: 'IT01V1',
      ssrc: 12345,
      codecId: 'COT01_96',
      timestamp: 1000,
      bytesReceived: 50_000,
      jitterBufferDelay: 0.5,
      jitterBufferEmittedCount: 100,
      totalDecodeTime: 2.0,
      framesDecoded: 100,
      qpSum: 3000,
    };

    const first = computeVideoDiagnostic(null, base, {});
    expect(first.jitterBufferMs).toBeNull();
    expect(first.decodeMs).toBeNull();
    expect(first.bitrateKbps).toBeNull();
    expect(first.qpAvg).toBeNull();
    expect(first.scaleFactor).toBeNull();
    expect(first.framesDropped).toBeNull();
    expect(first.freezeCount).toBeNull();
    expect(first.totalFreezesDuration).toBeNull();
    expect(first.frameWidth).toBeNull();
    expect(first.frameHeight).toBeNull();
    expect(first.devicePixelRatio).toBeNull();
    expect(first.displayWidth).toBeNull();
    expect(first.displayHeight).toBeNull();

    const zeroDiv = computeVideoDiagnostic(base, {
      ...base,
      timestamp: 1000,
      jitterBufferDelay: 0.6,
      totalDecodeTime: 2.2,
      qpSum: 3200,
    });
    expect(zeroDiv.jitterBufferMs).toBeNull();
    expect(zeroDiv.decodeMs).toBeNull();
    expect(zeroDiv.qpAvg).toBeNull();
    expect(zeroDiv.bitrateKbps).toBeNull();

    const reset = computeVideoDiagnostic(base, {
      ...base,
      timestamp: 3000,
      bytesReceived: 1000,
      jitterBufferDelay: 0.1,
      jitterBufferEmittedCount: 10,
      totalDecodeTime: 0.2,
      framesDecoded: 10,
      qpSum: 100,
    });
    expect(reset.jitterBufferMs).toBeNull();
    expect(reset.decodeMs).toBeNull();
    expect(reset.qpAvg).toBeNull();
    expect(reset.bitrateKbps).toBeNull();

    const noInbound = computeVideoDiagnostic(base, null, {
      devicePixelRatio: 2,
      displayWidth: 800,
      displayHeight: 450,
    });
    expect(noInbound.jitterBufferMs).toBeNull();
    expect(noInbound.decodeMs).toBeNull();
    expect(noInbound.scaleFactor).toBeNull();
    expect(noInbound.devicePixelRatio).toBe(2);
    expect(noInbound.displayWidth).toBe(800);
    expect(noInbound.displayHeight).toBe(450);
    expect(noInbound.physicalDisplayWidth).toBe(1600);
    expect(noInbound.physicalDisplayHeight).toBe(900);
  });

  test('troca de report, SSRC ou codec torna deltas indisponíveis (null)', () => {
    const prev: InboundVideoSample = {
      id: 'IT01V1',
      ssrc: 111,
      codecId: 'codec-a',
      timestamp: 1000,
      bytesReceived: 100_000,
      jitterBufferDelay: 0.1,
      jitterBufferEmittedCount: 100,
      totalDecodeTime: 1.0,
      framesDecoded: 100,
      qpSum: 3000,
    };

    for (const mutated of [
      { ssrc: 222 },
      { codecId: 'codec-b' },
      { id: 'IT01V2' },
    ]) {
      const res = computeVideoDiagnostic(prev, {
        ...prev,
        ...mutated,
        timestamp: 3000,
        bytesReceived: 600_000,
        jitterBufferDelay: 0.2,
        jitterBufferEmittedCount: 120,
        totalDecodeTime: 1.2,
        framesDecoded: 120,
        qpSum: 3600,
      });
      expect(res.jitterBufferMs).toBeNull();
      expect(res.decodeMs).toBeNull();
      expect(res.qpAvg).toBeNull();
      expect(res.bitrateKbps).toBeNull();
    }
  });

  test('extrai apenas profile-level-id válido (6 hex) e ignora strings inválidas', () => {
    expect(extractProfileLevelId('profile-level-id=4D4028;packetization-mode=1')).toBe('4d4028');
    expect(extractProfileLevelId('packetization-mode=1')).toBeNull();
    expect(extractProfileLevelId('profile-level-id=xyz')).toBeNull();
    expect(extractProfileLevelId(null)).toBeNull();
  });

  test('formata todos os itens para exibição local com indisponível quando null', () => {
    const items = formatVideoDiagnosticItems(computeVideoDiagnostic(null, null, null));
    expect(items.length).toBe(19);
    expect(items.every((item) => item.value === 'indisponível')).toBe(true);
  });
});
