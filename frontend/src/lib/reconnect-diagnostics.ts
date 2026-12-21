import { csrfToken } from './api';

type Cause = 'controle_caiu' | 'capacidade_esgotada' | 'conexao_falhou' | 'timeout_sinalizacao' |
  'timeout_primeiro_quadro' | 'acesso_encerrado' | 'erro_sinalizacao' | 'play_here' | 'chunk' |
  'page_error' | 'manual_ou_desconhecida' | 'inicial' | 'dependencias';
type Event = { event: 'falha' | 'peer' | 'recarga'; cause: Cause; attempt?: number; duration_ms?: number; changes?: number };
const RELOAD_KEY = 'locaplay:reload-cause';

export function markReload(cause: 'play_here' | 'chunk' | 'page_error') {
  try { sessionStorage.setItem(RELOAD_KEY, cause); } catch { /* armazenamento indisponível */ }
}

export function reloadCause(): Cause | null {
  let marked: string | null = null;
  try { marked = sessionStorage.getItem(RELOAD_KEY); sessionStorage.removeItem(RELOAD_KEY); } catch { /* indisponível */ }
  let navigation: PerformanceNavigationTiming | undefined;
  try { navigation = performance.getEntriesByType('navigation')[0] as PerformanceNavigationTiming | undefined; }
  catch { return null; }
  if (navigation?.type !== 'reload') return null;
  return marked === 'play_here' || marked === 'chunk' || marked === 'page_error' ? marked : 'manual_ou_desconhecida';
}

export function recordReconnectEvent(sessionId: string, token: string, event: Event) {
  // Apenas códigos fechados e números; nunca registrar token, URL, SDP ou mensagem de erro.
  try {
    console.info('[reconexao]', event);
    void fetch(`/api/sessions/${sessionId}/reconnect-event`, {
      method: 'POST', keepalive: true,
      headers: { 'Content-Type': 'application/json', 'X-Input-Token': token, 'X-CSRF-Token': csrfToken() },
      body: JSON.stringify(event),
    }).catch(() => {});
  } catch { /* Diagnóstico nunca interrompe o vídeo. */ }
}
