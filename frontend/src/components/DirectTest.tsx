'use client';
import { useCallback, useEffect, useRef, useState } from 'react';
import { Alert } from '@/components/ui';
import { api } from '@/lib/api';
import { runDirectTest } from '@/lib/directTest';

type Info = { required: boolean; ice_servers: RTCIceServer[] };
type State = 'idle' | 'testing' | 'passed' | 'failed' | 'unavailable';

const MESSAGES = {
  testing: 'Testando se sua rede conecta direto ao console…',
  passed: 'Sua conexão funciona. Jogue pela mesma rede em que fez o teste.',
  failed: 'Sua rede não conecta direto ao console neste momento. Nada foi cobrado. Tente o Wi-Fi de casa em vez do 4G, ou outra rede.',
  unavailable: 'Não conseguimos testar agora. Tente em instantes.',
};

/** Estado do teste exigido antes do pagamento. `blocked` segura os botões de pagar. */
export function useDirectTest(reservationId: string, waiting: boolean) {
  const [state, setState] = useState<State>('idle');
  const [required, setRequired] = useState(false);
  const proof = useRef<string | null>(null);
  const running = useRef(false);
  const run = useCallback(async () => {
    if (running.current) return;
    running.current = true;
    try {
      // Sem resposta, o servidor continua sendo quem decide no pagamento.
      const info = await api<Info>(`/reservations/${reservationId}/direct-test`).catch(() => null);
      setRequired(!!info?.required);
      proof.current = null;
      if (!info?.required) { setState('idle'); return; }
      setState('testing');
      const result = await runDirectTest(reservationId, info.ice_servers);
      if ('proof' in result) { proof.current = result.proof; setState('passed'); }
      else setState(result.failed);
    } finally { running.current = false; }
  }, [reservationId]);
  useEffect(() => { if (waiting) void run(); }, [waiting, run]);
  return { state, proof, run, blocked: required && state !== 'passed' };
}

export function DirectTestNotice({ state, onRetry }: { state: State; onRetry: () => void }) {
  if (state === 'idle') return null;
  return <div role="status" aria-live="polite">
    <Alert inline kind={state === 'passed' ? 'ok' : state === 'testing' ? 'info' : 'error'}>{MESSAGES[state]}</Alert>
    {(state === 'failed' || state === 'unavailable') &&
      <button type="button" className="btn" onClick={onRetry}>Testar de novo</button>}
  </div>;
}
