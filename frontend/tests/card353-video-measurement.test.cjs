const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const ts = require('typescript');
const vm = require('node:vm');

function loadTsModule(relPath) {
  const full = path.join(__dirname, '..', relPath);
  const src = fs.readFileSync(full, 'utf8');
  const compiled = ts.transpileModule(src, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
  }).outputText;
  const mod = { exports: {} };
  vm.runInNewContext(compiled, { exports: mod.exports, module: mod, require });
  return mod.exports;
}

const videoDiag = loadTsModule('src/lib/video-diagnostics.ts');
const videoQuality = loadTsModule('src/lib/video-quality.ts');

for (const live of [false, true]) {
  test(`card 361: identifica os dois trechos de bitrate sem alterar valores, sessão ${live}`, () => {
    const view = videoQuality.buildVideoQualityView({
      active_session: live, agent_reachable: true, network_route: 'internet_psn',
      configured: { console_request: { quality: 'high', bitrate_kbps: 10000 },
        player_webrtc: { panel_max_kbps: 6000 } },
      effective: live ? { bitrate_effective_kbps: 5800, bitrate_target_kbps: 6000 } : null,
      alerts: [],
    });
    assert.ok(view.consoleRows.some((row) => row.label === 'Pedido ao PS5 (console para o agente)'
      && row.value === '10.000 kbps (alta)'));
    assert.ok(view.playerRows.some((row) => row.label === 'Limite enviado ao jogador'
      && row.value.includes('6.000 kbps')));
    assert.match(view.bitrateExplanation, /pedido ao PS5.*console.*agente.*limite do painel.*jogador/i);
  });
}

test('video-diagnostics: calcula fator de escala, bitrate, QP médio, codec/profile e decoder sem PII', () => {
  const prev = {
    id: 'R1', ssrc: 99, codecId: 'C1', timestamp: 1000, bytesReceived: 200_000,
    jitterBufferDelay: 0.2, jitterBufferEmittedCount: 100, totalDecodeTime: 1.0,
    framesDecoded: 100, qpSum: 3000,
  };
  const curr = {
    id: 'R1', ssrc: 99, codecId: 'C1', timestamp: 3000, bytesReceived: 1_200_000,
    framesPerSecond: 30, framesReceived: 162, framesDecoded: 160, framesDropped: 2,
    jitterBufferDelay: 0.5, jitterBufferEmittedCount: 120, totalDecodeTime: 1.24,
    qpSum: 5160, keyFramesDecoded: 4, pliCount: 1, nackCount: 6, firCount: 0,
    packetsLost: 2, jitter: 0.014, freezeCount: 1, totalFreezesDuration: 0.25,
    frameWidth: 1280, frameHeight: 720,
    decoderImplementation: 'D3D11VideoDecoder', powerEfficientDecoder: true,
  };
  const d = videoDiag.computeVideoDiagnostic(
    prev, curr,
    { devicePixelRatio: 1.25, displayWidth: 1536, displayHeight: 864 },
    { mimeType: 'video/H264', sdpFmtpLine: 'packetization-mode=1;profile-level-id=42001F' },
  );
  assert.equal(d.physicalDisplayWidth, 1920);
  assert.equal(d.physicalDisplayHeight, 1080);
  assert.equal(d.scaleFactor, 1.5);
  assert.equal(d.bitrateKbps, 4000);
  assert.equal(d.qpAvg, 36);
  assert.equal(d.jitterMs, 14);
  assert.equal(d.jitterBufferMs, 15);
  assert.equal(d.decodeMs, 4);
  assert.equal(d.codec, 'video/H264');
  assert.equal(d.profileLevelId, '42001f');
  assert.equal(d.decoderImplementation, 'D3D11VideoDecoder');
  assert.equal(d.powerEfficientDecoder, true);
  assert.equal(d.keyFramesDecoded, 4);
  assert.equal(d.pliCount, 1);
  assert.equal(d.nackCount, 6);
  assert.equal(d.framesReceived, 162);

  const payload = videoDiag.videoDiagnosticToReportPayload(d);
  assert.equal(payload.scale_factor, 1.5);
  assert.equal(payload.qp_avg, 36);
  assert.equal(payload.id, undefined);
  assert.equal(payload.ssrc, undefined);
  assert.equal(payload.codecId, undefined);
});

test('video-quality: sessão ativa NVENC + H.264 mostra medido agora sem alertas', () => {
  const vmData = videoQuality.buildVideoQualityView({
    console_id: 'c1', platform_code: 'PS5', mode: 'effective',
    active_session: true, agent_reachable: true, network_route: 'internet_psn',
    configured: {
      console_request: { resolution: '720p', fps: 60, quality: 'high', bitrate_kbps: 10000, codec: 'H.264' },
      player_webrtc: { codec: 'H.264', encoder: 'h264_nvenc', hardware: 'nvenc', panel_max_kbps: 4000 },
    },
    effective: {
      codec: 'video/H264', profile_level: '42001f', encoder: 'h264_nvenc',
      resolution: [1280, 720], fps_received: 60, fps_sent: 30,
      bitrate_target_kbps: 4000, bitrate_effective_kbps: 3820, route_ice: 'direto',
      encoder_recreations_per_min: 0, forced_idrs: 0,
    },
    alerts: [],
  }, { scope: 'admin' });

  assert.equal(vmData.statusTone, 'live');
  assert.match(vmData.statusLabel, /Sessão ativa/i);
  assert.equal(vmData.alerts.length, 0);
  assert.ok(vmData.consoleRows.some((r) => r.value.includes('60 fps')));
  assert.ok(vmData.playerRows.some((r) => r.label === 'Bitrate efetivo' && r.value.includes('3.820')));
  assert.ok(vmData.playerRows.some((r) => r.label === 'Rota WebRTC' && r.value.includes('Direto')));
});

test('video-quality: alerta quando encoder != nvenc ou codec == VP8', () => {
  const viewVp8 = videoQuality.buildVideoQualityView({
    console_id: 'c1', platform_code: 'PS5', mode: 'effective',
    active_session: true, agent_reachable: true, network_route: 'internet_psn',
    configured: {
      console_request: { resolution: '720p', fps: 30, quality: 'medium', bitrate_kbps: 6000, codec: 'H.264' },
      player_webrtc: { panel_max_kbps: 4000 },
    },
    effective: {
      codec: 'video/VP8', encoder: 'libvpx', resolution: [1280, 720],
      fps_sent: 30, bitrate_effective_kbps: 2400, route_ice: 'turn',
    },
    alerts: [],
  });
  const codes = new Set(viewVp8.alerts.map((a) => a.code));
  assert.ok(codes.has('codec_vp8'));
  assert.ok(codes.has('encoder_not_nvenc'));
});

test('video-quality: sem sessão ativa identifica explicitamente que é configurado', () => {
  const viewIdle = videoQuality.buildVideoQualityView({
    console_id: 'c1', platform_code: 'PS5', mode: 'configured',
    active_session: false, agent_reachable: true, network_route: 'internet_psn',
    configured: {
      console_request: { resolution: '720p', fps: 60, quality: 'high', bitrate_kbps: 10000, codec: 'H.264' },
      player_webrtc: { codec: 'H.264', encoder: 'h264_nvenc', hardware: 'nvenc', fps_adaptive: true, panel_max_kbps: 4000 },
    },
    effective: null,
    alerts: [],
  });
  assert.equal(viewIdle.statusTone, 'configured');
  assert.match(viewIdle.statusLabel, /Configurado/i);
  assert.match(viewIdle.statusLabel, /sem sessão ativa/i);
  assert.equal(viewIdle.alerts.length, 0);
});

test('NativeConnection.tsx remove texto fixo mentiroso e usa VideoQualityPanel', () => {
  const src = fs.readFileSync(path.join(__dirname, '../src/components/NativeConnection.tsx'), 'utf8');
  assert.ok(!src.includes('Qualidade efetiva: H.264 · 720p · 30 fps · 6000 kbps'));
  assert.ok(src.includes('<VideoQualityPanel'));
});
