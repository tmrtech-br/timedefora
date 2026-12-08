'use client';
import { useEffect, useState } from 'react';
import { RefreshCw } from 'lucide-react';
import { Alert } from '@/components/ui';
import { post } from '@/lib/api';
import { dateTime } from '@/lib/format';
import { useAction } from '@/components/admin/common';

export type Inventory = {
  result: 'success' | 'empty' | 'unavailable' | 'invalid' | 'incomplete' | string;
  captured_at?: string; expires_at?: string; refresh_after?: string; psn_account_id?: string;
  games: { id: string; title: string }[];
  pending: { code: string; reason: 'unknown' | 'ambiguous' | 'unpublished' | string }[];
};

const REASON: Record<string, string> = {
  unknown: 'sem jogo correspondente no catálogo', ambiguous: 'mais de um jogo possível', unpublished: 'jogo ainda não publicado',
};

/** Texto simples por resultado: vazio, indisponível e inválido nunca liberam o catálogo. */
export function inventoryNotice(inv: Inventory): string | null {
  switch (inv.result) {
    case 'success': return inv.games.length === 0 ? 'Nenhum dos jogos instalados neste PS5 está no catálogo ainda.' : null;
    case 'empty': return 'Nenhum jogo instalado foi encontrado neste PS5.';
    case 'unavailable': return 'Não foi possível consultar os jogos instalados agora. Tente atualizar em instantes.';
    case 'invalid': return 'A resposta do console veio incompleta. Tente atualizar em instantes.';
    case 'incomplete': return 'Vincule a conta PlayStation e selecione o PS5 para listar os jogos instalados.';
    default: return 'Não foi possível confirmar os jogos instalados.';
  }
}

/** Painel "Jogos instalados neste PS5": estado da lista, pendências e botão de atualizar com espera. */
export default function InstalledGames({ inventory, consoleId, onRefreshed }: {
  inventory: Inventory; consoleId: string; onRefreshed: () => Promise<void> | void;
}) {
  const { busy, msg, run } = useAction();
  const [now, setNow] = useState(() => Date.now());
  const after = inventory.refresh_after ? Date.parse(inventory.refresh_after) : 0;
  const wait = Math.max(0, Math.ceil((after - now) / 1000));
  useEffect(() => {
    if (!after || after <= Date.now()) return;
    const timer = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, [after]);
  const notice = inventoryNotice(inventory);
  const canRefresh = Boolean(inventory.psn_account_id);
  return <div className="stack installed-games" style={{ gap: 8 }}>
    <div className="spread"><strong>Jogos instalados neste PS5</strong>
      {canRefresh && <button type="button" className="btn sm" disabled={busy || wait > 0}
        onClick={() => void run(async () => {
          await post(`/owner/psn-accounts/${inventory.psn_account_id}/games/refresh?console_id=${consoleId}`, {});
          await onRefreshed();
        }, 'Lista atualizada.')}><RefreshCw size={14} aria-hidden /> {wait > 0 ? `Atualizar em ${wait}s` : 'Atualizar lista'}</button>}
    </div>
    {msg}
    {inventory.captured_at && <p className="small muted" style={{ margin: 0 }}>Consultado em {dateTime(inventory.captured_at)}. Mostra o que está instalado no console, não prova que a licença é da conta.</p>}
    {notice && <Alert inline kind="info">{notice}</Alert>}
    {inventory.pending.length > 0 && <details className="small muted">
      <summary>{inventory.pending.length} jogo(s) instalado(s) aguardando a equipe</summary>
      <ul style={{ margin: '4px 0 0' }}>{inventory.pending.map((p) => <li key={p.code}>{p.code} — {REASON[p.reason] ?? 'aguardando análise'}</li>)}</ul>
    </details>}
  </div>;
}
