'use client';
import { useEffect, useRef, useState } from 'react';
import styles from './RotateHint.module.css';

/** Celular ou tablet (toque como entrada principal) segurado em pé. Computador com tela de toque não entra. */
const PORTRAIT_TOUCH = '(hover: none) and (pointer: coarse) and (orientation: portrait)';

/**
 * Convite animado para girar o aparelho ao entrar na partida. Some sozinho quando a tela fica na horizontal
 * e não volta a aparecer. O botão permite continuar em pé (por exemplo, com a rotação da tela travada),
 * porque o tempo contratado está correndo.
 */
export default function RotateHint({ active }: { active: boolean }) {
  const [portrait, setPortrait] = useState(false);
  const [done, setDone] = useState(false);
  const dismiss = useRef<HTMLButtonElement>(null);
  const shown = useRef(false);

  useEffect(() => {
    const media = window.matchMedia(PORTRAIT_TOUCH);
    const update = () => {
      setPortrait(media.matches);
      if (!media.matches && shown.current) setDone(true);   // já girou: não insiste
    };
    update();
    media.addEventListener('change', update);
    return () => media.removeEventListener('change', update);
  }, []);

  const visible = active && portrait && !done;
  useEffect(() => {
    if (!visible) return;
    shown.current = true;
    dismiss.current?.focus();
  }, [visible]);

  if (!visible) return null;
  return (
    <div className={styles.overlay} role="dialog" aria-modal="true" aria-labelledby="rotate-title" aria-describedby="rotate-text">
      <svg className={styles.art} viewBox="0 0 200 200" aria-hidden>
        {/* seta que indica o sentido do giro */}
        <path className={styles.arrow} d="M44 62 A68 68 0 0 1 150 52" />
        <path className={styles.arrowHead} d="M141 36 L153 54 L132 58" />
        <g className={styles.phone}>
          <rect className={styles.body} x="70" y="48" width="60" height="112" rx="12" />
          <rect className={styles.screen} x="76" y="60" width="48" height="88" rx="4" />
          <circle className={styles.dot} cx="100" cy="154" r="2.6" />
          <rect className={styles.dot} x="90" y="52.5" width="20" height="3" rx="1.5" />
          <path className={styles.play} d="M92 92 L116 104 L92 116 Z" />
        </g>
      </svg>
      <h2 id="rotate-title">Vire o aparelho para jogar</h2>
      <p id="rotate-text">Coloque o celular ou tablet na horizontal. Seu tempo de jogo já está contando.</p>
      <button ref={dismiss} type="button" className={`btn ${styles.skip}`} onClick={() => setDone(true)}>Continuar assim mesmo</button>
    </div>
  );
}
