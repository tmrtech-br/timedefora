'use client';

import { useCallback, useEffect, useState } from 'react';
import { Wifi, WifiLow, WifiZero } from 'lucide-react';
import type { VideoStats } from './ConsoleVideo';
import { INITIAL_QUALITY, nextQuality, QUALITY_TIPS } from '@/lib/connectionQuality';

const STORAGE_KEY = 'tdf.connection_quality';
const VIEW = {
  good: { Icon: Wifi, text: 'Conexão boa' },
  unstable: { Icon: WifiLow, text: 'Conexão instável' },
  weak: { Icon: WifiZero, text: 'Conexão fraca' },
};

/** Preferência por aparelho; ligado até a pessoa desligar. */
export function useQualityPreference(): [boolean, (on: boolean) => void] {
  const [on, setOn] = useState(true);
  useEffect(() => { try { setOn(window.localStorage.getItem(STORAGE_KEY) !== '0'); } catch { /* sem armazenamento */ } }, []);
  const change = useCallback((value: boolean) => {
    setOn(value);
    try { window.localStorage.setItem(STORAGE_KEY, value ? '1' : '0'); } catch { /* vale só nesta tela */ }
  }, []);
  return [on, change];
}

/** Selo sobre o vídeo: não recebe toque nem clique, para não atrapalhar os controles. */
export default function ConnectionQuality({ stats }: { stats: VideoStats | null }) {
  const [state, setState] = useState(INITIAL_QUALITY);
  useEffect(() => {
    // Sem vídeo ao vivo (reconectando) recomeça; com a aba escondida o FPS cai sem culpa da rede.
    if (!stats) setState(INITIAL_QUALITY);
    else if (!document.hidden) setState((current) => nextQuality(current, stats));
  }, [stats]);
  if (!state.level) return null;
  const { Icon, text } = VIEW[state.level];
  return <div className={`conn-quality conn-quality--${state.level}`} role="status">
    <Icon size={14} aria-hidden />
    <b>{text}</b>
    {state.cause && <span>{QUALITY_TIPS[state.cause]}</span>}
  </div>;
}
