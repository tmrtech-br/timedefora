'use client';

import { useCallback, useEffect, useState } from 'react';
import { Wifi, WifiLow, WifiZero } from 'lucide-react';
import type { VideoStats } from './ConsoleVideo';
import { advanceQuality, INITIAL_QUALITY, QUALITY_STORAGE_KEY, QUALITY_TIPS, readQualityPreference, writeQualityPreference } from '@/lib/connectionQuality';

const GOOD_COLLAPSE_MS = 8000;
const VIEW = {
  good: { Icon: Wifi, text: 'Conexão boa' },
  unstable: { Icon: WifiLow, text: 'Conexão instável' },
  weak: { Icon: WifiZero, text: 'Conexão fraca' },
};

export function useQualityPreference(): [boolean, (on: boolean) => void] {
  const [on, setOn] = useState(false);
  useEffect(() => {
    setOn(readQualityPreference(() => window.localStorage));
    const onStorage = (event: StorageEvent) => {
      if (event.key === null || event.key === QUALITY_STORAGE_KEY) {
        setOn(readQualityPreference(() => window.localStorage));
      }
    };
    window.addEventListener('storage', onStorage);
    return () => window.removeEventListener('storage', onStorage);
  }, []);
  const change = useCallback((value: boolean) => {
    setOn(value);
    writeQualityPreference(() => window.localStorage, value);
  }, []);
  return [on, change];
}

/** Selo sobre o vídeo: não recebe toque nem clique, para não atrapalhar os controles. */
export default function ConnectionQuality({ stats, visible = true }: { stats: VideoStats | null; visible?: boolean }) {
  const [state, setState] = useState(INITIAL_QUALITY);
  const [collapsed, setCollapsed] = useState(false);
  useEffect(() => { setState((current) => advanceQuality(current, stats, document.hidden)); }, [stats]);
  // "Conexão boa" vira só o ícone depois de alguns segundos, para não ficar sobre o jogo.
  useEffect(() => {
    setCollapsed(false);
    if (!visible || state.level !== 'good') return;
    const t = window.setTimeout(() => setCollapsed(true), GOOD_COLLAPSE_MS);
    return () => window.clearTimeout(t);
  }, [state.level, visible]);
  if (!visible || !state.level) return null;
  const { Icon, text } = VIEW[state.level];
  return <div className={`conn-quality conn-quality--${state.level}${collapsed ? ' conn-quality--compact' : ''}`} role="status">
    <Icon size={14} aria-hidden />
    <b>{text}</b>
    {state.cause && <span>{QUALITY_TIPS[state.cause]}</span>}
  </div>;
}
