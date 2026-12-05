import type { VideoStats } from '@/components/ConsoleVideo';
import {
  formatVideoDiagnosticItems,
  type VideoDiagnostic,
  type VideoDiagnosticItem,
} from '@/lib/video-diagnostics';

export type AxisKey = 'rede' | 'video' | 'audio' | 'controles' | 'console';
export type AxisStatus = 'ok' | 'warn' | 'error' | 'unavailable';

export type DiagnosticAxis = {
  key: AxisKey;
  label: string;
  status: AxisStatus;
  detail: string;
};

export type SessionDiagnosticInput = {
  sessionId: string;
  reservationId: string;
  game: string;
  consoleName: string;
  inputDevice: string;
  simulated: boolean;
  consoleConnectionState?: string;
  vstats: VideoStats | null;
  muted: boolean;
  hasToken: boolean;
  inputStatus: string;
  hasAudioTrack: boolean | null;
  audioTrackEnabled: boolean | null;
  videoDiagnostic?: VideoDiagnostic | null;
};

export type SessionDiagnosticResult = {
  axes: DiagnosticAxis[];
  cause: string;
  action: string;
  technicalContext: Record<string, unknown>;
  summaryLines: string[];
  videoDiagnosticItems?: VideoDiagnosticItem[];
};

function browserFamily(): string {
  if (typeof navigator === 'undefined') return 'Outro';
  const ua = navigator.userAgent;
  if (ua.includes('Edg/')) return 'Edge';
  if (ua.includes('Firefox/')) return 'Firefox';
  if (ua.includes('Chrome/') && !ua.includes('Edg/')) return 'Chrome';
  if (ua.includes('Safari/') && !ua.includes('Chrome/')) return 'Safari';
  return 'Outro';
}

function osFamily(): string {
  if (typeof navigator === 'undefined') return 'Outro';
  const ua = navigator.userAgent;
  if (/iPhone|iPad|iPod/i.test(ua)) return 'iOS';
  if (/Android/i.test(ua)) return 'Android';
  if (/Windows/i.test(ua)) return 'Windows';
  if (/Mac OS X/i.test(ua)) return 'macOS';
  if (/Linux/i.test(ua)) return 'Linux';
  return 'Outro';
}

function detectedGamepads(): number | null {
  if (typeof navigator === 'undefined' || typeof navigator.getGamepads !== 'function') return null;
  try {
    return (navigator.getGamepads() || []).filter(Boolean).length;
  } catch {
    return null;
  }
}

export function buildSessionDiagnostic(
  input: SessionDiagnosticInput,
  netPingMs: number | null,
): SessionDiagnosticResult {
  const { vstats, consoleConnectionState, simulated, muted, hasAudioTrack, audioTrackEnabled, hasToken, inputDevice, inputStatus } = input;

  // 1. Rede
  const rtt = vstats?.rtt_ms ?? netPingMs;
  const jitter = vstats?.jitter_ms ?? null;
  const loss = vstats?.packet_loss_pct ?? null;
  let rede: DiagnosticAxis;
  if (rtt === null && jitter === null && loss === null) {
    rede = { key: 'rede', label: 'Rede', status: 'unavailable', detail: 'não disponível' };
  } else if ((loss !== null && loss >= 5) || (rtt !== null && rtt >= 150) || (jitter !== null && jitter >= 40)) {
    const parts = [
      rtt !== null ? `latência ${rtt} ms` : null,
      jitter !== null ? `variação ${jitter} ms` : null,
      loss !== null ? `perda ${loss}%` : null,
    ].filter(Boolean);
    rede = { key: 'rede', label: 'Rede', status: 'error', detail: parts.join(' · ') };
  } else if ((loss !== null && loss >= 1.5) || (rtt !== null && rtt >= 90)) {
    const parts = [rtt !== null ? `latência ${rtt} ms` : null, loss !== null ? `perda ${loss}%` : null].filter(Boolean);
    rede = { key: 'rede', label: 'Rede', status: 'warn', detail: parts.join(' · ') };
  } else {
    const parts = [
      rtt !== null ? `latência ${rtt} ms` : null,
      jitter !== null ? `variação ${jitter} ms` : null,
      loss !== null ? `perda ${loss}%` : null,
    ].filter(Boolean);
    rede = { key: 'rede', label: 'Rede', status: 'ok', detail: parts.join(' · ') };
  }

  // 2. Vídeo
  let video: DiagnosticAxis;
  if (simulated) {
    video = { key: 'video', label: 'Vídeo', status: 'ok', detail: 'Sessão simulada (sem vídeo real)' };
  } else if (consoleConnectionState === 'reconnecting' || consoleConnectionState === 'failed') {
    video = {
      key: 'video',
      label: 'Vídeo',
      status: 'error',
      detail: consoleConnectionState === 'reconnecting' ? 'Reconectando ao console' : 'Conexão com o console falhou',
    };
  } else if (vstats?.fps == null && vstats?.bitrate_kbps == null) {
    video = { key: 'video', label: 'Vídeo', status: 'unavailable', detail: 'não disponível' };
  } else {
    const fpsTxt = vstats.fps != null ? `${vstats.fps} FPS` : 'FPS não disponível';
    const bpsTxt = vstats.bitrate_kbps != null ? `${vstats.bitrate_kbps} kbps` : 'taxa não disponível';
    const low = (vstats.fps != null && vstats.fps < 20) || (vstats.bitrate_kbps != null && vstats.bitrate_kbps < 800);
    video = { key: 'video', label: 'Vídeo', status: low ? 'warn' : 'ok', detail: `${fpsTxt} · ${bpsTxt}` };
  }

  // 3. Áudio
  let audio: DiagnosticAxis;
  if (simulated) {
    audio = { key: 'audio', label: 'Áudio', status: 'unavailable', detail: 'não disponível' };
  } else if (hasAudioTrack === false) {
    audio = { key: 'audio', label: 'Áudio', status: 'warn', detail: 'Sem trilha de áudio ativa no stream' };
  } else if (muted) {
    audio = { key: 'audio', label: 'Áudio', status: 'warn', detail: 'Som mutado no player' };
  } else if (hasAudioTrack === true && audioTrackEnabled !== false) {
    audio = { key: 'audio', label: 'Áudio', status: 'ok', detail: 'Trilha de áudio ativa' };
  } else {
    audio = { key: 'audio', label: 'Áudio', status: 'unavailable', detail: 'não disponível' };
  }

  // 4. Controles
  const gpCount = detectedGamepads();
  let controles: DiagnosticAxis;
  if (!hasToken) {
    controles = { key: 'controles', label: 'Controles', status: 'error', detail: 'Sem token de controle nesta aba' };
  } else if (inputDevice === 'gamepad' && gpCount === 0) {
    controles = { key: 'controles', label: 'Controles', status: 'warn', detail: `Nenhum controle detectado · entrada: ${inputStatus || 'não disponível'}` };
  } else {
    const gpTxt = gpCount === null ? 'gamepad não disponível' : gpCount > 0 ? `${gpCount} controle(s) detectado(s)` : 'teclado/mouse';
    controles = { key: 'controles', label: 'Controles', status: 'ok', detail: `${gpTxt} · ${inputStatus || 'pronto'}` };
  }

  // 5. Console
  let consoleAx: DiagnosticAxis;
  if (consoleConnectionState === 'failed') {
    consoleAx = { key: 'console', label: 'Console', status: 'error', detail: 'Falha na comunicação com o console' };
  } else if (consoleConnectionState === 'reconnecting') {
    consoleAx = { key: 'console', label: 'Console', status: 'warn', detail: 'Reconectando ao console' };
  } else if (consoleConnectionState === 'connected') {
    consoleAx = { key: 'console', label: 'Console', status: 'ok', detail: simulated ? 'Simulador conectado' : 'Conectado' };
  } else {
    consoleAx = { key: 'console', label: 'Console', status: 'unavailable', detail: 'não disponível' };
  }

  const axes = [rede, video, audio, controles, consoleAx];

  // Causa provável e orientação acionável com base apenas nos sinais observados.
  let cause = 'Sinais dentro do esperado ou aguardando medição.';
  let action = 'Se o problema continuar, abra um chamado abaixo sem encerrar sua sessão.';
  if (consoleAx.status === 'error' || consoleAx.status === 'warn') {
    cause = 'Instabilidade na conexão entre o console e o servidor.';
    action = 'Aguarde a reconexão automática; seu tempo perdido por falha do console é protegido.';
  } else if (!hasToken) {
    cause = 'Esta aba não está com o controle ativo da sessão.';
    action = 'Volte para a sala de espera ou clique em "Jogar aqui" para retomar o controle.';
  } else if (rede.status === 'error' || rede.status === 'warn') {
    cause = 'Latência alta ou perda de pacotes na sua rede.';
    action = 'Prefira cabo de rede ou Wi-Fi 5 GHz, pause downloads e aproxime-se do roteador.';
  } else if (video.status === 'warn') {
    cause = 'Taxa de vídeo ou FPS abaixo do ideal.';
    action = 'Verifique se há outros aplicativos consumindo banda no aparelho.';
  } else if (audio.status === 'warn') {
    cause = muted ? 'O áudio do vídeo está mutado no navegador.' : 'O stream chegou sem trilha de áudio ativa.';
    action = muted ? 'Clique no ícone de som no vídeo ou pressione Alt+M.' : 'Recarregue a imagem ou abra um chamado se o jogo continuar mudo.';
  } else if (controles.status === 'warn') {
    cause = 'Nenhum controle USB/Bluetooth foi detectado pelo navegador.';
    action = 'Pressione qualquer botão do controle para ativá-lo ou use o controle na tela.';
  }

  const axesMap: Record<string, { status: AxisStatus; detail: string }> = {};
  for (const a of axes) axesMap[a.key] = { status: a.status, detail: a.detail };

  const technicalContext: Record<string, unknown> = {
    session_id: input.sessionId,
    reservation_id: input.reservationId,
    console_name: input.consoleName,
    game: input.game,
    input_device: inputDevice,
    simulated,
    ...(consoleConnectionState ? { console_connection_state: consoleConnectionState } : {}),
    ...(netPingMs !== null ? { net_ping_ms: netPingMs } : {}),
    ...(vstats ? {
      webrtc: Object.fromEntries(
        Object.entries({
          fps: vstats.fps,
          bitrate_kbps: vstats.bitrate_kbps,
          rtt_ms: vstats.rtt_ms,
          jitter_ms: vstats.jitter_ms,
          packet_loss_pct: vstats.packet_loss_pct,
        }).filter(([, v]) => v !== null && v !== undefined),
      ),
    } : {}),
    audio: {
      muted,
      ...(hasAudioTrack !== null ? { has_audio_track: hasAudioTrack } : {}),
      ...(audioTrackEnabled !== null ? { audio_track_enabled: audioTrackEnabled } : {}),
    },
    ...(gpCount !== null ? { gamepad: { connected: gpCount > 0, count: gpCount } } : {}),
    client: { browser_family: browserFamily(), os_family: osFamily() },
    diagnostic: { summary: cause, axes: axesMap },
  };

  const summaryLines = [
    `Jogo e console: ${input.game} (${input.consoleName})`,
    `Rede: ${rede.detail}`,
    `Vídeo: ${video.detail}`,
    `Áudio: ${audio.detail}`,
    `Controles: ${controles.detail}`,
    `Console: ${consoleAx.detail}`,
    `Navegador/SO: ${browserFamily()} / ${osFamily()}`,
  ];

  const videoDiagnosticItems = input.videoDiagnostic
    ? formatVideoDiagnosticItems(input.videoDiagnostic)
    : undefined;

  return {
    axes,
    cause,
    action,
    technicalContext,
    summaryLines,
    ...(videoDiagnosticItems ? { videoDiagnosticItems } : {}),
  };
}
