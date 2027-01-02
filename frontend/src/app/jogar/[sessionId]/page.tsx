'use client';

import { observeMobileFullscreen, observeMobileViewport } from '@/lib/mobileFullscreen';
import Link from 'next/link';
import { withDiagnosticQuery } from '@/lib/diagnostic-query';
import { useParams, useRouter } from 'next/navigation';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { CalendarPlus, Gamepad2, Headphones, Keyboard, ListOrdered, Maximize, Menu, Power, Unplug, Wifi, WifiOff, X, Loader2 } from 'lucide-react';
import ConsoleVideo, { type VideoStats } from '@/components/ConsoleVideo';
import SpectatorPreference from '@/components/SpectatorPreference';
import TouchGamepad from '@/components/TouchGamepad';
import { addWebRtcMouse, resetWebRtcControls, sendWebRtcControl } from '@/lib/webrtc-controls';
import { CustomizeLink, KeyLegend } from '@/components/KeyBindings';
import RequireAuth from '@/components/RequireAuth';
import SupportPanel from '@/components/SupportPanel';
import SessionRating from '@/components/SessionRating';
import SessionClock from '@/components/SessionClock';
import RecoveryPanel from '@/components/RecoveryPanel';
import RotateHint from '@/components/RotateHint';
import { GAMEPAD_BUTTONS } from '@/components/InputTester';
import { Alert, ErrorBox, Modal, Skeleton } from '@/components/ui';
import { api, ApiError, post } from '@/lib/api';
import { useAuth } from '@/lib/auth';
import { useApi, useServerClock } from '@/lib/hooks';
import { duration } from '@/lib/format';
import { sessionSecondsLeft, sessionTimeWarning } from '@/lib/sessionClock';
import { connectionBannerText, nextScreenLatch, reconnectSecondsLeft, SCREEN_COVER_MAX_MS, SCREEN_COVER_NO_CHECK_MS, screenRecoveryText, type ScreenLatch } from '@/lib/consoleConnectionText';
import { installInputSafety, isPlayerButtonBlocked } from '@/lib/input-state';
import { useFeatures } from '@/lib/features';
import { type Action, byCode, SESSION_SHORTCUTS, useBindings } from '@/lib/keymap';
import { toast } from '@/components/Toaster';
import type { InputCommand, StreamMetrics } from '@/lib/gamebridge';
import { currentTuning, lockPointer } from '@/lib/tuning';
import { computeVideoDiagnostic, isVideoDiagEnabled, type VideoDiagnostic } from '@/lib/video-diagnostics';
import { canAutoRestoreProfile, requiresExplicitEntry, shouldAutoJoinOnLoad } from '@/lib/playerEntry';
import { markReload, recordReconnectEvent, reloadCause } from '@/lib/reconnect-diagnostics';
import SessionMetrics from '@/components/SessionMetrics';
import ConnectionQuality, { useQualityPreference } from '@/components/ConnectionQuality';
import ForcedEndBanner from '@/components/ForcedEndBanner';
import { BusyButton, BusyOverlay } from '@/components/busy/Busy';

type State = { id: string; status: string; game: string; slug?: string; console: string; reservation_id?: string; contract_ends_at: string; server_time: string;
  spectator_broadcast_allowed: boolean; platform_code?: string;
  remaining_seconds: number; input_device: string; simulated: boolean; metrics: StreamMetrics | null; end_reason: string | null;
  profile_guard_enabled?: boolean; profile_generation?: number; profile_state?: string | null; profile_unavailable_since?: string | null;
  console_connection?: { state: string; since: string | null; deadline: string | null; video_generation: number;
    uncredited_seconds: number; recovery_available: boolean; reopening_game?: boolean; had_video?: boolean; screen_recovery?: string | null };
  continued_by?: { reservation_id: string; session_id: string } | null; connection_id?: string | null;
  forced_end_at?: string | null; forced_end_cause?: string | null };
const playerPollInterval = (state: State | null) => state?.status === 'active' &&
  (state.console_connection?.state === 'reconnecting' || state.console_connection?.state === 'player_connecting') ? 1250 : 5000;
// Botões do controle (índices do "standard mapping") que nunca são enviados ao console.
const BLOCKED_PAD: Record<number, string> = { 16: 'PS', 17: 'Touchpad' };
// "standard mapping": axes[0..3] = analógico esquerdo X/Y, direito X/Y (Y negativo = para cima, igual ao DS4).
const AXES = ['left_x', 'left_y', 'right_x', 'right_y'] as const;
type AxisName = typeof AXES[number];
const DEADZONE = 0.12;
const STICK_KEYS: Partial<Record<Action, [AxisName, number]>> = {
  ls_left: ['left_x', -1], ls_right: ['left_x', 1], ls_up: ['left_y', -1], ls_down: ['left_y', 1],
  rs_left: ['right_x', -1], rs_right: ['right_x', 1], rs_up: ['right_y', -1], rs_down: ['right_y', 1],
};
const END_REASON: Record<string, string> = { time_up: 'O tempo contratado terminou.', user_ended: 'Você encerrou a sessão.', admin: 'A sessão foi encerrada pela equipe.',
  failure: 'A sessão foi encerrada por uma falha da plataforma — o tempo perdido será compensado conforme a política.', no_show: 'A sessão terminou por ausência.' };

function Player() {
  const { sessionId } = useParams<{ sessionId: string }>();
  const router = useRouter();
  const { data: s, error, reload } = useApi<State>(`/sessions/${sessionId}`, 5000, 30000, playerPollInterval);
  const now = useServerClock(s?.server_time);
  const [token, setToken] = useState<string | null>(null);
  const reloadLogged = useRef(false);
  useEffect(() => {
    if (!token || reloadLogged.current) return;
    reloadLogged.current = true;
    const cause = reloadCause();
    if (cause) recordReconnectEvent(sessionId, token, { event: 'recarga', cause });
  }, [sessionId, token]);
  const [inputStatus, setInputStatus] = useState('aguardando');
  const screen = useRef<HTMLDivElement>(null);
  const area = useRef<HTMLDivElement>(null);       // vídeo + painel lateral (tela cheia leva os dois)
  const prev = useRef<boolean[]>([]);
  const axes = useRef<Record<string, number>>({});
  const [vstats, setVstats] = useState<VideoStats | null>(null);
  const [qualityOn, setQualityOn] = useQualityPreference();
  const toggleQuality = useCallback(() => setQualityOn(!qualityOn), [qualityOn, setQualityOn]);
  const [diagVideo, setDiagVideo] = useState(false);
  const [diagnosticSearch, setDiagnosticSearch] = useState('');
  const [videoDiag, setVideoDiag] = useState<VideoDiagnostic | null>(null);
  const { me } = useAuth();
  const isStaff = Boolean(me?.roles?.some((r) => r === 'operator' || r === 'admin' || r === 'superadmin'));
  useEffect(() => {
    try { setDiagVideo(isVideoDiagEnabled(window.location.search)); setDiagnosticSearch(window.location.search); } catch { setDiagVideo(false); }
  }, []);
  const [side, setSide] = useState<'support' | 'controls' | null>(null);
  const [unread, setUnread] = useState(0);
  const [confirmEnd, setConfirmEnd] = useState(false);
  const [ending, setEnding] = useState(false);
  const [leaving, setLeaving] = useState(false);
  // Saiu: o botão segue travado até a troca de tela; recusado, volta a valer.
  async function leave() {
    setLeaving(true);
    try { await post(`/sessions/${sessionId}/disconnect`); setToken(null); router.push('/sessoes'); }
    catch (error) { setLeaving(false); throw error; }
  }
  const [locked, setLocked] = useState(false);
  const [muted, setMuted] = useState(true);
  const features = useFeatures();
  const shareOn = features?.share_button_enabled === true;   // Share bloqueado por padrão (Parâmetros)
  const { bindings } = useBindings();
  const codeToAction = useMemo(() => byCode(bindings.keys), [bindings.keys]);
  const lastBlock = useRef<Record<string, number>>({});
  /** Avisa (no máximo a cada 4 s por botão) que o botão está bloqueado por segurança. */
  const warnBlocked = useCallback((name: string) => {
    const t = Date.now();
    if (t - (lastBlock.current[name] || 0) < 4000) return;
    lastBlock.current[name] = t;
    toast('error', `Botão ${name} bloqueado por segurança`);
  }, []);
  const channel = useRef<BroadcastChannel | null>(null);
  const [tabChecked, setTabChecked] = useState(false);
  const [duplicateTab, setDuplicateTab] = useState(false);
  const [displaced, setDisplaced] = useState(false);
  const [entryFailed, setEntryFailed] = useState(false);
  const entryAttempt = useRef(false);
  const activeConnection = useRef<string | null>(null);
  useEffect(() => {
    setTabChecked(false); setDuplicateTab(false); setDisplaced(false); entryAttempt.current = false;
    try { setToken(sessionStorage.getItem(`lp_input_${sessionId}`)); } catch { setToken(null); }
    if (typeof BroadcastChannel === 'undefined') { setTabChecked(true); return; }
    const bc = new BroadcastChannel(`locaplay-player-${sessionId}`);
    const tabId = `${Date.now()}-${Math.random()}`;
    channel.current = bc;
    bc.onmessage = (event) => {
      if (event.data?.type === 'probe' && event.data.connection) {
        let ownConnection: string | null = null;
        try { ownConnection = sessionStorage.getItem(`lp_conn_${sessionId}`); } catch { /* armazenamento indisponível */ }
        if (ownConnection === event.data.connection && ownConnection === activeConnection.current) bc.postMessage({ type: 'present', target: event.data.id });
      }
      if (event.data?.type === 'present' && event.data.target === tabId) setDuplicateTab(true);
      if (event.data === 'joined') { setDisplaced(true); void reload(); }
    };
    let storedConnection: string | null = null;
    try { storedConnection = sessionStorage.getItem(`lp_conn_${sessionId}`); } catch { /* armazenamento indisponível */ }
    bc.postMessage({ type: 'probe', id: tabId, connection: storedConnection });
    const timer = window.setTimeout(() => setTabChecked(true), 250);
    return () => { window.clearTimeout(timer); bc.close(); if (channel.current === bc) channel.current = null; };
  }, [sessionId, reload]);
  // Sessão contínua: a próxima reserva do jogador (mesmo jogo e console) começou logo em seguida. Entra nela sozinho.
  const [continuing, setContinuing] = useState(false);
  const [continuationFailed, setContinuationFailed] = useState(false);
  const continuationInFlight = useRef(false);
  const retryContinuationButton = useRef<HTMLButtonElement>(null);
  const attemptedContinuation = useRef<string | null>(null);
  const nextReservation = s && !['ready', 'active'].includes(s.status) ? s.continued_by?.reservation_id : undefined;
  const continueReservation = useCallback(() => {
    if (!nextReservation || continuationInFlight.current) return;
    continuationInFlight.current = true;
    setContinuing(true);
    setContinuationFailed(false);
    post<{ session_id: string; input_token: string; connection_id: string }>(`/reservations/${nextReservation}/join`,
      { input_device: s?.input_device === 'keyboard_mouse' ? 'keyboard_mouse' : 'gamepad' })
      .then((j) => {
        try { sessionStorage.setItem(`lp_input_${j.session_id}`, j.input_token); sessionStorage.setItem(`lp_conn_${j.session_id}`, j.connection_id); } catch { /* armazenamento indisponível */ }
        router.replace(withDiagnosticQuery(`/jogar/${j.session_id}`, window.location.search));
        continuationInFlight.current = false;
      })
      .catch(() => {
        continuationInFlight.current = false;
        setContinuing(false);
        setContinuationFailed(true);
        toast('error', 'Não foi possível continuar na próxima reserva. Tente de novo ou abra a sala de espera.');
      });
  }, [nextReservation, router, s?.input_device]);
  useEffect(() => {
    if (!nextReservation || attemptedContinuation.current === nextReservation) return;
    attemptedContinuation.current = nextReservation;
    continueReservation();
  }, [nextReservation, continueReservation]);
  useEffect(() => {
    if (continuationFailed) retryContinuationButton.current?.focus();
  }, [continuationFailed]);
  // Outra aba/aparelho entrou nesta sessão: o controle e o vídeo foram para lá. Avisa e permite retomar aqui.
  const [myConnection, setMyConnection] = useState<string | null>(null);
  useEffect(() => { try { setMyConnection(sessionStorage.getItem(`lp_conn_${sessionId}`)); } catch { setMyConnection(null); } }, [sessionId]);
  const takenOver = displaced || (!!s && s.status === 'active' && !!myConnection && !!s.connection_id && s.connection_id !== myConnection);
  activeConnection.current = !takenOver && s?.status === 'active' && s.connection_id === myConnection ? myConnection : null;
  const playerConnecting = s?.console_connection?.state === 'player_connecting';
  const reconnecting = s?.console_connection?.state === 'reconnecting' || playerConnecting;
  const profilePaused = s?.profile_state === 'interrompida';
  const manualEntryRequired = requiresExplicitEntry({
    profileGuardEnabled: s?.profile_guard_enabled,
    token,
    sessionStatus: s?.status,
    reservationId: s?.reservation_id,
  });
  useEffect(() => {
    if (!shouldAutoJoinOnLoad({
      tabChecked,
      sessionStatus: s?.status,
      reservationId: s?.reservation_id,
      profileGuardEnabled: s?.profile_guard_enabled,
      profilePaused,
      token,
      myConnection,
      sessionConnectionId: s?.connection_id,
      duplicateTab,
      takenOver,
      entryAttempted: entryAttempt.current,
    }) || !s?.reservation_id) return;
    entryAttempt.current = true;
    setEntryFailed(false);
    post<{ session_id: string; input_token: string; connection_id: string }>(`/reservations/${s.reservation_id}/join`,
      { input_device: s.input_device === 'keyboard_mouse' ? 'keyboard_mouse' : 'gamepad' })
      .then((j) => {
        try { sessionStorage.setItem(`lp_input_${j.session_id}`, j.input_token); sessionStorage.setItem(`lp_conn_${j.session_id}`, j.connection_id); } catch { /* armazenamento indisponível */ }
        setToken(j.input_token); setMyConnection(j.connection_id); setDisplaced(false); setDuplicateTab(false);
        channel.current?.postMessage('joined');
        void reload();
      })
      .catch(() => { setToken(null); setEntryFailed(true); });
  }, [tabChecked, s, token, myConnection, duplicateTab, takenOver, profilePaused, reload]);
  const [restoringProfile, setRestoringProfile] = useState(false);
  const [profileRestoreFailed, setProfileRestoreFailed] = useState(false);
  const inputAllowed = tabChecked && !duplicateTab && !!token && s?.status === 'active' && !reconnecting && !profilePaused && !restoringProfile && !profileRestoreFailed && !takenOver;
  const inputAllowedRef = useRef(false);
  inputAllowedRef.current = inputAllowed;
  const wasReconnecting = useRef(false);
  useEffect(() => {
    if (reconnecting) {
      prev.current = []; axes.current = {};
      if (document.pointerLockElement) document.exitPointerLock();
      setLocked(false);
    } else if (wasReconnecting.current && s?.status === 'active') {
      toast('ok', 'Console reconectado. A imagem e os controles estão voltando.');
    }
    wasReconnecting.current = reconnecting;
  }, [reconnecting, s?.status]);
  const [reclaiming, setReclaiming] = useState(false);
  async function playHere() {
    if (!s?.reservation_id) return;
    setReclaiming(true);
    try {
      const j = await post<{ session_id: string; input_token: string; connection_id: string }>(`/reservations/${s.reservation_id}/join`,
        { input_device: s.input_device === 'keyboard_mouse' ? 'keyboard_mouse' : 'gamepad' });
      try { sessionStorage.setItem(`lp_input_${j.session_id}`, j.input_token); sessionStorage.setItem(`lp_conn_${j.session_id}`, j.connection_id); } catch { /* */ }
      channel.current?.postMessage('joined');
      markReload('play_here');
      window.location.reload();                       // reabre vídeo e controle nesta aba
    } catch { toast('error', 'Não foi possível retomar aqui. Tente de novo.'); setReclaiming(false); }
  }
  const profileOutage = useRef(false);
  const previousProfileGeneration = useRef<number | undefined>(undefined);
  const profileRestorePending = useRef(false);
  useEffect(() => {
    if (!canAutoRestoreProfile({
      tabChecked,
      duplicateTab,
      token,
      myConnection,
      sessionConnectionId: s?.connection_id,
      profileGuardEnabled: s?.profile_guard_enabled,
      sessionStatus: s?.status,
      takenOver,
    }) || !s) return;
    if ((reconnecting && !playerConnecting) || profilePaused) { profileOutage.current = true; return; }
    const changed = previousProfileGeneration.current !== undefined && previousProfileGeneration.current !== s.profile_generation;
    previousProfileGeneration.current = s.profile_generation;
    if ((!profileOutage.current && !changed && !playerConnecting) || !s.reservation_id || profileRestorePending.current) return;
    profileOutage.current = false;
    profileRestorePending.current = true;
    setRestoringProfile(true);
    post<{ session_id: string; input_token: string; connection_id: string }>(`/reservations/${s.reservation_id}/join`,
      { input_device: s.input_device === 'keyboard_mouse' ? 'keyboard_mouse' : 'gamepad' })
      .then((j) => {
        try { sessionStorage.setItem(`lp_input_${j.session_id}`, j.input_token); sessionStorage.setItem(`lp_conn_${j.session_id}`, j.connection_id); } catch { /* armazenamento indisponível */ }
        setToken(j.input_token); setMyConnection(j.connection_id); setProfileRestoreFailed(false); reload();
      })
      .catch(() => setProfileRestoreFailed(true))
      .finally(() => { profileRestorePending.current = false; setRestoringProfile(false); });
  }, [s?.profile_guard_enabled, s?.profile_generation, s?.status, s?.reservation_id, s?.input_device, s?.connection_id, reconnecting, playerConnecting, profilePaused, takenOver, reload, tabChecked, duplicateTab, token, myConnection]);
  // Celular/tablet: controle na tela (liga sozinho em telas de toque) e "tela cheia" própria (o iPhone não deixa um
  // <div> entrar em tela cheia de verdade).
  const [touchMode, setTouchMode] = useState(false);
  const [mobileFull, setMobileFull] = useState(false);
  // Aparelho de toque, independente de o controle na tela estar ligado ou oculto.
  const [isMobile, setIsMobile] = useState(false);
  useEffect(() => {
    try { const coarse = window.matchMedia('(pointer: coarse)').matches; setTouchMode(coarse); setIsMobile(coarse); } catch { /* sem matchMedia */ }
  }, []);
  useEffect(() => {
    if (!isMobile) return;
    return observeMobileFullscreen(document, window.visualViewport, setMobileFull);
  }, [isMobile]);
  useEffect(() => {
    if (!isMobile || !mobileFull || !area.current) return;
    return observeMobileViewport(area.current, window);
  }, [isMobile, mobileFull]);
  const fullScreen = useCallback(() => {
    resetWebRtcControls(sessionId);
    window.dispatchEvent(new Event('locaplay-input-reset'));
    if (isMobile) {
      const next = !mobileFull;
      setMobileFull(next);
      if (next) {
        const request = document.documentElement.requestFullscreen?.();
        if (request) void request.then(() =>
          (window.screen as unknown as { orientation?: { lock?: (o: string) => Promise<void> } }).orientation?.lock?.('landscape')
        ).catch(() => {});
      } else if (document.fullscreenElement) document.exitFullscreen().catch(() => {});
      return;
    }
    if (document.fullscreenElement) void document.exitFullscreen().catch(() => {});
    else void area.current?.requestFullscreen?.().catch(() => {});
  }, [isMobile, mobileFull, sessionId]);
  const toggleSound = useCallback(() => {
    const video = screen.current?.querySelector('video');
    if (!video) return;
    video.muted = !video.muted;
    setMuted(video.muted);
    if (!video.muted) void video.play().catch(() => {});
  }, []);
  const send = useCallback((command: InputCommand) => {
    if (!token || !inputAllowedRef.current) return;
    if (command.type === 'button' && isPlayerButtonBlocked(command.name, shareOn)) {
      if (command.pressed) warnBlocked(command.name === 'share' ? 'Share' : command.name.toUpperCase());
      return;
    }
    if (s?.simulated) {
      void api(`/sessions/${sessionId}/input`, { method: 'POST', headers: { 'X-Input-Token': token }, json: { command } })
        .then(() => setInputStatus('ativo'))
        .catch((error: unknown) => {
          if (error instanceof ApiError && ['input_revoked', 'invalid_input_token'].includes(error.code)) {
            setInputStatus('revogado'); setToken(null); reload();
          } else setInputStatus('falha no simulador');
        });
      return;
    }
    // Input contínuo usa só o canal da sessão. HTTP concorrente podia chegar
    // depois da soltura/reconexão e reaplicar um valor antigo.
    setInputStatus(sendWebRtcControl(sessionId, command) ? 'ativo' : 'aguardando canal');
  }, [token, sessionId, shareOn, warnBlocked, s?.simulated, reload]);
  const sendAxis = useCallback((name: AxisName, v: number, force = false) => {
    if (!force && axes.current[name] === v) return;
    axes.current[name] = v;
    send({ type: 'axis', name, value: v });
  }, [send]);

  // ------------------------------------------------------------------ teclado, mouse e controle
  useEffect(() => {
    if (!inputAllowed) return;
    const held = new Set<Action>();
    const physicalKeys = new Map<string, Action>();
    const padAxes: Record<string, number> = { left_x: 0, left_y: 0, right_x: 0, right_y: 0 };
    // Digitando num campo (ex.: suporte): as teclas são do texto, não do console.
    const typing = (e: Event) => { const el = e.target as HTMLElement | null; return !!el && (el.isContentEditable || ['INPUT', 'TEXTAREA', 'SELECT'].includes(el.tagName)); };
    const stickFromKeys = () => {
      const v: Record<AxisName, number> = { left_x: 0, left_y: 0, right_x: 0, right_y: 0 };
      held.forEach((a) => { const m = STICK_KEYS[a]; if (m) v[m[0]] += m[1]; });
      return v;
    };
    const applyKeySticks = () => { const v = stickFromKeys(); sendAxis('left_x', v.left_x, true); sendAxis('left_y', v.left_y, true);
      sendAxis('right_x', v.right_x, true); sendAxis('right_y', v.right_y, true); };
    const press = (a: Action, down: boolean) => {
      if (STICK_KEYS[a]) { if (down) held.add(a); else held.delete(a); applyKeySticks(); return; }
      if (a === 'share' && !shareOn) { if (down) warnBlocked('Share'); return; }
      send({ type: 'button', name: a, pressed: down });
    };
    const isShortcut = (e: KeyboardEvent) => e.altKey && !e.shiftKey && !e.ctrlKey && !e.metaKey
      && (e.code === SESSION_SHORTCUTS.audio || e.code === SESSION_SHORTCUTS.fullscreen || e.code === SESSION_SHORTCUTS.quality);
    const keyDown = (e: KeyboardEvent) => { const a = codeToAction[e.code]; if (!a || e.repeat || typing(e) || isShortcut(e)) return; e.preventDefault(); physicalKeys.set(e.code, a); press(a, true); };
    const keyUp = (e: KeyboardEvent) => { physicalKeys.delete(e.code); const a = codeToAction[e.code]; if (a) press(a, false); };
    const onScreen = (e: Event) => !!screen.current && screen.current.contains(e.target as Node);
    const mouseDown = (e: MouseEvent) => {
      if (!onScreen(e)) return;
      // Botões sobre a imagem (Tentar de novo, Ativar som…) são cliques normais: não prendem o mouse nem viram comando.
      if (!document.pointerLockElement && (e.target as HTMLElement)?.closest('button, a, input, textarea, select')) return;
      const playing = (screen.current?.querySelector('video')?.videoWidth || 0) > 0;
      if (bindings.mouse_look && !document.pointerLockElement) {          // 1º clique só "prende" o mouse — e só com o jogo na tela
        if (playing) lockPointer(screen.current, currentTuning().rawMouse);
        return;
      }
      const a = codeToAction[`Mouse${e.button}`]; if (a) { e.preventDefault(); press(a, true); }
    };
    const mouseUp = (e: MouseEvent) => { const a = codeToAction[`Mouse${e.button}`]; if (a) press(a, false); };
    const mouseMove = (e: MouseEvent) => {
      if (!bindings.mouse_look || document.hidden || !document.hasFocus() || !screen.current
        || document.pointerLockElement !== screen.current || (!e.movementX && !e.movementY)) return;
      addWebRtcMouse(sessionId, e.movementX, e.movementY, bindings.mouse_sensitivity);
    };
    const noMenu = (e: MouseEvent) => { if (onScreen(e)) e.preventDefault(); };
    const lockChange = () => {
      const on = document.pointerLockElement === screen.current;
      setLocked(on);
      if (!on) blur();
      if (on) toast('ok', 'Mouse preso no jogo. Aperte Esc para liberar o cursor.');
    };
    const clearLocal = (event?: Event) => {
      if (!(event as CustomEvent<{ congestion?: boolean }> | undefined)?.detail?.congestion) physicalKeys.clear();
      held.clear(); prev.current = []; axes.current = {};
      AXES.forEach(name => { padAxes[name] = 0; });
    };
    const recoverKeys = () => {
      if (document.hidden || !document.hasFocus()) { physicalKeys.clear(); return; }
      for (const action of physicalKeys.values()) press(action, true);
    };
    const blur = () => {
      clearLocal();
      resetWebRtcControls(sessionId);
      window.dispatchEvent(new Event('locaplay-input-reset'));
    };
    const removeSafety = installInputSafety(window, document, blur);
    window.addEventListener('locaplay-input-reset', clearLocal);
    window.addEventListener('locaplay-input-recovered', recoverKeys);
    window.addEventListener('keydown', keyDown); window.addEventListener('keyup', keyUp);
    window.addEventListener('mousedown', mouseDown); window.addEventListener('mouseup', mouseUp);
    window.addEventListener('mousemove', mouseMove); window.addEventListener('contextmenu', noMenu);
    document.addEventListener('pointerlockchange', lockChange);
    let raf = 0;
    let padIndex: number | null = null;
    const loop = () => {
      if (document.hidden || !document.hasFocus()) { raf = requestAnimationFrame(loop); return; }
      const pad = (navigator.getGamepads?.() || []).find(Boolean);
      if ((pad?.index ?? null) !== padIndex) { blur(); padIndex = pad?.index ?? null; }
      if (pad) {
        AXES.forEach((name, i) => {
          const raw = pad.axes[i] ?? 0;
          const v = Math.abs(raw) < DEADZONE ? 0 : Math.round(raw * 50) / 50;
          if (v !== padAxes[name]) { padAxes[name] = v; sendAxis(name, v, v === 0); }   // só quando o analógico do controle muda
        });
        pad.buttons.forEach((b, i) => {
          const changed = b.pressed !== prev.current[i];
          if (changed && b.pressed && BLOCKED_PAD[i]) warnBlocked(BLOCKED_PAD[i]);
          else if (changed && b.pressed && GAMEPAD_BUTTONS[i] === 'share' && !shareOn) warnBlocked('Share');
          else if (i < GAMEPAD_BUTTONS.length && changed && (GAMEPAD_BUTTONS[i] !== 'share' || shareOn)) send({ type: 'button', name: GAMEPAD_BUTTONS[i], pressed: b.pressed });
          prev.current[i] = b.pressed;
        });
      }
      raf = requestAnimationFrame(loop);
    };
    raf = requestAnimationFrame(loop);
    return () => {
      window.removeEventListener('keydown', keyDown); window.removeEventListener('keyup', keyUp);
      window.removeEventListener('mousedown', mouseDown); window.removeEventListener('mouseup', mouseUp);
      window.removeEventListener('mousemove', mouseMove); window.removeEventListener('contextmenu', noMenu);
      document.removeEventListener('pointerlockchange', lockChange);
      cancelAnimationFrame(raf);
      window.removeEventListener('locaplay-input-reset', clearLocal);
      window.removeEventListener('locaplay-input-recovered', recoverKeys);
      removeSafety();
    };
  }, [inputAllowed, sessionId, send, sendAxis, shareOn, warnBlocked, codeToAction, bindings.mouse_look, bindings.mouse_sensitivity]);

  useEffect(() => {
    if (!token || !s?.status || !['ready', 'active'].includes(s.status) || takenOver || confirmEnd) return;
    const shortcut = (event: KeyboardEvent) => {
      if (event.defaultPrevented || event.repeat || !event.altKey || event.shiftKey || event.ctrlKey || event.metaKey) return;
      if ((event.target as HTMLElement | null)?.closest('input, textarea, select, [contenteditable="true"]')) return;
      if (event.code === SESSION_SHORTCUTS.audio) toggleSound();
      else if (event.code === SESSION_SHORTCUTS.fullscreen) fullScreen();
      else if (event.code === SESSION_SHORTCUTS.quality) toggleQuality();
      else return;
      event.preventDefault();
    };
    window.addEventListener('keydown', shortcut);
    return () => window.removeEventListener('keydown', shortcut);
  }, [confirmEnd, fullScreen, s?.status, takenOver, toggleQuality, toggleSound, token]);

  // Card 457: o menu do console não aparece depois de uma queda. A queda cobre; a conferência libera.
  const screenState = s?.console_connection?.screen_recovery;
  const connectionState = s?.console_connection?.state;
  const connectionHadVideo = Boolean(s?.console_connection?.had_video);
  const [screenLatch, setScreenLatch] = useState<ScreenLatch>(null);
  const [coverExpired, setCoverExpired] = useState(false);
  useEffect(() => { setScreenLatch(null); }, [sessionId]);
  useEffect(() => {
    setScreenLatch((previous) => nextScreenLatch(previous, { platform: s?.platform_code, connection: connectionState, screen: screenState, hadVideo: connectionHadVideo }));
  }, [s?.platform_code, connectionState, screenState, connectionHadVideo]);
  const coverWanted = screenLatch !== null;
  useEffect(() => {
    setCoverExpired(false);
    if (!coverWanted) return;
    const timer = window.setTimeout(() => setCoverExpired(true), SCREEN_COVER_MAX_MS);
    return () => window.clearTimeout(timer);
  }, [coverWanted]);
  // Sem nenhum sinal de conferência (desligada ou indisponível), o vídeo volta logo após a conexão.
  const waitingWithoutCheck = screenLatch !== null && !screenLatch.sawCheck && connectionState === 'connected';
  useEffect(() => {
    if (!waitingWithoutCheck) return;
    const timer = window.setTimeout(() => setScreenLatch(null), SCREEN_COVER_NO_CHECK_MS);
    return () => window.clearTimeout(timer);
  }, [waitingWithoutCheck]);
  // Card 505: informa onde termina o cabeçalho da partida para os avisos flutuantes não o cobrirem.
  const playHead = useCallback((node: HTMLDivElement | null) => {
    if (!node) return;
    const root = document.documentElement.style;
    const measure = () => root.setProperty('--play-head-bottom', `${Math.round(node.getBoundingClientRect().bottom + window.scrollY)}px`);
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(node);
    return () => { observer.disconnect(); root.removeProperty('--play-head-bottom'); };
  }, []);
  const screenCovered = coverWanted && !coverExpired;

  if (error) return <ErrorBox error={error} onRetry={reload} />;
  // Card 506: fora dos ramos e sempre na mesma posição, para não desmontar antes do mínimo de 500 ms.
  const loading = <BusyOverlay active={!s} level={2} backOnCancel title="Abrindo o jogo" message="Carregando a sessão…" />;
  if (!s) return <>{loading}<Skeleton h={420} /></>;
  const unavailableSince = (reconnecting ? s.console_connection?.since : null) || (profilePaused ? s.profile_unavailable_since : null);
  const left = sessionSecondsLeft(s.status, s.contract_ends_at, now(), unavailableSince);
  const ended = !['ready', 'active'].includes(s.status);
  const reconnectLeft = reconnectSecondsLeft(s.console_connection?.deadline, now());
  const hadVideo = Boolean(s.console_connection?.had_video);
  const showReconnectBanner = reconnecting && hadVideo;
  const banner = connectionBannerText({ hadVideo, reopeningGame: s.console_connection?.reopening_game, reconnectSeconds: reconnectLeft });
  const screenRecoveryMessage = screenRecoveryText(s.console_connection?.screen_recovery);
  const recoveryAvailable = s.console_connection?.recovery_available ?? s.end_reason === 'failure';
  // Card 475: prazo de encerramento por estorno, medido no relógio do servidor.
  const forcedLeft = s.forced_end_at && !ended ? Math.max(0, Math.ceil((Date.parse(s.forced_end_at) - now()) / 1000)) : null;
  const warn = ended || reconnecting || forcedLeft !== null ? '' : sessionTimeWarning(left);

  async function endNow() {
    setEnding(true);
    try { await post(`/sessions/${sessionId}/end`); setConfirmEnd(false); reload(); }
    catch { toast('error', 'Não foi possível encerrar agora. Tente de novo.'); }
    setEnding(false);
  }

  return (
    <>
    {loading}
    <div className="stack">
      <div ref={playHead} className="spread"><h1 style={{ margin: 0 }}>{s.game} <span className="small muted">· {s.console}</span></h1>
        <SessionClock secondsLeft={forcedLeft === null ? left : Math.min(left, forcedLeft)} ended={ended} forced={forcedLeft !== null} /></div>
      {forcedLeft !== null && <ForcedEndBanner secondsLeft={forcedLeft} cause={s.forced_end_cause} />}
      <RotateHint active={!ended && forcedLeft === null} />
      {s.simulated && <Alert kind="warn">Sessão <b>SIMULADA</b>: não há vídeo de console real. Os comandos são validados pelo servidor e aceitos pelo simulador GameBridge.</Alert>}
      {warn && <Alert kind="warn">{warn}</Alert>}
      {profilePaused && <Alert kind="warn"><span role="status">Aguardando nova confirmação do perfil cadastrado. Imagem e controle permanecem bloqueados. O tempo de espera está sendo registrado.</span></Alert>}
      {s.status === 'active' && profileRestoreFailed && <Alert kind="warn">Perfil reconfirmado. <BusyButton shared className="btn sm" busy={reclaiming} busyLabel="Retomando…" disabled={reclaiming} onClick={playHere}>Retomar imagem e controle</BusyButton></Alert>}
      {showReconnectBanner && <Alert kind="warn"><span><b role="status">{banner.title}</b>. {banner.body}</span></Alert>}
      {!ended && screenRecoveryMessage && <Alert kind="warn"><span role="status">{screenRecoveryMessage}</span></Alert>}
      {!ended && !reconnecting && (s.console_connection?.uncredited_seconds || 0) > 0 && <Alert kind="info">
        Parte do tempo perdido não coube nesta sessão. Ao encerrar, você poderá remarcar ou pedir o estorno proporcional na sua reserva.</Alert>}
      {takenOver && <Alert kind="warn" dismissible={false}><span>Esta sessão foi aberta em <b>outra aba ou aparelho</b>: o controle e o vídeo estão lá agora.{' '}
        <BusyButton shared className="btn sm" busy={reclaiming} busyLabel="Retomando…" disabled={reclaiming} onClick={playHere}>Jogar aqui</BusyButton></span></Alert>}

      {ended && s.forced_end_cause ? (
        <section className="card session-over">
          <Gamepad2 size={44} aria-hidden />
          <h2>Sessão encerrada</h2>
          <p className="muted">{s.forced_end_cause === 'chargeback' ? 'O pagamento desta reserva foi revertido' : 'O pagamento desta reserva foi estornado'} e a sessão foi encerrada. O controle do console foi liberado.</p>
          <div className="row session-over-actions">
            <Link className="btn primary" href="/suporte"><Headphones size={16} aria-hidden />Falar com o suporte</Link>
            <Link className="btn" href="/pagamentos">Ver pagamentos</Link>
            <Link className="btn" href="/sessoes">Minhas sessões</Link>
          </div>
        </section>
      ) : ended && (continuing || s.continued_by) ? (
        <section className="card session-over">
          <Gamepad2 size={44} aria-hidden />
          {continuationFailed ? <>
            <h2 role="alert">Não foi possível continuar na próxima reserva.</h2>
            <p className="muted">Tente de novo ou abra a sala de espera.</p>
          </> : <>
            <h2 role="status">Continuando na sua próxima reserva…</h2>
            <p className="muted">O tempo desta reserva terminou e a próxima (mesmo jogo e console) já começou. O jogo continua de onde parou.</p>
          </>}
          {(continuationFailed || continuing) && <div className="row" style={{ justifyContent: 'center' }}>
            <BusyButton ref={retryContinuationButton} className="btn primary" busy={continuing} busyLabel="Tentando…" aria-disabled={continuing}
              onClick={continueReservation}>Tentar de novo</BusyButton>
            <Link className="btn" href={withDiagnosticQuery(`/sessoes/${nextReservation}`, diagnosticSearch)}>Abrir sala de espera</Link>
          </div>}
        </section>
      ) : ended ? (
        <section className="card session-over">
          <Gamepad2 size={44} aria-hidden />
          <h2>Sessão encerrada</h2>
          <p className="muted">{(s.end_reason && END_REASON[s.end_reason]) || 'O tempo contratado terminou.'} O controle do console foi liberado para o próximo jogador.</p>
          <SessionRating sessionId={sessionId} />
          {recoveryAvailable && s.reservation_id && <RecoveryPanel reservationId={s.reservation_id} gameTitle={s.game} />}
          <div className="row session-over-actions">
            {recoveryAvailable && <Link className="btn" href="/suporte"><Headphones size={16} aria-hidden />Falar com o suporte</Link>}
            {s.slug && <Link className={`btn${s.end_reason === 'failure' ? '' : ' primary'}`} href={`/jogos/${s.slug}`}><CalendarPlus size={16} aria-hidden />Jogar de novo — nova reserva</Link>}
            <Link className="btn" href="/jogos"><ListOrdered size={16} aria-hidden />Ver outros jogos</Link>
            <Link className="btn" href="/sessoes">Minhas sessões</Link>
          </div>
        </section>
      ) : (
        <>
          {isMobile && !mobileFull && (
            <div className="alert info play-mobile-guide">
              <p>Para jogar no celular, <b>coloque o aparelho na horizontal</b> e toque em <b>Tela cheia</b>.</p>
              <button type="button" className="btn sm" onClick={fullScreen}><Maximize size={14} aria-hidden />Tela cheia</button>
            </div>
          )}
          <div className="play-stage">
          <div className="play-rail" aria-label="Ações da sessão">
            <button className="play-rail-button" onClick={fullScreen} aria-label="Tela cheia" aria-keyshortcuts="Alt+F9"><Maximize size={22} aria-hidden /><span>Tela cheia</span></button>
            <button className={`play-rail-button${touchMode ? ' active' : ''}`} onClick={() => { resetWebRtcControls(sessionId); window.dispatchEvent(new Event('locaplay-input-reset')); setTouchMode(!touchMode); }} aria-pressed={touchMode} aria-label={touchMode ? 'Ocultar controle na tela' : 'Controle na tela'}><Gamepad2 size={22} aria-hidden /><span>{touchMode ? 'Ocultar controle na tela' : 'Controle na tela'}</span></button>
            <button type="button" className={`play-rail-button${qualityOn ? ' active' : ''}`} onClick={toggleQuality} aria-pressed={qualityOn} aria-keyshortcuts={`Alt+${SESSION_SHORTCUTS.quality}`} aria-label={qualityOn ? 'Ocultar indicador de rede (Wi-Fi)' : 'Mostrar indicador de rede (Wi-Fi)'}>{qualityOn ? <Wifi size={22} aria-hidden /> : <WifiOff size={22} aria-hidden />}<span>{qualityOn ? 'Ocultar indicador de rede (Wi-Fi)' : 'Mostrar indicador de rede (Wi-Fi)'}</span></button>
            <button className={`play-rail-button${side === 'controls' ? ' active' : ''}`} onClick={() => setSide(side === 'controls' ? null : 'controls')} aria-expanded={side === 'controls'} aria-label={side === 'controls' ? 'Ocultar comandos' : 'Ver comandos'}><Keyboard size={22} aria-hidden /><span>{side === 'controls' ? 'Ocultar comandos' : 'Ver comandos'}</span></button>
            {inputAllowed && <button type="button" className="play-rail-button" aria-label="Options (Start)" onClick={() => { send({ type: 'button', name: 'options', pressed: true }); window.setTimeout(() => send({ type: 'button', name: 'options', pressed: false }), 150); screen.current?.focus(); }}><Menu size={22} aria-hidden /><span>Options (Start)</span></button>}
            <button className={`play-rail-button${side === 'support' ? ' active' : ''}`} onClick={() => setSide(side === 'support' ? null : 'support')} aria-expanded={side === 'support'} aria-label={unread > 0 && side !== 'support' ? `Suporte, ${unread} resposta(s) nova(s)` : 'Suporte'}><Headphones size={22} aria-hidden /><span>Suporte</span>{unread > 0 && side !== 'support' && <i className="badge-dot" aria-hidden>{unread}</i>}</button>
            <button className="play-rail-button" aria-label="Sair (posso voltar)" aria-busy={leaving || undefined} disabled={leaving} onClick={() => void leave()}>{leaving ? <Loader2 size={22} className="spin" aria-hidden /> : <Unplug size={22} aria-hidden />}<span>{leaving ? 'Saindo…' : 'Sair (posso voltar)'}</span></button>
            <button className="play-rail-button end" aria-label="Encerrar sessão" disabled={ending} onClick={() => setConfirmEnd(true)}><Power size={22} aria-hidden /><span>Encerrar sessão</span></button>
          </div>
          <div className={`play-area${side ? ' with-support' : ''}${isMobile ? ' touch-device' : ''}${mobileFull ? ' mobile-full' : ''}`} ref={area}>
            {mobileFull && <p className="play-rotate-guide">Gire o celular para jogar na horizontal.</p>}
            {mobileFull && forcedLeft === null && <SessionClock secondsLeft={left} ended={ended} compact />}
            <div className="player" ref={screen} tabIndex={0} aria-label="Tela do jogo">
              {forcedLeft !== null && <ForcedEndBanner secondsLeft={forcedLeft} cause={s.forced_end_cause} />}
              {!s.simulated && token
                ? <ConsoleVideo sessionId={sessionId} token={token} muted={muted || screenCovered} paused={!tabChecked || duplicateTab || (reconnecting && !playerConnecting) || profilePaused || restoringProfile || profileRestoreFailed || takenOver}
                    awaitingVideo={playerConnecting} onVideoReady={reload} hadVideo={hadVideo}
                    videoGeneration={s.console_connection?.video_generation || 0} reconnecting={reconnecting} reconnectSeconds={reconnecting ? reconnectLeft : undefined}
                    diagVideo={diagVideo} reportVideoDiag={diagVideo && isStaff} onToggleSound={toggleSound} onStats={setVstats} onVideoDiag={diagVideo ? setVideoDiag : undefined}
                    badge={<ConnectionQuality stats={vstats} visible={qualityOn} />} />
                : <div className="sim-screen"><Gamepad2 size={64} aria-hidden /><h2>{s.simulated ? 'Stream simulado' : 'Sua partida está quase pronta…'}</h2>
                  {s.simulated && <p>Entrada: {inputStatus}</p>}
                  {!token && <p role="status">{entryFailed ? 'Não foi possível abrir o jogo nesta tela. ' : manualEntryRequired ? 'Confirme para entrar no jogo nesta tela. ' : 'Preparando o jogo nesta tela. '}{s.status === 'active' && s.reservation_id
                    ? <BusyButton shared className="btn sm" busy={reclaiming} busyLabel="Retomando…" disabled={reclaiming || profilePaused} onClick={playHere}>Jogar aqui</BusyButton>
                    : <button className="btn sm" onClick={() => router.push('/sessoes')}>Reconectar pela sala de espera</button>}</p>}</div>}
              {screenCovered && <div className="screen-cover" aria-hidden><Gamepad2 size={48} /><p>{screenRecoveryMessage ?? 'A imagem volta assim que conferirmos a tela do console.'}</p></div>}
              {touchMode && !s.simulated && (
                <TouchGamepad
                  send={send}
                  disabled={!inputAllowed}
                  shareOn={shareOn}
                  muted={muted}
                  onToggleSound={toggleSound}
                  touchDevice={isMobile}
                  onClose={mobileFull ? fullScreen : () => { resetWebRtcControls(sessionId); window.dispatchEvent(new Event('locaplay-input-reset')); setTouchMode(false); }}
                />
              )}
              {bindings.show_stream_stats && token && !s.simulated && <div className="play-stream-stats">
                <span>FPS medido {vstats?.fps ?? '—'}</span>
                <span>RTT {vstats?.rtt_ms == null ? '—' : `${vstats.rtt_ms} ms`}</span>
              </div>}
              {mobileFull && !(touchMode && !s.simulated) && <button className="tg-exit" onClick={fullScreen} aria-label="Sair da tela cheia">✕</button>}
              {bindings.mouse_look && token && vstats && (locked
                ? <span className="mouse-hint locked" role="status">Mouse {bindings.mouse_sensitivity.toFixed(1)}× · <kbd>Esc</kbd> libera</span>
                : <span className="mouse-hint">Clique na imagem para usar o mouse como câmera · <kbd>Esc</kbd> libera</span>)}
            </div>
            {s.reservation_id && (() => {
              const videoEl = screen.current?.querySelector('video');
              const stream = videoEl?.srcObject instanceof MediaStream ? videoEl.srcObject : null;
              const audioTracks = stream ? stream.getAudioTracks() : null;
              return (
                <SupportPanel
                  open={side === 'support'}
                  onClose={() => { setSide(null); screen.current?.focus(); }}
                  reservationId={s.reservation_id}
                  game={s.game}
                  consoleName={s.console}
                  onStaffReply={setUnread}
                  streamMetrics={{ ...(s.metrics || {}), ...Object.fromEntries(Object.entries(vstats || {}).filter(([, v]) => v != null)) }}
                  sessionDiagnostic={{
                    sessionId,
                    reservationId: s.reservation_id,
                    game: s.game,
                    consoleName: s.console,
                    inputDevice: s.input_device,
                    simulated: s.simulated,
                    consoleConnectionState: s.console_connection?.state,
                    vstats,
                    muted,
                    hasToken: Boolean(token),
                    inputStatus,
                    hasAudioTrack: audioTracks ? audioTracks.length > 0 : null,
                    audioTrackEnabled: audioTracks && audioTracks.length > 0 ? audioTracks.some((t) => t.enabled && t.readyState === 'live') : null,
                    ...(diagVideo ? { videoDiagnostic: videoDiag ?? computeVideoDiagnostic(null, null, null) } : {}),
                  }}
                />
              );
            })()}
            {!s.reservation_id && side === 'support' && <aside className="support-panel" role="dialog" aria-label="Suporte durante a partida">
              <header><b><Headphones size={16} aria-hidden /> Suporte</b><button className="icon-btn" onClick={() => { setSide(null); screen.current?.focus(); }} aria-label="Fechar suporte"><X size={18} /></button></header>
              <div className="support-body"><SessionMetrics metrics={{ ...(s.metrics || {}), ...Object.fromEntries(Object.entries(vstats || {}).filter(([, v]) => v != null)) }} /></div>
            </aside>}
            {side === 'controls' && (
              <aside className="support-panel controls-panel" role="dialog" aria-label="Comandos do jogo">
                <header><div><b><Keyboard size={16} aria-hidden /> Comandos</b><small>{bindings.custom ? 'Seus controles personalizados' : 'Controles padrão do site'}</small></div>
                  <button className="icon-btn" onClick={() => { setSide(null); screen.current?.focus(); }} aria-label="Fechar comandos"><X size={18} /></button></header>
                <div className="support-body">
                  <KeyLegend bindings={bindings} compact />
                  <label className="conn-quality-toggle"><input type="checkbox" checked={qualityOn} onChange={(e) => setQualityOn(e.target.checked)} /> Mostrar aviso de qualidade da conexão</label>
                  <p className="small dim" style={{ margin: 0 }}>Controle USB/Bluetooth: os botões funcionam como no console. PS, Touchpad{!shareOn && ' e Share'} ficam bloqueados por segurança.</p>
                  <p className="small muted"><kbd>Alt</kbd> + <kbd>{SESSION_SHORTCUTS.audio}</kbd> Som · <kbd>Alt</kbd> + <kbd>{SESSION_SHORTCUTS.fullscreen}</kbd> Tela cheia · <kbd>Alt</kbd> + <kbd>{SESSION_SHORTCUTS.quality}</kbd> Indicador de rede</p>
                  {features?.controls_menu_enabled && <p className="small" style={{ margin: 0 }}><a className="link-purple" href="/controles" target="_blank" rel="noopener noreferrer">Personalizar em nova aba</a></p>}
                </div>
              </aside>)}
          </div>
          </div>
          {features?.spectator_mode_enabled === true && s.platform_code === 'PS5' && s.reservation_id && <section className="card small">
            <h3>Transmissão para a fila</h3>
            <SpectatorPreference key={s.reservation_id} reservationId={s.reservation_id}
              allowed={s.spectator_broadcast_allowed} onSaved={reload} />
          </section>}
        </>
      )}

      {/* Na tela de encerrada as opções já estão dentro do cartão; aqui só quando há continuação. */}
      {ended && !s.forced_end_cause && (continuing || s.continued_by) && recoveryAvailable && s.reservation_id && <RecoveryPanel reservationId={s.reservation_id} gameTitle={s.game} />}
      {confirmEnd && (
        <Modal title="Encerrar a sessão agora?" onClose={() => setConfirmEnd(false)} showCloseButton={false} allowEscape closeOnBackdrop>
          <div className="stack end-session-content">
            <div className="end-session-icon"><Power size={28} aria-hidden /></div>
            <p style={{ margin: 0 }}>Ainda restam <b>{duration(left)}</b>. Ao encerrar, o controle é liberado para o próximo jogador e <b>o tempo restante não é transferido</b>.</p>
            {(reconnecting || (s.console_connection?.uncredited_seconds || 0) > 0) && <p className="small">
              O tempo perdido por falha do console continua protegido: ao encerrar, você poderá escolher remarcar ou pedir o estorno proporcional.</p>}
            <p className="small muted" style={{ margin: 0 }}>Só quer pausar? Use <b>Sair (posso voltar)</b>: você pode voltar enquanto o seu horário não terminar.</p>
            <div className="row">
              <button className="btn danger" disabled={ending} onClick={endNow}><Power size={16} />{ending ? 'Encerrando…' : 'Encerrar sessão'}</button>
              <button className="btn" data-autofocus onClick={() => setConfirmEnd(false)}>Continuar jogando</button>
            </div>
          </div>
        </Modal>)}
      {/* Na raiz: a área de jogo some quando a sessão encerra e levaria junto o mínimo de 500 ms. */}
      <BusyOverlay active={ending} level={3} title="Encerrando sessão" message="Encerrando a sessão e liberando o controle…"
        onStalled={() => setConfirmEnd(false)} />
    </div>
    </>
  );
}
export default function Page() { return <RequireAuth><Player /></RequireAuth>; }
