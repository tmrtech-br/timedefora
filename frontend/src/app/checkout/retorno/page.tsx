'use client';
import Link from 'next/link';
import { useSearchParams } from 'next/navigation';
import { Suspense } from 'react';
import RequireAuth from '@/components/RequireAuth';
import StatusPanel from '@/components/StatusPanel';
import { Alert, ErrorBox, Loading, PageHeader } from '@/components/ui';
import { useApi, useServerClock } from '@/lib/hooks';
import { dateTime, duration, RESERVATION_STATUS } from '@/lib/format';
import type { Reservation } from '@/lib/types';

function Retorno() {
  const id = useSearchParams().get('reserva');
  const { data: r, error, reload } = useApi<Reservation>(id ? `/reservations/${id}` : null, 3000);   // aguarda confirmação do servidor
  const now = useServerClock(r?.server_time);
  if (!id) return <Alert kind="error">Reserva não informada.</Alert>;
  if (!r) return error ? <ErrorBox error={error} onRetry={reload} /> : <Loading label="Consultando seu pagamento…" />;
  return (
    <div className="stack" style={{ maxWidth: 640 }}>
      <PageHeader title="Seu pagamento" subtitle={`Reserva ${r.code} · ${r.game.title}`} />
      <Situacao r={r} left={r.hold_expires_at ? (new Date(r.hold_expires_at).getTime() - now()) / 1000 : 0} />
    </div>
  );
}

function Situacao({ r, left }: { r: Reservation; left: number }) {
  const sessions = <Link className="btn" href="/sessoes">Ver minhas sessões</Link>;
  const again = <><Link className="btn primary" href={`/jogos/${r.game.slug}`}>Fazer nova reserva</Link>{sessions}</>;
  if (r.status === 'confirmed' || r.status === 'active') return (
    <StatusPanel kind="ok" title="Pagamento confirmado!"
      actions={<><Link className="btn primary" href={`/sessoes/${r.id}`}>Sala de espera</Link><Link className="btn" href="/minhas-filas">Minhas filas</Link></>}>
      <p>{r.mode === 'queue' ? 'Início estimado' : 'Início'}: <b>{dateTime(r.starts_at)}</b>. Avisaremos 5 minutos antes.</p>
    </StatusPanel>
  );
  if (r.status !== 'pending_payment') return (
    <StatusPanel kind="warn" title={`Reserva ${(RESERVATION_STATUS[r.status] || r.status).toLowerCase()}`} actions={again}>
      {r.resolution_notes && <p>{r.resolution_notes}</p>}
    </StatusPanel>
  );
  if (left <= 0) return (
    <StatusPanel kind="warn" title="O prazo para pagar terminou" actions={<>{again}<Link className="btn" href="/suporte">Falar com o suporte</Link></>}>
      <p>O horário foi liberado. Se o valor saiu da sua conta, fale com o suporte.</p>
    </StatusPanel>
  );
  const payment = r.payment?.status ?? '';
  const retry = <><Link className="btn primary" href={`/checkout/${r.id}`}>Tentar novamente</Link>{sessions}</>;
  if (['rejected', 'cancelled', 'expired'].includes(payment)) return (
    <StatusPanel kind="error" title={payment === 'rejected' ? 'Pagamento recusado' : 'O pagamento não foi concluído'} actions={retry}>
      <p>Sua reserva continua guardada por <b>{duration(left)}</b>.</p>
    </StatusPanel>
  );
  return (
    <StatusPanel kind="info" title="Estamos confirmando seu pagamento" actions={<><Link className="btn" href={`/checkout/${r.id}`}>Voltar ao pagamento</Link>{sessions}</>}>
      <p>Esta página atualiza sozinha. Fechar a página não cancela o pagamento.</p>
    </StatusPanel>
  );
}
export default function Page() { return <RequireAuth><Suspense><Retorno /></Suspense></RequireAuth>; }
