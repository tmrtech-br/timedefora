/** Estado completo repetido: perda/reordenação não deixa transições presas. */
export type ConsoleCommand =
  | { type: 'button'; name: string; pressed: boolean }
  | { type: 'axis'; name: string; value: number };
export const CONTROL_SAMPLE_MS = 32;
const MIN_MOUSE_WINDOW_MS = 8;
export const CONTROL_AXES = ['left_x', 'left_y', 'right_x', 'right_y'] as const;

export function isPlayerButtonBlocked(name: string, shareOn: boolean): boolean {
  return ['ps', 'home', 'guide', 'touchpad', 'touchpad_settings'].includes(name) || (name === 'share' && !shareOn);
}

/** MEL-0116: ajustes do mouse (analógico direito). Valem por navegador; o protocolo não muda. */
export type MouseCurve = 'padrao' | 'precisao' | 'rapida';
export type MouseMode = { curve: MouseCurve; deadzone: number; continuous: boolean };
export const MOUSE_SENSITIVITY_MAX = 6;
export const DEFAULT_MOUSE_MODE: MouseMode = { curve: 'padrao', deadzone: .12, continuous: false };
let mouseMode: MouseMode = DEFAULT_MOUSE_MODE;
export function normalizeMouseMode(raw: Partial<MouseMode> | null | undefined): MouseMode {
  const curve = raw?.curve === 'precisao' || raw?.curve === 'rapida' ? raw.curve : 'padrao';
  const dz = Number(raw?.deadzone);
  return { curve, deadzone: Number.isFinite(dz) ? Math.max(0, Math.min(.25, dz)) : DEFAULT_MOUSE_MODE.deadzone, continuous: raw?.continuous === true };
}
export function configureMouse(raw: Partial<MouseMode> | null | undefined): void { mouseMode = normalizeMouseMode(raw); }
export const MOUSE_PREFS_KEY = 'lp_mouse_prefs';
/** Lê as preferências deste navegador (sem armazenamento: padrão). */
export function readMousePrefs(): MouseMode {
  try { return normalizeMouseMode(JSON.parse(localStorage.getItem(MOUSE_PREFS_KEY) || 'null')); }
  catch { return DEFAULT_MOUSE_MODE; }
}
export function saveMousePrefs(raw: Partial<MouseMode>): MouseMode {
  const mode = normalizeMouseMode(raw);
  try { localStorage.setItem(MOUSE_PREFS_KEY, JSON.stringify(mode)); } catch { /* armazenamento indisponível */ }
  configureMouse(mode);
  return mode;
}

/** Forma 0..1 -> 0..1: precisão achata o início (mira fina), rápida o acentua. */
function shape(x: number, curve: MouseCurve): number {
  return curve === 'precisao' ? x ** 1.5 : curve === 'rapida' ? x ** .75 : x;
}
/** Magnitude 0..1 já com antideadzone (vence a zona morta do jogo) e curva. */
export function stickResponse(magnitude: number, mode: MouseMode = mouseMode): number {
  const m = Math.max(0, Math.min(1, magnitude));
  return m === 0 ? 0 : mode.deadzone + (1 - mode.deadzone) * shape(m, mode.curve);
}

// Ganho dobrado em relação à curva antiga (0,768): 10 px em 16 ms a 1× já passa de 0,6 e 3× satura fácil.
const MOUSE_GAIN = 1.536;
export function mouseAxis(pixels: number, sensitivity: number, duration: number): number {
  const speed = Math.abs(pixels) / Math.max(.001, duration);
  const movement = MOUSE_GAIN * speed * Math.max(.1, Math.min(MOUSE_SENSITIVITY_MAX, sensitivity));
  return Math.sign(pixels) * stickResponse(Math.min(1, 1.25 * movement / (1 + movement)));
}

/** Giro contínuo: pixels viram posição de um stick virtual (250 px a 1× = deflexão total) que se mantém até recentrar. */
const CONTINUOUS_PIXELS = 250;
export function continuousPosition(position: number, pixels: number, sensitivity: number): number {
  const gain = Math.max(.1, Math.min(MOUSE_SENSITIVITY_MAX, sensitivity)) / CONTINUOUS_PIXELS;
  return Math.max(-1, Math.min(1, position + pixels * gain));
}

export class ControlState {
  axes: Record<string, number> = Object.fromEntries(CONTROL_AXES.map(name => [name, 0]));
  buttons = new Set<string>();
  seq = 0;
  private sampledAt: number;
  private pulse: Record<string, number> = {};
  private mouse = { dx: 0, dy: 0, sensitivity: 1 };
  private virtual = { x: 0, y: 0 };
  private mouseAxes: Record<'right_x' | 'right_y', number | null> = { right_x: null, right_y: null };
  private publishedAxes = { ...this.axes };
  private publishedButtons: string[] = [];
  private buttonPublishedAt = new Map<string, number>();
  private buttonPending = new Set<string>();
  private mouseMovedAt = -Infinity;
  constructor(now = 0, private robustControls = false) { this.sampledAt = now; configureMouse(readMousePrefs()); }
  hasMouse(): boolean {
    return !!(this.mouse.dx || this.mouse.dy || this.virtual.x || this.virtual.y || this.mouseAxes.right_x !== null || this.mouseAxes.right_y !== null);
  }
  addMouse(dx: number, dy: number, sensitivity: number, now = this.sampledAt) {
    if (![dx, dy, sensitivity].every(Number.isFinite)) return;
    this.mouse.dx += dx; this.mouse.dy += dy;
    this.mouse.sensitivity = sensitivity;
    if (dx || dy) this.mouseMovedAt = now;
  }
  update(command: ConsoleCommand) {
    if (isPlayerButtonBlocked(command.name, true)) return;
    if (command.type === 'axis') {
      if (CONTROL_AXES.includes(command.name as typeof CONTROL_AXES[number]) && Number.isFinite(command.value)) {
        const value = Math.max(-1, Math.min(1, command.value));
        this.axes[command.name] = value;
        if (value !== 0) this.pulse[command.name] = value;
      }
    } else if (command.pressed) {
      this.buttons.add(command.name);
      if (this.robustControls) this.buttonPending.add(command.name);
    }
    else this.buttons.delete(command.name);
  }
  reset(now = this.sampledAt) {
    this.sampledAt = now;
    this.pulse = {};
    this.mouse.dx = 0; this.mouse.dy = 0; this.virtual = { x: 0, y: 0 };
    this.mouseAxes = { right_x: null, right_y: null };
    this.buttons.clear();
    this.buttonPending.clear(); this.buttonPublishedAt.clear(); this.mouseMovedAt = -Infinity;
    for (const name of CONTROL_AXES) this.axes[name] = 0;
    this.publishedAxes = { ...this.axes };
    this.publishedButtons = [];
  }
  packet(now = this.sampledAt + CONTROL_SAMPLE_MS, sampleMouse = true, mouseOnly = false) {
    if (this.robustControls && !mouseMode.continuous && now - this.mouseMovedAt > 50) {
      this.mouse.dx = 0; this.mouse.dy = 0;
      this.mouseAxes = { right_x: null, right_y: null };
    }
    // Conservar um toque não zero até um envio; o centro sai no seguinte.
    // Um valor por eixo, sem histórico de movimentos.
    const axes = { ...(mouseOnly ? this.publishedAxes : this.axes) };
    if (!mouseOnly) {
      for (const name of CONTROL_AXES) {
        if (axes[name] === 0 && this.pulse[name] !== undefined) axes[name] = this.pulse[name];
      }
      // A amostra intermediária repete os demais controles já publicados;
      // não antecipa eixos nem consome pulsos de teclado/gamepad.
      this.publishedAxes = { ...axes };
      this.publishedButtons = [...this.buttons];
      if (this.robustControls) {
        for (const name of this.buttonPending) {
          if (!this.buttonPublishedAt.has(name)) this.buttonPublishedAt.set(name, now);
        }
        for (const [name, first] of this.buttonPublishedAt) {
          if (!this.buttons.has(name) && now - first >= 40) {
            this.buttonPublishedAt.delete(name); this.buttonPending.delete(name);
          } else if (!this.publishedButtons.includes(name)) this.publishedButtons.push(name);
        }
      }
      this.pulse = {};
    }
    // Cada tick periódico amostra; só janelas minúsculas acumulam. Botões repetem
    // o último resultado, mesmo quando há relatórios novos pendentes.
    const duration = now - this.sampledAt;
    if (sampleMouse && duration >= MIN_MOUSE_WINDOW_MS) {
      if (mouseMode.continuous) {
        this.virtual.x = continuousPosition(this.virtual.x, this.mouse.dx, this.mouse.sensitivity);
        this.virtual.y = continuousPosition(this.virtual.y, this.mouse.dy, this.mouse.sensitivity);
        this.mouseAxes.right_x = this.virtual.x ? Math.sign(this.virtual.x) * stickResponse(Math.abs(this.virtual.x)) : null;
        this.mouseAxes.right_y = this.virtual.y ? Math.sign(this.virtual.y) * stickResponse(Math.abs(this.virtual.y)) : null;
      } else {
        this.virtual = { x: 0, y: 0 };
        this.mouseAxes.right_x = this.mouse.dx ? mouseAxis(this.mouse.dx, this.mouse.sensitivity, duration) : null;
        this.mouseAxes.right_y = this.mouse.dy ? mouseAxis(this.mouse.dy, this.mouse.sensitivity, duration) : null;
      }
      this.mouse.dx = 0; this.mouse.dy = 0;
      this.sampledAt = now;
    }
    for (const name of ['right_x', 'right_y'] as const) {
      if (this.robustControls && !mouseMode.continuous && now - this.mouseMovedAt > 50) this.mouseAxes[name] = null;
      if (this.mouseAxes[name] !== null) axes[name] = this.mouseAxes[name];
    }
    return JSON.stringify({ type: 'state', seq: ++this.seq, axes, buttons: this.publishedButtons });
  }
}

/** Todos os caminhos de saída compartilham a mesma neutralização. */
export function installInputSafety(windowTarget: EventTarget, documentTarget: EventTarget & { hidden: boolean }, reset: () => void): () => void {
  const visibility = () => { if (documentTarget.hidden) reset(); };
  const events = ['blur', 'pagehide', 'orientationchange', 'gamepaddisconnected'];
  for (const name of events) windowTarget.addEventListener(name, reset);
  documentTarget.addEventListener('fullscreenchange', reset);
  documentTarget.addEventListener('visibilitychange', visibility);
  return () => {
    for (const name of events) windowTarget.removeEventListener(name, reset);
    documentTarget.removeEventListener('fullscreenchange', reset);
    documentTarget.removeEventListener('visibilitychange', visibility);
    reset();
  };
}
