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

export function mouseAxis(pixels: number, sensitivity: number, duration: number): number {
  // Ganho temporal da curva antiga com reserva de 25% para atingir 1,0.
  // Sensibilidade altera o ganho, sem reduzir o limite físico do DS4.
  const speed = Math.abs(pixels) / Math.max(.001, duration);
  const movement = .768 * speed * Math.max(.1, Math.min(3, sensitivity));
  return Math.sign(pixels) * (.12 + .88 * Math.min(1, 1.25 * movement / (1 + movement)));
}

export class ControlState {
  axes: Record<string, number> = Object.fromEntries(CONTROL_AXES.map(name => [name, 0]));
  buttons = new Set<string>();
  seq = 0;
  private sampledAt: number;
  private pulse: Record<string, number> = {};
  private mouse = { dx: 0, dy: 0, sensitivity: 1 };
  private mouseAxes: Record<'right_x' | 'right_y', number | null> = { right_x: null, right_y: null };
  private publishedAxes = { ...this.axes };
  private publishedButtons: string[] = [];
  constructor(now = 0) { this.sampledAt = now; }
  hasMouse(): boolean {
    return !!(this.mouse.dx || this.mouse.dy || this.mouseAxes.right_x !== null || this.mouseAxes.right_y !== null);
  }
  addMouse(dx: number, dy: number, sensitivity: number) {
    if (![dx, dy, sensitivity].every(Number.isFinite)) return;
    this.mouse.dx += dx; this.mouse.dy += dy;
    this.mouse.sensitivity = sensitivity;
  }
  update(command: ConsoleCommand) {
    if (isPlayerButtonBlocked(command.name, true)) return;
    if (command.type === 'axis') {
      if (CONTROL_AXES.includes(command.name as typeof CONTROL_AXES[number]) && Number.isFinite(command.value)) {
        const value = Math.max(-1, Math.min(1, command.value));
        this.axes[command.name] = value;
        if (value !== 0) this.pulse[command.name] = value;
      }
    } else if (command.pressed) this.buttons.add(command.name);
    else this.buttons.delete(command.name);
  }
  reset(now = this.sampledAt) {
    this.sampledAt = now;
    this.pulse = {};
    this.mouse.dx = 0; this.mouse.dy = 0;
    this.mouseAxes = { right_x: null, right_y: null };
    this.buttons.clear();
    for (const name of CONTROL_AXES) this.axes[name] = 0;
    this.publishedAxes = { ...this.axes };
    this.publishedButtons = [];
  }
  packet(now = this.sampledAt + CONTROL_SAMPLE_MS, sampleMouse = true, mouseOnly = false) {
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
      this.pulse = {};
    }
    // Cada tick periódico amostra; só janelas minúsculas acumulam. Botões repetem
    // o último resultado, mesmo quando há relatórios novos pendentes.
    const duration = now - this.sampledAt;
    if (sampleMouse && duration >= MIN_MOUSE_WINDOW_MS) {
      this.mouseAxes.right_x = this.mouse.dx ? mouseAxis(this.mouse.dx, this.mouse.sensitivity, duration) : null;
      this.mouseAxes.right_y = this.mouse.dy ? mouseAxis(this.mouse.dy, this.mouse.sensitivity, duration) : null;
      this.mouse.dx = 0; this.mouse.dy = 0;
      this.sampledAt = now;
    }
    for (const name of ['right_x', 'right_y'] as const) {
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
