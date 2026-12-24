'use client';
import Link from 'next/link';
import RequireAuth from '@/components/RequireAuth';
import table from '@/components/ResponsiveTable.module.css';
import { Empty, ErrorBox, PageHeader, Skeleton } from '@/components/ui';
import { useApi } from '@/lib/hooks';
import { SESSION_STATUS, dateTime, duration, time } from '@/lib/format';
import { BusyOverlay } from '@/components/busy/Busy';

type HistoryEntry = {
  id: string;
  status: string;
  title: string;
  code: string;
  contract_starts_at: string;
  contract_ends_at: string;
  first_connected_at: string | null;
  end_reason: string | null;
  seconds_used: number;
};

const END_REASON: Record<string, string> = {
  time_up: 'tempo encerrado', user_ended: 'encerrada por você', admin: 'encerrada pela operação', failure: 'falha', no_show: 'ausência',
};

function Historico() {
  const { data, error, reload } = useApi<HistoryEntry[]>('/me/sessions-history');
  return (
    <>
      <PageHeader title="Histórico de sessões" subtitle="Consulte o tempo contratado e utilizado nas suas sessões.">
        <Link className="btn" href="/sessoes">Voltar para minhas sessões</Link>
      </PageHeader>
      <ErrorBox error={error} onRetry={reload} />
      <BusyOverlay active={!data && !error} level={2} backOnCancel title="Histórico" message="Buscando suas sessões…" />
      {data?.length ? (
        <div className={`table-wrap card max10 ${table.cards}`}>
          <table className="table" role="table">
            <thead><tr><th>Jogo</th><th>Contratado</th><th>Primeira conexão</th><th>Tempo usado</th><th>Encerramento</th></tr></thead>
            <tbody>
              {data.map((entry) => (
                <tr key={entry.id} role="row">
                  <td role="cell" data-label="Jogo">{entry.title}<div className="small dim">{entry.code}</div></td>
                  <td role="cell" data-label="Contratado">{dateTime(entry.contract_starts_at)} – {time(entry.contract_ends_at)}</td>
                  <td role="cell" data-label="1ª conexão">{dateTime(entry.first_connected_at)}</td>
                  <td role="cell" data-label="Tempo usado">{duration(entry.seconds_used)}</td>
                  <td role="cell" data-label="Encerramento">{entry.end_reason ? END_REASON[entry.end_reason] || entry.end_reason : SESSION_STATUS[entry.status] || entry.status}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : !error && (data ? <Empty>Nenhuma sessão jogada.<div style={{ marginTop: 14 }}><Link className="btn primary" href="/jogos">Ver jogos</Link></div></Empty> : <Skeleton h={100} />)}
    </>
  );
}

export default function Page() {
  return <RequireAuth><Historico /></RequireAuth>;
}
