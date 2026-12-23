'use client';
import { useCallback, useEffect, useRef, useState } from 'react';
import { Volume2, VolumeX, X, HelpCircle, Lock, Settings } from 'lucide-react';
import type { InputCommand } from '@/lib/gamebridge';
import { mapStickAxes } from '@/lib/stick-curve';
import { createDoubleTap, useL3R3Input } from '@/lib/touch-prefs';
import L3R3Picker from '@/components/L3R3Picker';

/**
 * Controle na tela para celular/tablet no layout PS Remote Play:
 * L2/L1 no canto superior esquerdo, R2/R1 no canto superior direito, D-pad à esquerda,
 * △/□/○/✕ em losango à direita, analógicos translúcidos e barra inferior discreta, com Options.
 * L3/R3 (card 514): no celular, dois toques no centro do analógico travam/soltam (padrão) ou botões dedicados.
 * Os comandos são os mesmos do controle físico (validados no servidor; Share/PS/Touchpad bloqueados).
 */
type Send = (c: InputCommand) => void;
type L3R3Name = 'l3' | 'r3';
type L3R3Mode = 'hold' | 'toggle';
type L3R3Modes = Record<L3R3Name, L3R3Mode>;

const L3R3_MODE_KEY = 'tg-l3r3-mode';
const DEFAULT_L3R3_MODES: L3R3Modes = { l3: 'hold', r3: 'hold' };

function loadL3R3Modes(): L3R3Modes {
  try {
    const raw = localStorage.getItem(L3R3_MODE_KEY);
    if (!raw) return DEFAULT_L3R3_MODES;
    const parsed = JSON.parse(raw) as Partial<L3R3Modes>;
    return {
      l3: parsed.l3 === 'toggle' ? 'toggle' : 'hold',
      r3: parsed.r3 === 'toggle' ? 'toggle' : 'hold',
    };
  } catch {
    return DEFAULT_L3R3_MODES;
  }
}

function saveL3R3Modes(modes: L3R3Modes): void {
  try {
    localStorage.setItem(L3R3_MODE_KEY, JSON.stringify(modes));
  } catch {
    /* armazenamento indisponível */
  }
}


/** Mantém a última função de envio sem recriar os efeitos: trocar `send` não pode soltar um botão apertado. */
function useLatest<T>(value: T) {
  const ref = useRef(value);
  ref.current = value;
  return ref;
}

function Btn({ name, label, className, send, title, disabled = false }: { name: string; label: string; className: string; send: Send; title?: string; disabled?: boolean }) {
  const down = useRef(false);
  const pointer = useRef<number | null>(null);
  const sendRef = useLatest(send);
  const disabledRef = useLatest(disabled);
  const press = (pressed: boolean) => {
    if (pressed && disabledRef.current) return;
    if (down.current === pressed) return;
    down.current = pressed;
    if (pressed && navigator.vibrate) navigator.vibrate(8);
    sendRef.current({ type: 'button', name, pressed });
  };
  useEffect(() => {
    if (disabled) { pointer.current = null; press(false); }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [disabled]);
  useEffect(() => {
    const release = () => { pointer.current = null; press(false); };
    window.addEventListener('locaplay-input-reset', release);
    return () => { window.removeEventListener('locaplay-input-reset', release); release(); };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [name]);
  const releasePointer = (id: number) => { if (pointer.current === id) { pointer.current = null; press(false); } };
  return (
    <button type="button" className={`tg-btn ${className}`} aria-label={title ?? label} disabled={disabled}
      onPointerDown={(e) => { e.preventDefault(); if (disabled || pointer.current !== null) return; pointer.current = e.pointerId; e.currentTarget.setPointerCapture(e.pointerId); press(true); }}
      onPointerUp={(e) => releasePointer(e.pointerId)} onPointerCancel={(e) => releasePointer(e.pointerId)} onLostPointerCapture={(e) => releasePointer(e.pointerId)}
      onContextMenu={(e) => e.preventDefault()}>
      {label}
    </button>
  );
}

function L3R3Btn({
  name,
  label,
  mode,
  onToggleMode,
  send,
  disabled = false,
}: {
  name: L3R3Name;
  label: string;
  mode: L3R3Mode;
  onToggleMode: () => void;
  send: Send;
  disabled?: boolean;
}) {
  const [active, setActive] = useState(false);
  const activeRef = useRef(false);
  const pointer = useRef<number | null>(null);
  const sendRef = useLatest(send);
  const disabledRef = useLatest(disabled);

  const setPressed = useCallback((next: boolean) => {
    if (next && disabledRef.current) return;
    if (activeRef.current === next) return;
    activeRef.current = next;
    setActive(next);
    if (next && navigator.vibrate) navigator.vibrate(8);
    sendRef.current({ type: 'button', name, pressed: next });
  }, [disabledRef, name, sendRef]);

  useEffect(() => {
    if (disabled) { pointer.current = null; setPressed(false); }
  }, [disabled, setPressed]);

  useEffect(() => {
    if (mode === 'hold' && activeRef.current) setPressed(false);
  }, [mode, setPressed]);

  useEffect(() => {
    const release = () => { pointer.current = null; setPressed(false); };
    window.addEventListener('locaplay-input-reset', release);
    return () => { window.removeEventListener('locaplay-input-reset', release); release(); };
  }, [setPressed]);

  const releasePointer = (id: number) => {
    if (pointer.current !== id) return;
    pointer.current = null;
    if (mode === 'hold') setPressed(false);
  };

  return (
    <div className={`tg-l3r3-wrap tg-l3r3-${name}`}>
      <button
        type="button"
        className={`tg-btn tg-l3r3${active ? ' tg-active' : ''}`}
        aria-label={label}
        aria-pressed={active}
        data-mode={mode}
        disabled={disabled}
        onPointerDown={(e) => {
          e.preventDefault();
          if (disabled || pointer.current !== null) return;
          pointer.current = e.pointerId;
          e.currentTarget.setPointerCapture(e.pointerId);
          setPressed(mode === 'toggle' ? !activeRef.current : true);
        }}
        onPointerUp={(e) => releasePointer(e.pointerId)}
        onPointerCancel={(e) => releasePointer(e.pointerId)}
        onLostPointerCapture={(e) => releasePointer(e.pointerId)}
        onContextMenu={(e) => e.preventDefault()}
      >
        {label}
      </button>
      <button
        type="button"
        className="tg-l3r3-mode"
        data-mode={mode}
        disabled={disabled}
        aria-label={`Modo ${label}: ${mode === 'hold' ? 'Segurar' : 'Alternar'}`}
        onPointerDown={(e) => e.stopPropagation()}
        onClick={onToggleMode}
        onContextMenu={(e) => e.preventDefault()}
      >
        {mode === 'hold' ? 'SEG' : 'ALT'}
      </button>
    </div>
  );
}

function Stick({ side, send, disabled = false, doubleTap = false }: { side: 'left' | 'right'; send: Send; disabled?: boolean; doubleTap?: boolean }) {
  const base = useRef<HTMLDivElement>(null);
  const knob = useRef<HTMLDivElement>(null);
  const pointer = useRef<number | null>(null);
  const active = useRef(false);
  const axes = side === 'left' ? (['left_x', 'left_y'] as const) : (['right_x', 'right_y'] as const);
  const sendRef = useLatest(send);
  const disabledRef = useLatest(disabled);
  const lockName: L3R3Name = side === 'left' ? 'l3' : 'r3';
  const [locked, setLocked] = useState(false);
  const lockedRef = useRef(false);
  const tap = useRef(createDoubleTap());
  const setLock = (next: boolean) => {
    if (lockedRef.current === next) return;
    lockedRef.current = next;
    setLocked(next);
    sendRef.current({ type: 'button', name: lockName, pressed: next });
  };
  /** Distância do dedo ao centro, em raios do analógico. */
  function distance(clientX: number, clientY: number) {
    const r = base.current?.getBoundingClientRect();
    if (!r) return Infinity;
    const radius = r.width / 2;
    return Math.hypot(clientX - (r.left + radius), clientY - (r.top + radius)) / radius;
  }
  function move(clientX: number, clientY: number) {
    if (disabledRef.current) return;
    const el = base.current;
    if (!el) return;
    const r = el.getBoundingClientRect();
    const radius = r.width / 2;
    let dx = (clientX - (r.left + radius)) / radius, dy = (clientY - (r.top + radius)) / radius;
    const len = Math.hypot(dx, dy);
    if (len > 1) { dx /= len; dy /= len; }
    if (knob.current) knob.current.style.transform = `translate(${dx * radius * 0.56}px, ${dy * radius * 0.56}px)`;
    active.current = true;
    const [vx, vy] = mapStickAxes(side, dx, dy);
    // O transporte consolida os eixos; sempre guardar inclusive a última amostra.
    sendRef.current({ type: 'axis', name: axes[0], value: vx });
    sendRef.current({ type: 'axis', name: axes[1], value: vy });
  }
  function release() {
    pointer.current = null;
    if (knob.current) knob.current.style.transform = '';
    if (!active.current) return;
    active.current = false;
    sendRef.current({ type: 'axis', name: axes[0], value: 0 });
    sendRef.current({ type: 'axis', name: axes[1], value: 0 });
  }
  // Reset (perda de foco, queda, tela cheia) e fim da sessão soltam o analógico, a trava e o primeiro toque pendente.
  function reset() {
    release();
    tap.current.cancel();
    setLock(false);
  }
  useEffect(() => {
    if (disabled) reset();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [disabled]);
  useEffect(() => {
    window.addEventListener('locaplay-input-reset', reset);
    return () => { window.removeEventListener('locaplay-input-reset', reset); reset(); };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [side, doubleTap]);
  const releasePointer = (id: number) => { if (pointer.current === id) { tap.current.cancel(); release(); } };
  const finishPointer = (e: React.PointerEvent) => {
    if (pointer.current !== e.pointerId) return;
    tap.current.move(distance(e.clientX, e.clientY));
    const double = tap.current.up(performance.now());
    release();
    if (!double || !doubleTap || disabledRef.current) return;
    const next = !lockedRef.current;
    setLock(next);
    navigator.vibrate?.(next ? [15, 60, 15] : 15);
  };
  return (
    <div ref={base} className={`tg-stick tg-stick-${side}${locked ? ' tg-stick-locked' : ''}`} role="group" aria-roledescription="analógico virtual" aria-label={`Analógico ${side === 'left' ? 'esquerdo' : 'direito'}`} aria-disabled={disabled || undefined}
      onPointerDown={(e) => { e.preventDefault(); if (disabled || pointer.current !== null) return; pointer.current = e.pointerId; e.currentTarget.setPointerCapture(e.pointerId); tap.current.down(performance.now(), distance(e.clientX, e.clientY)); move(e.clientX, e.clientY); }}
      onPointerMove={(e) => { if (!disabled && pointer.current === e.pointerId && e.currentTarget.hasPointerCapture(e.pointerId)) { tap.current.move(distance(e.clientX, e.clientY)); move(e.clientX, e.clientY); } }}
      onPointerUp={finishPointer} onPointerCancel={(e) => releasePointer(e.pointerId)} onLostPointerCapture={(e) => releasePointer(e.pointerId)}>
      <div ref={knob} className="tg-knob" />
      <span className="tg-lock-badge" role="status">{locked && <><Lock size={11} aria-hidden />{lockName.toUpperCase()} travado</>}</span>
    </div>
  );
}

export default function TouchGamepad({
  send,
  disabled = false,
  muted = true,
  onToggleSound,
  onClose,
  touchDevice = false,
}: {
  send: Send;
  disabled?: boolean;
  shareOn?: boolean;
  muted?: boolean;
  onToggleSound?: () => void;
  onClose?: () => void;
  /** Celular/tablet. No computador o controle na tela continua só com os botões L3/R3. */
  touchDevice?: boolean;
}) {
  const [modes, setModes] = useState<L3R3Modes>(DEFAULT_L3R3_MODES);
  const [panel, setPanel] = useState<'help' | 'options' | null>(null);
  const preference = useL3R3Input();
  const doubleTap = touchDevice && preference === 'doubletap';

  useEffect(() => {
    setModes(loadL3R3Modes());
  }, []);

  const toggleMode = useCallback((name: L3R3Name) => {
    setModes((prev) => {
      const next: L3R3Modes = { ...prev, [name]: prev[name] === 'hold' ? 'toggle' : 'hold' };
      saveL3R3Modes(next);
      return next;
    });
  }, []);

  return (
    <div
      className={`touch-gamepad${disabled ? ' touch-gamepad-disabled' : ''}`}
      aria-label="Controle na tela"
      aria-disabled={disabled || undefined}
      data-disabled={disabled ? 'true' : undefined}
    >
      <div className="tg-shoulders tg-left">
        <Btn name="l2" label="L2" className="tg-trigger" send={send} disabled={disabled} />
        <Btn name="l1" label="L1" className="tg-trigger" send={send} disabled={disabled} />
      </div>
      <div className="tg-shoulders tg-right">
        <Btn name="r2" label="R2" className="tg-trigger" send={send} disabled={disabled} />
        <Btn name="r1" label="R1" className="tg-trigger" send={send} disabled={disabled} />
      </div>
      <div className="tg-dpad">
        <Btn name="dpad_up" label="▲" className="tg-up" send={send} disabled={disabled} />
        <Btn name="dpad_left" label="◀" className="tg-left-btn" send={send} disabled={disabled} />
        <Btn name="dpad_right" label="▶" className="tg-right-btn" send={send} disabled={disabled} />
        <Btn name="dpad_down" label="▼" className="tg-down" send={send} disabled={disabled} />
      </div>
      <div className="tg-face">
        <Btn name="triangle" label="△" className="tg-triangle" send={send} disabled={disabled} />
        <Btn name="square" label="□" className="tg-square" send={send} disabled={disabled} />
        <Btn name="circle" label="○" className="tg-circle" send={send} disabled={disabled} />
        <Btn name="cross" label="✕" className="tg-cross" send={send} disabled={disabled} />
      </div>
      <div className="tg-stick-unit tg-stick-unit-left">
        <Stick side="left" send={send} disabled={disabled} doubleTap={doubleTap} />
        {!doubleTap && <L3R3Btn name="l3" label="L3" mode={modes.l3} onToggleMode={() => toggleMode('l3')} send={send} disabled={disabled} />}
      </div>
      <div className="tg-stick-unit tg-stick-unit-right">
        {!doubleTap && <L3R3Btn name="r3" label="R3" mode={modes.r3} onToggleMode={() => toggleMode('r3')} send={send} disabled={disabled} />}
        <Stick side="right" send={send} disabled={disabled} doubleTap={doubleTap} />
      </div>
      {panel === 'options' && <div className="tg-help" role="dialog" aria-label="Opções do controle" onPointerDown={(e) => e.stopPropagation()}>
        <L3R3Picker />
        <button type="button" className="tg-help-close" onClick={() => setPanel(null)}>Pronto</button>
      </div>}
      {panel === 'help' && <div className="tg-help" role="dialog" aria-label="Como usar o controle na tela" onPointerDown={(e) => e.stopPropagation()}>
        <p><b>Analógico</b>: toque e arraste. Quanto mais longe do centro, mais forte o movimento. Esquerdo = andar; direito = câmera.</p>
        {doubleTap ? <p><b>L3 / R3</b>: é apertar o analógico (clicar). Toque duas vezes rápido no centro do analógico para travar (esquerdo = L3, direito = R3) e mais duas para soltar. Na engrenagem dá para trocar por botões.</p> : <>
          <p><b>L3 / R3</b>: é apertar o analógico (clicar). Toque no botão L3 (esquerdo) ou R3 (direito). No PC são as teclas C e V.</p>
          <p><b>SEG / ALT</b> (embaixo de L3/R3): SEG aperta só enquanto você segura o botão; ALT liga ao tocar e desliga no próximo toque (bom para correr).</p>
        </>}
        <p><b>OPTIONS</b> (barra de baixo): abre o menu do jogo, para pausar ou sair da partida.</p>
        <button type="button" className="tg-help-close" onClick={() => setPanel(null)}>Entendi</button>
      </div>}
      <div className="tg-bar">
        {/* Sem este botão o jogador no celular não abre o menu do jogo (pausar, sair da partida). */}
        <Btn name="options" label="OPTIONS" title="Options (menu do jogo)" className="tg-bar-btn tg-options" send={send} disabled={disabled} />
        <button type="button" className={`tg-bar-btn${panel === 'help' ? ' tg-bar-btn-on' : ''}`} aria-label="Ajuda do controle" aria-expanded={panel === 'help'}
          onClick={() => setPanel((v) => v === 'help' ? null : 'help')} onContextMenu={(e) => e.preventDefault()}><HelpCircle size={16} aria-hidden /></button>
        <button
          type="button"
          className={`tg-bar-btn tg-sound${muted ? '' : ' tg-bar-btn-on'}`}
          aria-label={muted ? 'Ativar som' : 'Silenciar som'}
          aria-pressed={!muted}
          onClick={onToggleSound}
          onContextMenu={(e) => e.preventDefault()}
        >
          {muted ? <VolumeX size={16} aria-hidden /> : <Volume2 size={16} aria-hidden />}
          {muted && touchDevice && <span aria-hidden>Ativar som</span>}
        </button>
        {touchDevice && <button type="button" className={`tg-bar-btn${panel === 'options' ? ' tg-bar-btn-on' : ''}`} aria-label="Opções do controle" aria-expanded={panel === 'options'}
          onClick={() => setPanel((v) => v === 'options' ? null : 'options')} onContextMenu={(e) => e.preventDefault()}><Settings size={16} aria-hidden /></button>}
        <button
          type="button"
          className="tg-bar-btn"
          aria-label="Fechar controle"
          onClick={onClose}
          onContextMenu={(e) => e.preventDefault()}
        >
          <X size={16} aria-hidden />
        </button>
      </div>
    </div>
  );
}
