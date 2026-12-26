/** Card 539: consulta periódica para telas abertas por muita gente.
 * Espera o intervalo com até 15% de variação (os clientes não batem juntos), não consulta com a aba oculta, nunca
 * sobrepõe pedidos e consulta na hora quando a aba volta, a janela ganha foco ou a conexão retorna. */
const JITTER = 0.15;
const MIN_GAP_MS = 2000; // voltar para a aba dispara foco e visibilidade juntos

export function startPolling(run: () => unknown, intervalMs: number | (() => number), options: { immediate?: boolean } = {}): () => void {
  let timer: ReturnType<typeof setTimeout> | undefined;
  let busy = false;
  let stopped = false;
  let lastStart = Date.now();
  const hidden = () => document.visibilityState === 'hidden';

  function schedule() {
    clearTimeout(timer);
    timer = undefined;
    if (stopped || busy || hidden()) return;
    const base = typeof intervalMs === 'function' ? intervalMs() : intervalMs;
    timer = setTimeout(tick, Math.round(base * (1 - JITTER + Math.random() * 2 * JITTER)));
  }
  async function tick() {
    if (stopped || busy) return;
    clearTimeout(timer);
    busy = true;
    lastStart = Date.now();
    try {
      await run();
    } catch {
      // quem chama mostra o erro; o polling segue
    } finally {
      busy = false;
      schedule();
    }
  }
  function wake() {
    if (hidden()) clearTimeout(timer);
    else if (Date.now() - lastStart >= MIN_GAP_MS) void tick();
    else schedule();
  }

  document.addEventListener('visibilitychange', wake);
  window.addEventListener('focus', wake);
  window.addEventListener('online', wake);
  if (options.immediate) void tick();
  else schedule();
  return () => {
    stopped = true;
    clearTimeout(timer);
    document.removeEventListener('visibilitychange', wake);
    window.removeEventListener('focus', wake);
    window.removeEventListener('online', wake);
  };
}
