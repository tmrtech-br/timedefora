'use client';

import { useCallback, useEffect, useRef, useState } from 'react';
import { HERO, SIZES, WORLD, jump, newGame, score, step, type Obstacle } from '@/lib/maintenanceGame';
import styles from './MaintenanceGame.module.css';

type Phase = 'ready' | 'running' | 'paused' | 'over';
const BEST_KEY = 'tdf-locadora-best';
const SPINES = ['#6d2fb5', '#1f8fa8', '#b5821f', '#a83250', '#3a3470', '#2a7a56'];

/** Contador no estilo do visor de videocassete. */
const counter = (value: number) => String(value).padStart(5, '0');

function box(c: CanvasRenderingContext2D, color: string, x: number, y: number, w: number, h: number) {
  c.fillStyle = color;
  c.fillRect(Math.round(x), Math.round(y), w, h);
}

/** Estantes da locadora ao fundo, com as lombadas das fitas. */
function drawStore(c: CanvasRenderingContext2D, offset: number) {
  box(c, '#0d0a1c', 0, 0, WORLD.width, WORLD.height);
  for (const shelf of [58, 102]) {
    box(c, '#2b2150', 0, shelf, WORLD.width, 3);
    const shift = offset % 11;
    for (let i = 0; i < 57; i++) {
      const id = i + Math.floor(offset / 11) + shelf;
      if (id % 9 === 0) continue;
      const height = 22 + (id * 7) % 9;
      c.globalAlpha = 0.34;
      box(c, SPINES[id % SPINES.length], i * 11 - shift, shelf - height, 9, height);
      c.globalAlpha = 1;
    }
  }
  c.font = 'italic 800 17px ui-monospace, Consolas, monospace';
  c.textAlign = 'center';
  c.shadowColor = '#b13cff';
  c.shadowBlur = 12;
  c.fillStyle = '#f0d6ff';
  c.fillText('LOCADORA TIME DE FORA', WORLD.width / 2, 20);
  c.shadowBlur = 0;
  box(c, '#29d6f0', 0, WORLD.ground, WORLD.width, 2);
  for (let x = -(offset * 3 % 40); x < WORLD.width; x += 40) box(c, '#241c45', x, WORLD.ground + 10, 20, 4);
}

/** O herói: uma fita VHS de tênis. */
function drawHero(c: CanvasRenderingContext2D, y: number, frame: number, over: boolean) {
  const x = HERO.x;
  const top = WORLD.ground + y - HERO.height;
  box(c, '#17141f', x, top, HERO.width, 25);
  c.strokeStyle = '#b13cff';
  c.lineWidth = 2;
  c.strokeRect(x + 1, top + 1, HERO.width - 2, 23);
  box(c, '#f4f0ff', x + 5, top + 4, 30, 7);
  for (const reel of [x + 11, x + 29]) {
    c.fillStyle = '#29d6f0';
    c.beginPath();
    c.arc(reel, top + 18, 4.5, 0, Math.PI * 2);
    c.fill();
    box(c, '#17141f', reel - 1, top + 17, 2, 2);
  }
  box(c, '#17141f', x + 12, top + 6, 3, over ? 1 : 3);
  box(c, '#17141f', x + 24, top + 6, 3, over ? 1 : 3);
  const stride = y < 0 || over ? 0 : Math.floor(frame / 6) % 2 ? 3 : -3;
  for (const [leg, move] of [[x + 10, stride], [x + 27, -stride]]) {
    box(c, '#a9a2c3', leg, top + 25, 3, 6);
    box(c, '#ffbf3c', leg - 1 + move, top + 29, 9, 5);
  }
}

function drawObstacle(c: CanvasRenderingContext2D, obstacle: Obstacle) {
  const { width, height, lift } = SIZES[obstacle.kind];
  const x = obstacle.x;
  const y = WORLD.ground - lift - height;
  if (obstacle.kind === 'tapes') {
    for (let i = 0; i < 3; i++) {
      box(c, ['#ff4b5c', '#ffbf3c', '#29d6f0'][i], x + (i % 2) * 3, y + i * 10, width - 4, 9);
      box(c, '#f4f0ff', x + 7, y + i * 10 + 3, 11, 3);
    }
  } else if (obstacle.kind === 'tv') {
    box(c, '#6b6485', x, y + 5, width, height - 8);
    box(c, '#0f2b33', x + 4, y + 9, width - 14, height - 16);
    box(c, '#29d6f0', x + 6, y + 15, width - 18, 2);
    box(c, '#ffbf3c', x + width - 7, y + 11, 3, 3);
    box(c, '#6b6485', x + 5, y + height - 3, 5, 3);
    box(c, '#6b6485', x + width - 10, y + height - 3, 5, 3);
    box(c, '#a9a2c3', x + 11, y, 2, 6);
    box(c, '#a9a2c3', x + 23, y + 1, 2, 5);
  } else if (obstacle.kind === 'bin') {
    box(c, '#ffbf3c', x, y + 6, width, height - 6);
    box(c, '#17141f', x + 3, y + 12, width - 6, 8);
    box(c, '#ff4b5c', x + 5, y, 9, 8);
    box(c, '#b13cff', x + 16, y + 2, 9, 6);
  } else {
    c.fillStyle = '#dfe9ff';
    c.beginPath();
    c.ellipse(x + width / 2, y + height / 2, width / 2, height / 2, 0, 0, Math.PI * 2);
    c.fill();
    box(c, '#b13cff', x + 4, y + height / 2 - 1, 6, 2);
    box(c, '#0d0a1c', x + width / 2 - 3, y + height / 2 - 2, 6, 4);
  }
}

export default function MaintenanceGame() {
  const canvas = useRef<HTMLCanvasElement>(null);
  const stage = useRef<HTMLButtonElement>(null);
  const game = useRef(newGame());
  const frames = useRef(0);
  const [phase, setPhase] = useState<Phase>('ready');
  const [points, setPoints] = useState(0);
  const [best, setBest] = useState(0);
  const phaseRef = useRef<Phase>('ready');
  phaseRef.current = phase;

  const draw = useCallback(() => {
    const element = canvas.current;
    const c = element?.getContext('2d');
    if (!element || !c) return;
    const scale = Math.min(window.devicePixelRatio || 1, 2);
    if (element.width !== WORLD.width * scale) {
      element.width = WORLD.width * scale;
      element.height = WORLD.height * scale;
    }
    c.setTransform(scale, 0, 0, scale, 0, 0);
    const still = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    drawStore(c, still ? 0 : game.current.distance / 4);
    game.current.obstacles.forEach((obstacle) => drawObstacle(c, obstacle));
    drawHero(c, game.current.y, frames.current, game.current.over);
  }, []);

  useEffect(() => {
    try { setBest(Number(window.localStorage.getItem(BEST_KEY)) || 0); } catch { /* navegação privada */ }
    draw();
    stage.current?.focus({ preventScroll: true });
  }, [draw]);

  // Pausa quando a aba fica oculta.
  useEffect(() => {
    const hide = () => { if (document.hidden && phaseRef.current === 'running') setPhase('paused'); };
    document.addEventListener('visibilitychange', hide);
    return () => document.removeEventListener('visibilitychange', hide);
  }, []);

  useEffect(() => {
    if (phase !== 'running') return;
    let request = 0;
    let last = performance.now();
    let pending = 0;
    const tick = (now: number) => {
      // Passo fixo: a velocidade é a mesma em telas de 60 ou 120 Hz.
      pending += Math.min(now - last, 100);
      last = now;
      while (pending >= 1000 / 60) {
        step(game.current);
        frames.current += 1;
        pending -= 1000 / 60;
      }
      draw();
      const current = score(game.current);
      setPoints(current);
      if (game.current.over) {
        setPhase('over');
        setBest((previous) => {
          const next = Math.max(previous, current);
          try { window.localStorage.setItem(BEST_KEY, String(next)); } catch { /* sem armazenamento */ }
          return next;
        });
        return;
      }
      request = requestAnimationFrame(tick);
    };
    request = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(request);
  }, [phase, draw]);

  function act() {
    if (document.hidden) return;
    if (phase === 'running') { jump(game.current); return; }
    if (phase === 'over') { game.current = newGame(); setPoints(0); }
    setPhase('running');
  }

  const isAction = (key: string) => key === ' ' || key === 'Enter' || key === 'ArrowUp';

  return <div className={styles.game}>
    <div className={styles.osd}>
      <span className={styles.mode} data-phase={phase}>{phase === 'running' ? '▶ PLAY' : phase === 'paused' ? '❚❚ PAUSA' : '■ STOP'}</span>
      <span>CONTADOR {counter(points)}</span>
      <span>RECORDE {counter(best)}</span>
    </div>
    <button ref={stage} type="button" className={styles.stage} aria-label="Corrida da fita: toque ou aperte espaço para pular"
      onPointerDown={(event) => { if (event.button === 0) act(); }}
      onKeyDown={(event) => { if (isAction(event.key)) { event.preventDefault(); if (!event.repeat) act(); } }}
      onKeyUp={(event) => { if (isAction(event.key)) event.preventDefault(); }}
      onClick={(event) => {
        // Leitores de tela ativam pelo click, sem pointerdown ou keydown.
        // Os demais cliques já foram tratados para manter o salto responsivo.
        if (event.detail === 0) act();
      }}>
      <canvas ref={canvas} className={styles.canvas} aria-hidden="true" />
      {phase !== 'running' && <span className={styles.overlay}>
        <strong>{phase === 'over' ? 'FIM DA FITA' : phase === 'paused' ? 'FITA PAUSADA' : 'CORRIDA DA FITA'}</strong>
        <span>{phase === 'over' ? 'Por favor, rebobine antes de devolver. Toque para jogar de novo.'
          : phase === 'paused' ? 'Toque para continuar.' : 'Pule as pilhas, as TVs e os cestos. Disco voando? Fique no chão.'}</span>
      </span>}
    </button>
    <p className={styles.help}>Toque na tela do jogo ou use espaço e seta para cima.</p>
    <p className={styles.srOnly} role="status">{phase === 'over' ? `Fim de jogo com ${points} pontos.` : ''}</p>
  </div>;
}
