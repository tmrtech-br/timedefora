'use client';
import { useCallback, useEffect, useSyncExternalStore } from 'react';
import { api, ApiError } from './api';

/** Parâmetros liga/desliga públicos (menu Parâmetros do painel). O servidor também bloqueia; a interface só esconde. */
export type Features = {
  ps5_psn_enabled?: boolean; psapp_link_enabled?: boolean;
  sales_paused: boolean; sales_paused_reason: string; signup_enabled: boolean; google_login_enabled: boolean;
  queue_mode_enabled: boolean; scheduled_mode_enabled: boolean; coupons_enabled: boolean; keyboard_mouse_enabled: boolean;
  controls_menu_enabled: boolean;
  spectator_mode_enabled?: boolean;
  streamer_applications_enabled?: boolean;
  public_streams_enabled: boolean; support_tickets_enabled: boolean; support_attachments_enabled?: boolean; share_button_enabled: boolean; card_payments_enabled?: boolean; disabled_platforms: string[];
  game_image_rights_enabled?: boolean; catalog_ratings_enabled?: boolean; instagram_handle?: string; owner_share_bps?: number; support_hours_text?: string;
  min_download_mbps?: number; max_rtt_ms?: number; max_jitter_ms?: number; max_packet_loss_pct?: number;
  payout_provider?: string; owner_payout_sla_text?: string; payout_delay_days?: number;
};

export type FeaturesState = {
  data: Features | null;
  error: ApiError | null;
  loading: boolean;
};

export const FEATURES_TTL_MS = 60_000;
const FEATURES_TIMEOUT_MS = 15_000;
const EMPTY_STATE: FeaturesState = { data: null, error: null, loading: true };

const monotonicNow = () => (typeof performance !== 'undefined' ? performance.now() : Date.now());

let state: FeaturesState = EMPTY_STATE;
let lastFetchedAt: number | null = null;
let generation = 0;
let inFlight: Promise<Features | null> | null = null;
let revalidationPromise: Promise<Features | null> | null = null;
let pollTimer: ReturnType<typeof setInterval> | null = null;
let visibilityBound = false;
const listeners = new Set<() => void>();

function emit() {
  for (const listener of listeners) listener();
}

function isFresh(): boolean {
  return state.data !== null && lastFetchedAt !== null && monotonicNow() - lastFetchedAt < FEATURES_TTL_MS;
}

function onVisibilityChange() {
  if (typeof document !== 'undefined' && document.visibilityState === 'visible' && !isFresh()) {
    void ensureFeatures();
  }
}

function startSharedPolling() {
  if (typeof window === 'undefined') return;
  if (!pollTimer) {
    pollTimer = setInterval(() => {
      if (typeof document === 'undefined' || document.visibilityState === 'visible') {
        void fetchFeatures(true);
      }
    }, FEATURES_TTL_MS);
  }
  if (!visibilityBound && typeof document !== 'undefined' && typeof document.addEventListener === 'function') {
    document.addEventListener('visibilitychange', onVisibilityChange);
    visibilityBound = true;
  }
}

function stopSharedPolling() {
  if (pollTimer) {
    clearInterval(pollTimer);
    pollTimer = null;
  }
  if (visibilityBound && typeof document !== 'undefined' && typeof document.removeEventListener === 'function') {
    document.removeEventListener('visibilitychange', onVisibilityChange);
    visibilityBound = false;
  }
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  if (listeners.size === 1) startSharedPolling();
  return () => {
    listeners.delete(listener);
    if (listeners.size === 0) stopSharedPolling();
  };
}

function getSnapshot(): FeaturesState {
  return typeof window === 'undefined' ? EMPTY_STATE : state;
}

function getServerSnapshot(): FeaturesState {
  return EMPTY_STATE;
}

function fetchFeatures(force = false): Promise<Features | null> {
  if (typeof window === 'undefined') return Promise.resolve(null);
  if (!force && isFresh()) return Promise.resolve(state.data);
  if (inFlight) return inFlight;

  const reqGen = generation;
  const controller = new AbortController();
  let timedOut = false;
  const timeoutId = setTimeout(() => {
    timedOut = true;
    controller.abort();
  }, FEATURES_TIMEOUT_MS);

  inFlight = (async () => {
    try {
      const data = await api<Features>('/features', { signal: controller.signal });
      if (reqGen === generation) {
        state = { data, error: null, loading: false };
        lastFetchedAt = monotonicNow();
        emit();
      }
      return state.data;
    } catch (e) {
      if (reqGen === generation) {
        const err = timedOut
          ? new ApiError(0, { detail: 'Tempo limite excedido ao conectar ao servidor.', code: 'timeout' })
          : (e instanceof ApiError ? e : new ApiError(0, { detail: String(e) }));
        state = { data: state.data, error: err, loading: false };
        emit();
      }
      return null;
    } finally {
      clearTimeout(timeoutId);
      inFlight = null;
    }
  })();

  return inFlight;
}

/** Garante carregamento das feature flags usando o cache compartilhado ou a requisição em voo. */
export function ensureFeatures(): Promise<Features | null> {
  return fetchFeatures(false);
}

function scheduleRevalidation(onlyIfSubscribed: boolean): Promise<Features | null> {
  generation += 1;
  lastFetchedAt = null;
  if (onlyIfSubscribed && listeners.size === 0) return Promise.resolve(state.data);
  if (inFlight) {
    if (!revalidationPromise) {
      revalidationPromise = inFlight
        .finally(() => {
          revalidationPromise = null;
        })
        .then(() => fetchFeatures(true));
    }
    return revalidationPromise;
  }
  return fetchFeatures(true);
}

/** Invalida o cache compartilhado (ex.: após salvar parâmetro no painel admin) e revalida se houver assinantes ativos. */
export function invalidateFeatures(): Promise<Features | null> {
  return scheduleRevalidation(true);
}

/** Limpa o estado compartilhado de feature flags (uso exclusivo em testes). */
export function resetFeaturesStore(): void {
  stopSharedPolling();
  state = EMPTY_STATE;
  lastFetchedAt = null;
  generation = 0;
  inFlight = null;
  revalidationPromise = null;
  listeners.clear();
}

export function useFeaturesState(): FeaturesState & { reload: () => Promise<void> } {
  const current = useSyncExternalStore(subscribe, getSnapshot, getServerSnapshot);
  useEffect(() => {
    void ensureFeatures();
  }, []);
  const reload = useCallback(async () => {
    await scheduleRevalidation(false);
  }, []);
  return { ...current, reload };
}

export function useFeatures(): Features | null {
  return useFeaturesState().data;
}
