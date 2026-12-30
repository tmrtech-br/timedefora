'use client';

import { useEffect } from 'react';
import { useApi } from './hooks';

export type StreamerTerms = {
  id: string;
  version: string;
  title: string;
  body: string;
  text_hash: string;
  accepted_at: string | null;
};

export type LinkedStreamerAccess = {
  linked: true;
  name: string;
  status?: string;
  owner_authorized: boolean;
  is_owner: boolean;
  has_pix?: boolean | null;
  pix_masked?: string | null;
  destination_masked?: string | null;
  pix_key_type?: string | null;
  same_as_owner_pix?: boolean | null;
  terms: StreamerTerms;
  upcoming_terms?: { version: string; title: string; body: string; effective_at: string } | null;
};

export type StreamerAccess = { linked: false; same_as_owner_pix?: null } | LinkedStreamerAccess;

const ACCESS_CHANGED_EVENT = 'timedefora:streamer-access-changed';

export function notifyStreamerAccessChanged() {
  if (typeof window !== 'undefined') {
    window.dispatchEvent(new Event(ACCESS_CHANGED_EVENT));
  }
}

export function isLinkedStreamerAccess(value: unknown): value is LinkedStreamerAccess {
  return Boolean(value && typeof value === 'object' && !Array.isArray(value) && (value as StreamerAccess).linked === true);
}

/**
 * Consulta /streamer/access apenas quando habilitado e sincroniza quando o usuário vincula ou aceita termos.
 */
export function useStreamerAccess(enabled: boolean) {
  const api = useApi<StreamerAccess>(enabled ? '/streamer/access' : null);
  const reload = api.reload;
  useEffect(() => {
    if (!enabled) return;
    const onChanged = () => { void reload(); };
    window.addEventListener(ACCESS_CHANGED_EVENT, onChanged);
    return () => window.removeEventListener(ACCESS_CHANGED_EVENT, onChanged);
  }, [enabled, reload]);
  const linked = isLinkedStreamerAccess(api.data) ? api.data : null;
  return { ...api, linked };
}
