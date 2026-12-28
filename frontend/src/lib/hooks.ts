'use client';
import { type SetStateAction, useCallback, useEffect, useRef, useState } from 'react';
import { api, ApiError, consumePrefetch } from './api';

export type ReloadResult<T> = { ok: true; data: T } | { ok: false; error: ApiError };

const POLL_TIMEOUT_MS = 15_000;
const monotonicNow = () => (typeof performance !== 'undefined' ? performance.now() : Date.now());

/** Busca dados da API com estados de carregamento/erro e atualização periódica opcional (tempo real por polling). */
export function useApi<T>(path: string | null, intervalMs = 0, hiddenIntervalMs = 0, intervalForData?: (data: T | null) => number) {
  const [dataState, setDataState] = useState<{ path: string | null; value: T | null }>({ path, value: null });
  const [errorState, setErrorState] = useState<{ path: string | null; value: ApiError | null }>({ path, value: null });
  const [loading, setLoading] = useState(!!path);
  const request = useRef<AbortController | null>(null);
  const lastStart = useRef(0);
  const currentData = path && dataState.path === path ? dataState.value : null;
  const pollInterval = intervalForData ? intervalForData(currentData) : intervalMs;
  const setData = useCallback((action: SetStateAction<T | null>) => {
    setDataState((prev) => {
      const current = prev.path === path ? prev.value : null;
      const next = typeof action === 'function' ? (action as (prevState: T | null) => T | null)(current) : action;
      return { path, value: next };
    });
  }, [path]);
  const load = useCallback(async (): Promise<ReloadResult<T> | undefined> => {
    if (!path) return undefined;
    request.current?.abort();
    const controller = new AbortController();
    request.current = controller;
    lastStart.current = monotonicNow();
    let timedOut = false;
    const timeoutId = setTimeout(() => {
      timedOut = true;
      controller.abort();
    }, POLL_TIMEOUT_MS);
    try {
      const prefetched = consumePrefetch<T>(path, controller.signal);
      const d = await (prefetched ?? api<T>(path, { signal: controller.signal }));
      if (!controller.signal.aborted) {
        setDataState({ path, value: d });
        setErrorState({ path, value: null });
        return { ok: true, data: d };
      }
    } catch (e) {
      if (!controller.signal.aborted || (timedOut && request.current === controller)) {
        const err = timedOut
          ? new ApiError(0, { detail: 'Tempo limite excedido ao conectar ao servidor.', code: 'timeout' })
          : (e instanceof ApiError ? e : new ApiError(0, { detail: String(e) }));
        setErrorState({ path, value: err });
        return { ok: false, error: err };
      }
    } finally {
      clearTimeout(timeoutId);
      if (request.current === controller) {
        request.current = null;
        setLoading(false);
      }
    }
    return undefined;
  }, [path]);
  const reload = useCallback(async (): Promise<void> => {
    await load();
  }, [load]);
  useEffect(() => {
    setLoading(!!path);
    setErrorState({ path, value: null });
    setDataState((prev) => (prev.path === path ? prev : { path, value: null }));
    load();
    return () => { request.current?.abort(); request.current = null; };
  }, [load, path]);
  useEffect(() => {
    const timer = pollInterval && path ? setInterval(() => {
      if (!request.current && (document.visibilityState === 'visible' ||
          (hiddenIntervalMs > 0 && monotonicNow() - lastStart.current >= hiddenIntervalMs))) load();
    }, pollInterval) : undefined;
    // Com polling em segundo plano, revalida sempre que a tela volta a ficar visível.
    const onVisible = () => {
      if (document.visibilityState === 'visible' && (hiddenIntervalMs > 0 ||
          (!request.current && monotonicNow() - lastStart.current > 10_000))) load();
    };
    const slow = !!pollInterval && !!path && (pollInterval > 15_000 || hiddenIntervalMs > 0);
    if (slow) document.addEventListener('visibilitychange', onVisible);
    return () => {
      if (slow) document.removeEventListener('visibilitychange', onVisible);
      clearInterval(timer);
    };
  }, [load, pollInterval, path, hiddenIntervalMs]);
  const data = path && dataState.path === path ? dataState.value : null;
  const error = path && errorState.path === path ? errorState.value : null;
  const effectiveLoading = !!path && (loading || dataState.path !== path);
  return { data, error, loading: effectiveLoading, reload, refresh: load, setData };
}

/** Relógio sincronizado ao servidor: ancora o server_time recebido no relógio monotônico local. */
export function useServerClock(serverTimeIso?: string | null) {
  const [anchor, setAnchor] = useState<{ serverMs: number; perfMs: number } | null>(null);
  const [, tick] = useState(0);
  useEffect(() => {
    if (!serverTimeIso) return;
    const serverMs = new Date(serverTimeIso).getTime();
    if (!Number.isNaN(serverMs)) setAnchor({ serverMs, perfMs: monotonicNow() });
  }, [serverTimeIso]);
  useEffect(() => {
    const t = setInterval(() => tick((x) => x + 1), 1000);
    return () => clearInterval(t);
  }, []);
  return () => (anchor ? anchor.serverMs + (monotonicNow() - anchor.perfMs) : Date.now());
}
