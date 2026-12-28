'use client';
import { useCallback, useEffect, useRef, useState, type ReactNode } from 'react';
import { Loader2, RefreshCw, Volume2, VolumeX } from 'lucide-react';
import { csrfToken } from '@/lib/api';
import { collectIceDiagnostic, collectTurnUsage, serializeBrowserIce, collectDecoderCapabilities } from '@/lib/ice-diagnostics';
import { registerWebRtcControls } from '@/lib/webrtc-controls';
import { applyJitterTarget, currentTuning, nativeVideoSize, separateAudioMsid } from '@/lib/tuning';
import {
  inferVideoFailureOrigin,
  videoOverlayText,
  videoRetryExhaustedText,
  type FailureOrigin,
  type RetryableVideoFailureCause,
  type VideoFailureCause,
} from '@/lib/consoleConnectionText';
import { recordReconnectEvent } from '@/lib/reconnect-diagnostics';
import {
  computeVideoDiagnostic,
  videoDiagnosticToReportPayload,
  type CodecVideoSample,
  type InboundVideoSample,
  type VideoDiagnostic,
  type VideoDisplaySample,
} from '@/lib/video-diagnostics';

export type VideoStats = { fps: number | null; bitrate_kbps: number | null; rtt_ms: number | null; jitter_ms: number | null; packet_loss_pct: number | null };
type Phase = 'connecting' | 'retrying' | 'live' | 'failed';
type FailureCause = VideoFailureCause;
const MAX_AUTO = 8;          // Falhas consecutivas sem imagem, incluindo a tentativa inicial.
const RETRY_MS = 6000;
const RECOVERY_RETRY_MS = 10000; // agente se recuperando: sem contar tentativa (a API aceita 20 ofertas/min)
const FIRST_FRAME_MS = 20000;   // conta a partir da resposta aplicada (quando o ICE realmente começa)
const SIGNALING_MS = 35000;     // oferta/resposta pela API: leva ~8 s (até 12 s) mesmo no Wi-Fi
const DIAG_REPORT_INTERVAL_MS = 10000; // amostragem da telemetria de diagnóstico (somente opt-in/admin)
type Probe = { stamp: number; sentAt: number; receivedAt: number; rtt: number | null };

function clientFamilies(): { browser_family: string; os_family: string } {
  if (typeof navigator === 'undefined') return { browser_family: 'Outro', os_family: 'Outro' };
  const ua = navigator.userAgent || '';
  const browser_family = ua.includes('Edg/') ? 'Edge'
    : ua.includes('Firefox/') ? 'Firefox'
      : ua.includes('Chrome/') && !ua.includes('Edg/') ? 'Chrome'
        : ua.includes('Safari/') && !ua.includes('Chrome/') ? 'Safari' : 'Outro';
  const os_family = /iPhone|iPad|iPod/i.test(ua) ? 'iOS'
    : /Android/i.test(ua) ? 'Android'
      : /Windows/i.test(ua) ? 'Windows'
        : /Mac OS X/i.test(ua) ? 'macOS'
          : /Linux/i.test(ua) ? 'Linux' : 'Outro';
  return { browser_family, os_family };
}

function iceRoundTrip(report: RTCStatsReport): number | null {
  let selected: string | undefined;
  report.forEach((item) => { if (item.type === 'transport' && item.selectedCandidatePairId) selected = item.selectedCandidatePairId; });
  const pair = selected ? report.get(selected) : Array.from(report.values()).find((item) =>
    item.type === 'candidate-pair' && item.state === 'succeeded' && item.nominated);
  if (Number.isFinite(pair?.currentRoundTripTime)) return pair.currentRoundTripTime * 1000;
  if (pair?.responsesReceived > 0 && Number.isFinite(pair.totalRoundTripTime)) {
    return pair.totalRoundTripTime * 1000 / pair.responsesReceived;
  }
  return null;
}

/**
 * Vídeo do console (WebRTC). A oferta vai para a API com o token de controle; o agente do console responde.
 * Métricas vêm do próprio navegador (getStats): valores medidos, nunca estimados.
 */
/** Tablet Android em "site para computador" (diz Linux): o dedo é o ponteiro principal. Só escolhe o vídeo. */
function androidTabletHint() {
  return typeof navigator !== 'undefined' && /Linux/i.test(navigator.userAgent ?? '') && navigator.maxTouchPoints > 0
    && typeof window !== 'undefined' && typeof window.matchMedia === 'function'
    && window.matchMedia('(pointer: coarse)').matches; // caneta ou mouse ligados ao tablet não mudam o principal
}

export default function ConsoleVideo({ badge, sessionId, token, muted, paused = false, videoGeneration = 0, reconnecting = false, reconnectSeconds, diagVideo = false, reportVideoDiag = false, onToggleSound, onStats, onVideoDiag, awaitingVideo = false, onVideoReady, hadVideo = true }: {
  badge?: ReactNode; sessionId: string; token: string; muted: boolean; onToggleSound: () => void; onStats?: (s: VideoStats | null) => void;
  onVideoDiag?: (d: VideoDiagnostic | null) => void;
  paused?: boolean; videoGeneration?: number; reconnecting?: boolean; reconnectSeconds?: number | null; diagVideo?: boolean; reportVideoDiag?: boolean;
  awaitingVideo?: boolean; onVideoReady?: () => void; hadVideo?: boolean;
}) {
  const video = useRef<HTMLVideoElement>(null);
  useEffect(() => {
    const element = video.current;
    if (!element || !currentTuning().nativeVideo) return;
    const update = () => {
      const size = nativeVideoSize(element.videoWidth, element.videoHeight, window.devicePixelRatio);
      element.style.setProperty('--native-video-width', size.maxWidth);
      element.style.setProperty('--native-video-height', size.maxHeight);
    };
    element.classList.add('cv-native-video');
    update();
    element.addEventListener('loadedmetadata', update);
    element.addEventListener('resize', update); // resolução adaptativa/reconexão
    window.addEventListener('resize', update); // rotacao, fullscreen e mudanca de DPR
    // DPR pode mudar sem resize ao mover a janela entre monitores.
    let density: MediaQueryList;
    const watchDensity = () => {
      density?.removeEventListener('change', watchDensity);
      update();
      density = window.matchMedia('(resolution: ' + window.devicePixelRatio + 'dppx)');
      density.addEventListener('change', watchDensity);
    };
    watchDensity();
    return () => {
      element.removeEventListener('loadedmetadata', update);
      element.removeEventListener('resize', update);
      window.removeEventListener('resize', update);
      density.removeEventListener('change', watchDensity);
      element.classList.remove('cv-native-video');
      element.style.removeProperty('--native-video-width');
      element.style.removeProperty('--native-video-height');
    };
  }, []);
  const pcRef = useRef<RTCPeerConnection | null>(null);
  const controlRef = useRef<RTCDataChannel | null>(null);
  const probe = useRef<Probe>({ stamp: 0, sentAt: 0, receivedAt: 0, rtt: null });
  const [phase, setPhase] = useState<Phase>('connecting');
  const [error, setError] = useState('');
  const [failureOrigin, setFailureOrigin] = useState<FailureOrigin>('unknown');
  const [fpsWarning, setFpsWarning] = useState('');
  const [capacityWarning, setCapacityWarning] = useState('');
  const [attempt, setAttempt] = useState(0);
  // A previous peer's live state cannot reveal retained pixels on a new render.
  const mediaIdentity = JSON.stringify([sessionId, token, videoGeneration, attempt]);
  const [visibleMedia, setVisibleMedia] = useState<string | null>(null);
  const showVideo = !paused && phase === 'live' && visibleMedia === mediaIdentity;
  const last = useRef<{ t: number; bytes: number; frames: number; lost: number; recv: number } | null>(null);
  const lastDiag = useRef<InboundVideoSample | null>(null);
  const lastDiagReportAt = useRef<number>(0);
  const diagUploadBlocked = useRef<boolean>(false);
  const diagUploading = useRef<boolean>(false);
  const readyCallback = useRef(onVideoReady);
  readyCallback.current = onVideoReady;
  const awaitingVideoRef = useRef(awaitingVideo);
  awaitingVideoRef.current = awaitingVideo;

  const call = useCallback(async (path: string, init?: RequestInit) => {
    const res = await fetch(`/api/sessions/${sessionId}/${path}`, { ...init, headers: { 'Content-Type': 'application/json', 'X-Input-Token': token, 'X-CSRF-Token': csrfToken(), ...(init?.headers || {}) } });
    const body = await res.json().catch(() => ({}));
    if (!res.ok) throw Object.assign(new Error(body.detail || body.message || `Erro ${res.status}`), { status: res.status, code: body.code });
    return body;
  }, [sessionId, token]);
  // Tentativas automáticas (console reconectando, rede oscilando). Sessão encerrada/acesso revogado não tenta de novo.
  const auto = useRef(0);
  const retryTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const recovering = useRef(false);
  const pausedRef = useRef(paused);
  const previousEffect = useRef<{ attempt: number; paused: boolean; generation: number; sessionId: string; token: string } | null>(null);
  pausedRef.current = paused;
  useEffect(() => {
    if (typeof window === 'undefined' || typeof window.addEventListener !== 'function') return;
    const clearOfflineOrigin = () => setFailureOrigin((prev) => (prev === 'player_network' ? 'unknown' : prev));
    window.addEventListener('online', clearOfflineOrigin);
    return () => window.removeEventListener('online', clearOfflineOrigin);
  }, []);
  const retryLater = useCallback((cause: RetryableVideoFailureCause, origin: FailureOrigin) => {
    if (pausedRef.current || retryTimer.current) return;
    setFailureOrigin(origin);
    if (!recovering.current) auto.current += 1;
    if (auto.current >= MAX_AUTO) {
      setPhase('failed');
      setError(videoRetryExhaustedText({ cause, origin, maxAttempts: MAX_AUTO }));
      return;
    }
    setPhase('retrying');
    retryTimer.current = setTimeout(() => { retryTimer.current = null; setAttempt((x) => x + 1); },
      recovering.current ? RECOVERY_RETRY_MS : RETRY_MS);
  }, []);

  useEffect(() => {
    const previous = previousEffect.current;
    const changes = previous ? (previous.attempt !== attempt ? 1 : 0) | (previous.paused !== paused ? 2 : 0) |
      (previous.generation !== videoGeneration ? 4 : 0) | (previous.sessionId !== sessionId || previous.token !== token ? 8 : 0) : 0;
    previousEffect.current = { attempt, paused, generation: videoGeneration, sessionId, token };
    if (!paused) recordReconnectEvent(sessionId, token, { event: 'peer', cause: previous ? 'dependencias' : 'inicial',
      attempt: Math.min(attempt, 1000), changes });
    let closed = false;
    const pc = { current: null as RTCPeerConnection | null };
    let unregisterControl: (() => void) | null = null;
    let frameCallback: number | null = null;
    let readyTimer: ReturnType<typeof setTimeout> | null = null;
    let firstFrameTimer: ReturnType<typeof setTimeout> | null = null;
    let capacityTimer: ReturnType<typeof setTimeout> | null = null;
    let recoveryPoll: ReturnType<typeof setInterval> | null = null;
    // Cancela o prazo de falta de vaga (quadro novo, falha ou saída).
    const stopCapacityWait = () => {
      if (capacityTimer) clearTimeout(capacityTimer);
      if (recoveryPoll) clearInterval(recoveryPoll);
      capacityTimer = null; recoveryPoll = null;
    };
    let attemptFailed = false;
    let hasFrame = false;
    const attemptNumber = auto.current + 1;
    const startedAt = performance.now();
    let answerAt: number | null = null;
    let iceAt: number | null = null;
    const timing = (etapa: string, motivo?: string) => {
      const now = performance.now();
      console.debug('[vídeo tempos]', { tentativa: attemptNumber, etapa,
        tempo_ms: Math.max(0, Math.round(now - startedAt)),
        desde_resposta_ms: answerAt === null ? null : Math.max(0, Math.round(now - answerAt)),
        desde_ice_ms: iceAt === null ? null : Math.max(0, Math.round(now - iceAt)),
        ...(motivo ? { motivo } : {}) });
    };
    let usageTimer: ReturnType<typeof setInterval> | null = null;
    let iceDiagTimer: ReturnType<typeof setInterval> | null = null;
    let usageBytes = 0, directBytes = 0, lastUsageBytes = 0, selectedRelay = false;
    let lastUsageReport = Date.now(), sampling = false, sending = false, finalUsageRequested = false;
    let pendingUsage: { id: string; bytes: number; via_relay: boolean } | null = null;
    const sendUsage = async () => {
      if (sending) return;
      if (!pendingUsage && usageBytes + directBytes > 0) {
        pendingUsage = { id: crypto.randomUUID(), bytes: usageBytes || directBytes, via_relay: usageBytes > 0 };
        usageBytes = 0; directBytes = 0;
      }
      if (!pendingUsage) return;
      sending = true;
      try {
        await call('turn-usage', { method: 'POST', keepalive: true,
          headers: { 'X-Turn-Report-ID': pendingUsage.id },
          body: JSON.stringify({ via_relay: pendingUsage.via_relay, bytes: pendingUsage.bytes }) });
        pendingUsage = null;
      } catch { /* A próxima tentativa mantém o ID do relatório. */ }
      finally { sending = false; }
    };
    const sampleUsage = async (conn: RTCPeerConnection, final = false) => {
      finalUsageRequested ||= final;
      if (sampling) return;
      sampling = true;
      try {
        const usage = await collectTurnUsage(conn);
        if (usage) {
          selectedRelay = usage.via_relay;
          if (usage.via_relay) usageBytes += Math.max(0, usage.bytes - lastUsageBytes);
          else directBytes += Math.max(0, usage.bytes - lastUsageBytes);
          lastUsageBytes = usage.bytes;
        }
        if (finalUsageRequested || Date.now() - lastUsageReport >= 60000) {
          lastUsageReport = Date.now();
          await sendUsage();
          if (finalUsageRequested && !pendingUsage && usageBytes + directBytes > 0) await sendUsage();
        }
      } finally { sampling = false; }
    };
    const failAttempt = (
      cause: FailureCause,
      opts?: { terminalReason?: string; includeDiagnostic?: boolean; httpStatus?: number; errorCode?: string },
    ) => {
      if (closed || attemptFailed) return;
      attemptFailed = true;
      if (cause !== 'erro_sinalizacao') recovering.current = false;
      const includeDiagnostic = opts?.includeDiagnostic ?? true;
      timing('falha', cause);
      recordReconnectEvent(sessionId, token, { event: 'falha', cause, attempt: Math.min(attemptNumber, 1000),
        duration_ms: Math.min(86400000, Math.max(0, Math.round(performance.now() - startedAt))) });
      setVisibleMedia(null);
      if (video.current) {
        const stream = video.current.srcObject as MediaStream | null;
        stream?.getTracks?.().forEach((track) => track.stop?.());
        video.current.srcObject = null;
      }
      if (firstFrameTimer) clearTimeout(firstFrameTimer);
      stopCapacityWait();
      setCapacityWarning('');
      if (readyTimer) clearTimeout(readyTimer);
      const conn = pc.current;
      const finish = (summary: string) => {
        if (closed) return;
        if (includeDiagnostic) {
          console.debug('[vídeo ICE]', summary + (selectedRelay || summary.includes('par relay/') || summary.includes('/relay ')
            ? '; via relay' : ''));
        }
        if (conn && usageTimer) void sampleUsage(conn, true);
        if (usageTimer) clearInterval(usageTimer);
        if (iceDiagTimer) clearInterval(iceDiagTimer);
        abort.abort();
        conn?.close();
        if (opts?.terminalReason !== undefined || cause === 'acesso_encerrado' || cause === 'capacidade_esgotada') {
          setPhase('failed');
          setError(opts?.terminalReason ?? 'Não foi possível mostrar a imagem agora.');
        } else {
          const origin = inferVideoFailureOrigin({
            cause,
            online: typeof navigator !== 'undefined' && typeof navigator.onLine === 'boolean' ? navigator.onLine : undefined,
            httpStatus: opts?.httpStatus,
            errorCode: opts?.errorCode,
          });
          retryLater(cause, origin);
        }
      };
      if (!includeDiagnostic) { finish(''); return; }
      const diagnostic = collectIceDiagnostic(conn, abort.signal);
      if (typeof diagnostic === 'string') finish(diagnostic);
      else void diagnostic.then(finish);
    };
    let confirming = false;
    let confirmed = false;
    const confirmFrame = async () => {
      if (closed || attemptFailed) return;
      if (capacityTimer) { stopCapacityWait(); setCapacityWarning(''); }
      if (!hasFrame) {
        hasFrame = true;
        timing('primeiro_quadro');
        if (firstFrameTimer) clearTimeout(firstFrameTimer);
        auto.current = 0;
        recovering.current = false;
        setFailureOrigin('unknown');
        setVisibleMedia(mediaIdentity);
        setPhase('live');
      }
      if (confirmed || confirming || !awaitingVideoRef.current) return;
      confirming = true;
      try {
        await call('video-ready', { method: 'POST', signal: abort.signal,
          body: JSON.stringify({ video_generation: videoGeneration }) });
        if (!closed && !attemptFailed) { confirmed = true; readyCallback.current?.(); }
      } catch {
        if (!closed && !attemptFailed) readyTimer = setTimeout(confirmFrame, 1500);
      } finally { confirming = false; }
    };
    if (paused) { setPhase('retrying'); return; }
    if (auto.current >= MAX_AUTO) { setPhase('failed'); return; }
    const abort = new AbortController();
    firstFrameTimer = setTimeout(() => failAttempt('timeout_sinalizacao'), SIGNALING_MS);
    const element = video.current;
    const legacyFrame = () => {
      if (element && typeof element.requestVideoFrameCallback !== 'function'
        && element.readyState >= 2 && element.videoWidth > 0 && element.videoHeight > 0) void confirmFrame();
    };
    element?.addEventListener?.('loadeddata', legacyFrame);
    (async () => {
      if (typeof navigator === 'undefined' || navigator.onLine !== false) {
        setFailureOrigin((prev) => (prev === 'player_network' ? 'unknown' : prev));
      }
      setPhase(auto.current || recovering.current ? 'retrying' : 'connecting'); setError(''); setFpsWarning(''); setCapacityWarning('');
      try {
        const cfg = await call('webrtc-config', { signal: abort.signal });
        if (closed || attemptFailed) return;
        const conn = new RTCPeerConnection({ iceServers: cfg.ice_servers || [] });
        pc.current = conn; pcRef.current = conn;
        if (cfg.turn_ticket && typeof conn.getStats === 'function') usageTimer = setInterval(() => { void sampleUsage(conn); }, 2000);
        const control = conn.createDataChannel('locaplay-controls', { ordered: false, maxRetransmits: 0 });
        controlRef.current = control;
        if (typeof window !== 'undefined' && new URLSearchParams(window.location?.search ?? '').get('diag') === '1') {
          let capabilitiesTimer: ReturnType<typeof setTimeout>;
          const capabilities = Promise.race([
            collectDecoderCapabilities(navigator),
            new Promise<Record<string, unknown>>(resolve => { capabilitiesTimer = setTimeout(() => resolve({}), 1500); }),
          ]).catch(() => ({})).finally(() => clearTimeout(capabilitiesTimer));
          let collecting = false;
          const sampleIce = async () => {
            if (collecting || closed || control.readyState !== 'open' || control.bufferedAmount >= 1024) return;
            collecting = true;
            try {
              const report = await conn.getStats();
              const payload = serializeBrowserIce(report, await capabilities);
              if (payload && !closed && control.readyState === 'open' && control.bufferedAmount < 1024)
                control.send(payload);
            } catch { /* diagnóstico não interfere na sessão */ }
            finally { collecting = false; }
          };
          control.addEventListener('open', () => { void sampleIce(); });
          iceDiagTimer = setInterval(() => { void sampleIce(); }, 10000);
        }
        const controlLost = () => {
          if (!closed && conn === pcRef.current) failAttempt('controle_caiu');
        };
        control.addEventListener('close', controlLost);
        control.addEventListener('error', controlLost);
        control.onmessage = (event) => {
          if (closed || conn !== pcRef.current) return;
          try {
            const { pong, reason } = JSON.parse(event.data);
            if (reason === 'capacidade_esgotada') {
              try { control.send('capacity-ack'); } catch { /* O agente interrompe os avisos após o prazo. */ }
              if (!capacityTimer) {
                if (firstFrameTimer) { clearTimeout(firstFrameTimer); firstFrameTimer = null; }
                setCapacityWarning('O vídeo está indisponível. Estamos tentando recuperá-lo.');
                capacityTimer = setTimeout(() => failAttempt('capacidade_esgotada', { terminalReason: 'O vídeo continua indisponível. Toque em Tentar de novo.', includeDiagnostic: false }), 20000);
                if (video.current && frameCallback === null && typeof video.current.requestVideoFrameCallback === 'function') {
                  frameCallback = video.current.requestVideoFrameCallback(() => { frameCallback = null; void confirmFrame(); });
                } else if (typeof video.current?.requestVideoFrameCallback !== 'function' && typeof conn.getStats === 'function') {
                  // Navegador antigo: o "loadeddata" não se repete; quadros decodificados mostram que o vídeo voltou.
                  let decoded: number | null = null;
                  recoveryPoll = setInterval(async () => {
                    const report = await conn.getStats().catch(() => null);
                    let frames: number | null = null;
                    report?.forEach((s) => {
                      const inbound = s as RTCInboundRtpStreamStats;
                      if (inbound.type === 'inbound-rtp' && inbound.kind === 'video') frames = inbound.framesDecoded ?? null;
                    });
                    if (frames === null || !recoveryPoll) return;
                    if (decoded !== null && frames > decoded) void confirmFrame();
                    decoded = frames;
                  }, 1000);
                }
              }
              return;
            }
            const sample = probe.current;
            if (pong !== sample.stamp) return;
            sample.receivedAt = performance.now();
            sample.rtt = sample.receivedAt - sample.sentAt;
          } catch { /* mensagem que não é uma resposta de latência */ }
        };
        unregisterControl = registerWebRtcControls(sessionId, control, currentTuning().fastMouse, currentTuning().fastAxes);
        conn.addTransceiver('video', { direction: 'recvonly' });
        conn.addTransceiver('audio', { direction: 'recvonly' });
        const tracks: MediaStreamTrack[] = [];
        const { jitterMs, separateAudio } = currentTuning();
        conn.ontrack = (e) => {
          if (closed || attemptFailed) return;
          applyJitterTarget(e.receiver, jitterMs);
          tracks.push(e.track);
          // iPhone/iPad (Safari e Chrome do iOS usam WebKit): acrescentar a trilha de vídeo a um MediaStream que já está
          // no <video> (ex.: o áudio chegou primeiro) NÃO atualiza a imagem — fica tela preta com som. Religa sempre
          // um MediaStream novo com todas as trilhas recebidas.
          const v = video.current;
          if (!v) return;
          v.srcObject = new MediaStream(tracks);
          v.play().catch(() => {});
          // Uma conexão ICE ou uma trilha recebida ainda não comprovam imagem.
          // Navegadores antigos confirmam pelo loadeddata, com dimensões válidas.
          if (e.track.kind === 'video' && typeof v.requestVideoFrameCallback === 'function') {
            frameCallback = v.requestVideoFrameCallback(() => { frameCallback = null; void confirmFrame(); });
          } else if (e.track.kind === 'video' && typeof v.addEventListener === 'function') {
            const withImage = () => { if (v.videoWidth > 0) void confirmFrame(); };
            v.addEventListener('loadeddata', withImage);
            v.addEventListener('resize', withImage);
          }
        };
        conn.onconnectionstatechange = () => {
          if (closed || attemptFailed) return;
          if (conn.connectionState === 'failed') failAttempt('conexao_falhou');
        };
        conn.oniceconnectionstatechange = () => {
          if (closed || attemptFailed || iceAt !== null) return;
          if (conn.iceConnectionState === 'connected' || conn.iceConnectionState === 'completed') {
            iceAt = performance.now();
            timing('ice');
          }
        };
        await conn.setLocalDescription(await conn.createOffer());
        // Espera a coleta de candidatos (máx. 3 s): a troca é feita numa única ida e volta.
        await new Promise<void>((ok) => {
          if (conn.iceGatheringState === 'complete') return ok();
          const t = setTimeout(ok, 3000);
          conn.onicegatheringstatechange = () => { if (conn.iceGatheringState === 'complete') { clearTimeout(t); ok(); } };
        });
        if (closed || attemptFailed) return;
        const res = await call('webrtc', { method: 'POST', signal: abort.signal, body: JSON.stringify({ offer: {
          type: 'offer', sdp: conn.localDescription?.sdp,
          ...(androidTabletHint() ? { video_android_tablet: true } : {}),
          ...(cfg.turn_ticket ? { turn_ticket: cfg.turn_ticket } : {}),
        } }) });
        if (closed || attemptFailed) return;
        if (res.answer?.controls_robust_enabled === true) {
          unregisterControl?.();
          unregisterControl = registerWebRtcControls(sessionId, control, currentTuning().fastMouse, currentTuning().fastAxes, true);
        }
        setFpsWarning(typeof res.message === 'string' && res.message.startsWith('Limitado a 30 FPS:') ? res.message : '');
        const answer = separateAudio && typeof res.answer?.sdp === 'string'
          ? { ...res.answer, sdp: separateAudioMsid(res.answer.sdp, true) }
          : res.answer;
        await conn.setRemoteDescription(answer);
        if (closed || attemptFailed) return;
        answerAt = performance.now();
        timing('sinalizacao');
        // O prazo do primeiro quadro só começa agora: antes disso o ICE nem tinha iniciado.
        if (firstFrameTimer) clearTimeout(firstFrameTimer);
        firstFrameTimer = hasFrame || capacityTimer ? null
          : setTimeout(() => failAttempt('timeout_primeiro_quadro'), FIRST_FRAME_MS);
      } catch (e) {
        if (closed || attemptFailed) return;
        const err = e as Error & { status?: number; code?: string };
        if (err.status === 403) {
          failAttempt('acesso_encerrado', { terminalReason: 'Sua sessão terminou ou o acesso ao controle foi encerrado nesta aba.' });
          return;
        }
        if (err.code === 'console_unconfigured') {
          failAttempt('erro_sinalizacao', { terminalReason: 'O console desta sessão está sem conexão configurada. Fale com o suporte pelo site.', includeDiagnostic: false });
          return;
        }
        if (err.code === 'n12_capacidade_host') {
          failAttempt('capacidade_esgotada', { terminalReason: 'O vídeo está ocupado no momento. Tente novamente em instantes.', includeDiagnostic: false });
          return;
        }
        recovering.current = err.code === 'agent_restart_pending';
        failAttempt('erro_sinalizacao', { includeDiagnostic: !recovering.current, httpStatus: err.status, errorCode: err.code });
      }
    })();
    return () => {
      closed = true;
      if (usageTimer) clearInterval(usageTimer);
      if (iceDiagTimer) clearInterval(iceDiagTimer);
      if (pc.current && usageTimer) void sampleUsage(pc.current, true);
      abort.abort();
      if (firstFrameTimer) clearTimeout(firstFrameTimer);
      stopCapacityWait();
      element?.removeEventListener?.('loadeddata', legacyFrame);
      if (readyTimer) clearTimeout(readyTimer);
      if (frameCallback !== null) video.current?.cancelVideoFrameCallback(frameCallback);
      if (retryTimer.current) { clearTimeout(retryTimer.current); retryTimer.current = null; }
      unregisterControl?.(); pc.current?.close(); pcRef.current = null; last.current = null; lastDiag.current = null;
      lastDiagReportAt.current = 0; diagUploadBlocked.current = false;
      if (video.current) {
        const stream = video.current.srcObject as MediaStream | null;
        stream?.getTracks?.().forEach((track) => track.stop?.());
        video.current.srcObject = null;
      }
      controlRef.current = null;
      probe.current = { stamp: 0, sentAt: 0, receivedAt: 0, rtt: null };
    };
  }, [call, attempt, retryLater, paused, videoGeneration, sessionId, token]);

  // Métricas reais do navegador, a cada 2 s.
  useEffect(() => {
    if (!onStats) return;
    if (phase !== 'live') {
      onStats(null);
      if (diagVideo) { lastDiag.current = null; onVideoDiag?.(null); }
      return;
    }
    const t = setInterval(async () => {
      const conn = pcRef.current;
      if (!conn) return;
      const rep = await conn.getStats().catch(() => null);
      if (conn !== pcRef.current) return;
      let inbound: RTCInboundRtpStreamStats | undefined;
      rep?.forEach((s) => {
        if (s.type === 'inbound-rtp' && (s as RTCInboundRtpStreamStats).kind === 'video') inbound = s as RTCInboundRtpStreamStats;
      });
      const now = performance.now();
      const sample = probe.current;
      const rtt = (rep && iceRoundTrip(rep)) ?? (now - sample.receivedAt < 8000 ? sample.rtt : null);
      const channel = controlRef.current;
      if (channel?.readyState === 'open' && channel.bufferedAmount < 1024) {
        sample.stamp += 1;
        sample.sentAt = now;
        try { channel.send(`ping:${sample.stamp}`); } catch { /* canal fechou durante a coleta */ }
      }
      if (diagVideo) {
        const raw = inbound as (RTCInboundRtpStreamStats & InboundVideoSample) | undefined;
        const rawCodec = (raw?.codecId && rep ? rep.get(raw.codecId) : undefined) as (RTCStats & CodecVideoSample) | undefined;
        const codecInfo: CodecVideoSample | null = rawCodec && rawCodec.type === 'codec' ? {
          mimeType: rawCodec.mimeType,
          sdpFmtpLine: rawCodec.sdpFmtpLine,
        } : null;
        const currSample: InboundVideoSample | null = raw ? {
          id: raw.id,
          ssrc: raw.ssrc,
          codecId: raw.codecId,
          timestamp: typeof raw.timestamp === 'number' && Number.isFinite(raw.timestamp) ? raw.timestamp : now,
          bytesReceived: raw.bytesReceived,
          framesPerSecond: raw.framesPerSecond,
          framesReceived: raw.framesReceived,
          jitterBufferDelay: raw.jitterBufferDelay,
          jitterBufferEmittedCount: raw.jitterBufferEmittedCount,
          totalDecodeTime: raw.totalDecodeTime,
          framesDecoded: raw.framesDecoded,
          framesDropped: raw.framesDropped,
          qpSum: raw.qpSum,
          keyFramesDecoded: raw.keyFramesDecoded,
          pliCount: raw.pliCount,
          nackCount: raw.nackCount,
          firCount: raw.firCount,
          packetsLost: raw.packetsLost,
          jitter: raw.jitter,
          freezeCount: raw.freezeCount,
          totalFreezesDuration: raw.totalFreezesDuration,
          frameWidth: raw.frameWidth,
          frameHeight: raw.frameHeight,
          decoderImplementation: raw.decoderImplementation,
          powerEfficientDecoder: raw.powerEfficientDecoder,
        } : null;
        const rect = video.current?.getBoundingClientRect();
        const display: VideoDisplaySample = {
          devicePixelRatio: typeof window !== 'undefined' ? window.devicePixelRatio : null,
          displayWidth: rect ? rect.width : null,
          displayHeight: rect ? rect.height : null,
        };
        const computed = computeVideoDiagnostic(lastDiag.current, currSample, display, codecInfo);
        onVideoDiag?.(computed);
        lastDiag.current = currSample;
        if (
          reportVideoDiag && currSample && !diagUploadBlocked.current && !diagUploading.current
          && (lastDiagReportAt.current === 0 || now - lastDiagReportAt.current >= DIAG_REPORT_INTERVAL_MS)
        ) {
          lastDiagReportAt.current = now;
          diagUploading.current = true;
          const families = clientFamilies();
          void call('video-diag', {
            method: 'POST',
            body: JSON.stringify({
              ...families,
              metrics: videoDiagnosticToReportPayload(computed),
            }),
          }).catch((err: { status?: number }) => {
            if (err?.status === 403) diagUploadBlocked.current = true;
          }).finally(() => {
            diagUploading.current = false;
          });
        }
      }
      if (!inbound) {
        onStats({ fps: null, rtt_ms: rtt === null ? null : Math.round(rtt), bitrate_kbps: null, jitter_ms: null, packet_loss_pct: null });
        return;
      }
      const bytes = inbound.bytesReceived ?? 0, frames = inbound.framesDecoded ?? 0;
      const lost = inbound.packetsLost ?? 0, recv = inbound.packetsReceived ?? 0;
      const p = last.current;
      last.current = { t: now, bytes, frames, lost, recv };
      const dt = p ? (now - p.t) / 1000 : 0, dLost = p ? lost - p.lost : 0, dRecv = p ? recv - p.recv : 0;
      onStats({
        fps: inbound.framesPerSecond ?? (p && dt > 0 ? Math.round((frames - p.frames) / dt) : null),
        bitrate_kbps: p && dt > 0 ? Math.round(((bytes - p.bytes) * 8) / dt / 1000) : null,
        rtt_ms: rtt !== null ? Math.round(rtt) : null,
        jitter_ms: inbound.jitter !== undefined ? Math.round(inbound.jitter * 1000) : null,
        packet_loss_pct: dLost + dRecv > 0 ? Math.round((dLost / (dLost + dRecv)) * 1000) / 10 : null,
      });
    }, 2000);
    return () => clearInterval(t);
  }, [phase, onStats, diagVideo, reportVideoDiag, onVideoDiag, call]);

  return (
    <div className="console-video">
      <video ref={video} autoPlay playsInline muted={muted} aria-label="Imagem do console"
        style={{ visibility: showVideo ? 'visible' : 'hidden' }}
        onLoadedMetadata={(e) => { e.currentTarget.play().catch(() => {}); }} />
      <div className="cv-top">
        {!paused && capacityWarning && <p className="cv-fps-warning" role="status">{capacityWarning}</p>}
        {!paused && phase === 'live' && fpsWarning && <p className="cv-fps-warning" role="status">{fpsWarning}</p>}
        {badge}
      </div>
      {!showVideo && (() => {
        const hasBannerStatus = reconnecting && hadVideo;
        const overlayTicks = (paused || phase === 'retrying') && typeof reconnectSeconds === 'number' && reconnectSeconds > 0;
        const announceContainer = !paused && (phase === 'failed' || phase === 'connecting')
          ? true
          : !hasBannerStatus && !overlayTicks;
        const announceTitleOnly = !announceContainer && !hasBannerStatus && overlayTicks;
        return (
          <div className="cv-overlay" role={announceContainer ? 'status' : undefined}>
            {paused ? (() => {
              const t = videoOverlayText({ mode: 'paused', hadVideo, reconnecting, reconnectSeconds });
              return <><Loader2 className="spin" size={36} aria-hidden /><p className="cv-title" role={announceTitleOnly ? 'status' : undefined}>{t.title}</p><p className="small">{t.body}</p></>;
            })()
              : phase === 'connecting' ? <><Loader2 className="spin" size={36} aria-hidden /><p className="cv-title">Sua partida já vai começar! 🎮</p>
              <p className="small">Estamos ligando a imagem do console para você. Pegue o controle — leva só alguns segundos.</p></>
              : phase === 'retrying' ? (() => {
                const t = videoOverlayText({
                  mode: recovering.current ? 'recovering' : 'retrying',
                  hadVideo,
                  reconnecting,
                  reconnectSeconds,
                  attempt: auto.current,
                  maxAttempts: MAX_AUTO,
                  origin: failureOrigin,
                });
                return <><Loader2 className="spin" size={36} aria-hidden /><p className="cv-title" role={announceTitleOnly ? 'status' : undefined}>{t.title}</p>
                  <p className="small">{t.body}</p></>;
              })()
              : <><p className="cv-title">Não foi possível mostrar a imagem agora</p><p className="small">{error}</p>
                <button className="btn sm cv-retry" onClick={() => { auto.current = 0; setFailureOrigin('unknown'); setAttempt((x) => x + 1); }}><RefreshCw size={14} aria-hidden />Tentar de novo</button></>}
          </div>
        );
      })()}
      {!paused && phase === 'live' && (
        <button className="cv-sound" onClick={onToggleSound} aria-keyshortcuts="Alt+F8" aria-label={muted ? 'Ativar som' : 'Silenciar'}>
          {muted ? <><VolumeX size={16} aria-hidden />Ativar som</> : <Volume2 size={16} aria-hidden />}</button>)}
    </div>
  );
}
