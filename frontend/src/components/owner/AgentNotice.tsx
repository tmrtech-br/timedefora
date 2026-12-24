'use client';
import { useState } from 'react';
import { Alert, Field } from '@/components/ui';
import { patch } from '@/lib/api';
import { useApi } from '@/lib/hooks';
import { useAction } from '@/components/admin/common';
import { AGENT_PENDING_MESSAGE, type AgentState } from './step2';
import { BusyButton } from '@/components/busy/Busy';

/** Situação do agente do console, sem barrar o cadastro: aviso quando a equipe ainda não liberou, escolha quando há vários. */
export default function AgentNotice({ consoleId, state, locked, onChanged }: {
  consoleId: string; state?: AgentState | null; locked?: boolean; onChanged: () => void;
}) {
  const agents = useApi<{ id: string; name: string; location?: string }[]>(state === 'choice_required' ? '/owner/agents' : null);
  const [agent, setAgent] = useState('');
  const { busy, msg, run } = useAction();
  if (!state || state === 'assigned') return null;
  if (state === 'pending_team') return <Alert kind="warn" dismissible={false} inline>{AGENT_PENDING_MESSAGE}</Alert>;
  if (state === 'auto_available') return <p className="small muted" role="status" style={{ margin: 0 }}>
    Há um agente liberado: ele será associado ao console automaticamente quando você vincular o PlayStation App.</p>;
  return <div className="stack" style={{ gap: 8 }}>
    {msg}
    <Field label="Agente do console" help="Computador da rede que controla o console.">
      <select value={agent} disabled={busy || locked} onChange={(e) => setAgent(e.target.value)}>
        <option value="">Selecione</option>
        {agents.data?.map((a) => <option key={a.id} value={a.id}>{a.name}{a.location ? ` · ${a.location}` : ''}</option>)}
      </select></Field>
    <div><BusyButton shared busy={busy} busyLabel="Salvando…" type="button" className="btn sm primary" disabled={!agent || busy || locked}
      onClick={() => void run(async () => { await patch(`/owner/consoles/${consoleId}`, { agent_id: agent }); onChanged(); }, 'Agente escolhido.')}>Usar este agente</BusyButton></div>
  </div>;
}
