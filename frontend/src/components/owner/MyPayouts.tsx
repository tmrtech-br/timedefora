'use client';
import { DataTable, DropdownActions } from '@/components/admin/common';
import { dateTime, money } from '@/lib/format';
import { useApi } from '@/lib/hooks';

type Payout = { id: string; amount_cents: number; status: string; destination_masked: string | null; paid_at: string | null; proof_url: string | null; owner_share_bps?: number; base_cents?: number; game: string; is_test?: boolean };
const PAYOUT_LABEL: Record<string, string> = { scheduled: 'Agendado', waiting_destination: 'Cadastre sua chave Pix', awaiting_manual: 'Em pagamento',
  processing: 'Enviando', paid: 'Pago', failed: 'Em análise pela equipe', cancelled: 'Cancelado' };
const formatShare = (bps?: number) => bps == null ? '—' : `${(bps / 100).toLocaleString('pt-BR')}%`;

/** Histórico de repasses do proprietário, exibido no fim do Resumo do aluguel. */
export function MyPayouts({ title = 'Meus repasses do aluguel' }: { title?: string } = {}) {
  const payouts = useApi<Payout[]>('/owner/payouts', 60000);
  return <section className="card stack" aria-labelledby="meus-repasses-titulo">
    <h2 id="meus-repasses-titulo" style={{ margin: 0 }}>{title}</h2>
    <DataTable limit={10} rows={payouts.data} error={payouts.error?.message} empty="Nenhum repasse ainda."
      cols={[['Valor', (r) => <>{money(r.amount_cents)}{r.is_test && <> <span className="pill amber">TESTE</span></>}</>], ['Percentual', (r) => formatShare(r.owner_share_bps)], ['Sessão', (r) => r.game], ['Destino', (r) => r.destination_masked ?? '—'],
        ['Situação', (r) => PAYOUT_LABEL[r.status] ?? r.status], ['Pago em', (r) => (r.paid_at ? dateTime(r.paid_at) : '—')],
        // Comprovante de teste é fictício: não há o que abrir.
        ['', (r) => (r.is_test ? <span className="small muted">Sem comprovante (teste)</span> : r.proof_url ? <DropdownActions label={`Ações do repasse de ${r.game}`} actions={[{ id: 'proof', label: 'Comprovante', href: r.proof_url, target: '_blank', rel: 'noopener noreferrer' }]} /> : null)]]} />
  </section>;
}
