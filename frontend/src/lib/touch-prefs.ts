/**
 * Preferências do controle na tela (celular), salvas só neste aparelho, e a detecção de dois toques no analógico.
 * Card 514: a engrenagem do controle e a tela /controles leem e gravam a mesma chave.
 */
import { useSyncExternalStore } from 'react';

export type L3R3Input = 'doubletap' | 'buttons';

export const L3R3_INPUT_KEY = 'tg-l3r3-input';
const CHANGED = 'locaplay-touch-prefs';

/** Duração máxima de um toque, intervalo máximo entre os dois e raio do centro (fração do raio do analógico). */
export const TAP_MAX_MS = 220;
export const DOUBLE_TAP_GAP_MS = 280;
export const TAP_CENTER = 0.4;

// Vale quando o armazenamento está indisponível (navegação privada): a escolha dura até fechar a página.
let memory: L3R3Input = 'doubletap';

export function loadL3R3Input(): L3R3Input {
  try {
    const raw = localStorage.getItem(L3R3_INPUT_KEY);
    if (raw === 'buttons' || raw === 'doubletap') return raw;
  } catch { /* armazenamento indisponível */ }
  return memory;
}

export function saveL3R3Input(value: L3R3Input): void {
  memory = value;
  try { localStorage.setItem(L3R3_INPUT_KEY, value); } catch { /* armazenamento indisponível */ }
  window.dispatchEvent(new Event(CHANGED));
}

function subscribePrefs(notify: () => void) {
  window.addEventListener(CHANGED, notify);
  window.addEventListener('storage', notify); // outra aba
  return () => { window.removeEventListener(CHANGED, notify); window.removeEventListener('storage', notify); };
}

export function useL3R3Input(): L3R3Input {
  return useSyncExternalStore(subscribePrefs, loadL3R3Input, () => 'doubletap' as const);
}

/** Celular/tablet: mesmo critério da tela de jogo (`pointer: coarse`). */
export function useTouchDevice(): boolean {
  return useSyncExternalStore(
    (notify) => {
      const query = window.matchMedia?.('(pointer: coarse)');
      query?.addEventListener?.('change', notify);
      return () => query?.removeEventListener?.('change', notify);
    },
    () => !!window.matchMedia?.('(pointer: coarse)').matches,
    () => false,
  );
}

/**
 * Dois toques curtos no centro. `distance` é a distância do dedo ao centro em raios do analógico.
 * `up` devolve true quando o segundo toque termina; arrastar para fora do centro invalida o toque.
 */
export function createDoubleTap() {
  let lastTapEnd = -Infinity;
  let downAt = 0;
  let centered = false;
  let second = false;
  return {
    down(now: number, distance: number) {
      downAt = now;
      centered = distance <= TAP_CENTER;
      second = now - lastTapEnd <= DOUBLE_TAP_GAP_MS;
    },
    move(distance: number) {
      if (distance > TAP_CENTER) centered = false;
    },
    up(now: number): boolean {
      const tap = centered && now - downAt <= TAP_MAX_MS;
      centered = false;
      const double = tap && second;
      lastTapEnd = tap && !double ? now : -Infinity;
      return double;
    },
    cancel() {
      centered = false;
      lastTapEnd = -Infinity;
    },
  };
}
