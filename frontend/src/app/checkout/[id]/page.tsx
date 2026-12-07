'use client';
import Link from 'next/link';
import NotFoundView from '@/components/NotFoundView';
import { useParams, useRouter } from 'next/navigation';
import { useState } from 'react';
import { CreditCard, QrCode } from 'lucide-react';
import RequireAuth from '@/components/RequireAuth';
import PolicyConsent from '@/components/PolicyConsent';
import NetworkTest, { type NetworkTestResult, type NetworkTestStatus } from '@/components/NetworkTest';
import StatusPanel from '@/components/StatusPanel';
import { useConfirm } from '@/components/admin/common';
import { Alert, ErrorBox, PageHeader, Skeleton } from '@/components/ui';
import { ApiError, post } from '@/lib/api';
import { useApi, useServerClock } from '@/lib/hooks';
import { dateTime, duration, moneyWithCents, RESERVATION_STATUS } from '@/lib/format';
import type { Reservation } from '@/lib/types';
import { useFeatures } from '@/lib/features';
import styles from './checkout.module.css';

function Checkout() {
  const { id } = useParams<{ id: string }>();
  const router = useRouter();
  const { data: r, error, reload } = useApi<Reservation & {
    connection_policy?: { title: string; body: string; version: string } | null;
  }>(`/reservations/${id}`, 5000);
  const now = useServerClock(r?.server_time);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState('');
  const [netStatus, setNetStatus] = useState<NetworkTestStatus>('idle');
  const [netResult, setNetResult] = useState<NetworkTestResult | null>(null);
  const [consentMethod, setConsentMethod] = useState<'pix' | 'card' | null>(null);
  const [sure, confirmation] = useConfirm();
  // Cartão só com o parâmetro ligado (Parâmetros → Pagamento com cartão); por padrão apenas Pix.
  const cardEnabled = useFeatures()?.card_payments_enabled === true;
  if (error && 'status' in error && error.status === 404) return <NotFoundView />;
  if (error) return <ErrorBox error={error} onRetry={reload} />;
  if (!r) return <Skeleton h={300} />;
  const left = r.hold_expires_at ? (new Date(r.hold_expires_at).getTime() - now()) / 1000 : 0;
  const waiting = r.status === 'pending_payment' && left > 0;
  const expired = r.status === 'expired' || (r.status === 'pending_payment' && left <= 0);
  const refused = waiting && r.payment?.status === 'rejected';
  async function pay(method: 'pix' | 'card', consentVersion?: string) {
    if (r?.connection_policy && !consentVersion) {
      setConsentMethod(method);
      return;
    }
    if (netStatus === 'poor') {
      const proceed = await sure({
        title: 'Conexão abaixo do recomendado',
        confirm: 'Continuar mesmo assim',
        compact: true,
        message: 'Você pode jogar mesmo assim, mas a velocidade de download ficou abaixo do recomendado — a qualidade pode ser afetada, com travamentos ou atraso nos comandos. Para melhorar a conexão, use cabo de rede ou Wi-Fi 5 GHz perto do roteador e feche outros downloads. Deseja continuar com o pagamento mesmo assim?',
      });
      if (!proceed) return;
    }
    setBusy(true); setErr('');
    try {
      const res = await post<{ checkout_url?: string; free?: boolean; simulated?: boolean }>(`/reservations/${id}/checkout`, {
        method, ...(consentVersion ? { connection_consent: {
          accepted: true, version: consentVersion,
          connection_test: netResult ? {
            status: netResult.status, download_mbps: netResult.mbps,
            rtt_ms: netResult.rttMs, jitter_ms: netResult.jitterMs, source: 'checkout',
          } : netStatus === 'running' ? { status: 'inconclusive', source: 'checkout' } : null,
        } } : {}),
      });
      if (res.free) return router.push(`/sessoes/${id}`);
      if (res.checkout_url?.startsWith('/')) router.push(res.checkout_url);
      else if (res.checkout_url) window.location.href = res.checkout_url;   // Mercado Pago (Checkout Pro)
    } catch (e) { setErr(e instanceof ApiError ? e.message : 'Erro ao iniciar pagamento.'); reload(); }
    finally { setBusy(false); }
  }
  async function cancel() {
    const confirmed = await sure({
      title: 'Cancelar a reserva provisória?', confirm: 'Cancelar reserva', danger: true, compact: true,
      message: <>O horário de <b>{r!.game.title}</b> será liberado para outros jogadores. Se você já fez o Pix, volte e aguarde a confirmação.</>,
    });
    if (!confirmed) return;
    setBusy(true); setErr('');
    try {
      await post(`/reservations/${id}/cancel`, { reason: 'Desistiu no checkout' });
      router.push('/jogos');
    } catch (e) { setErr(e instanceof ApiError ? e.message : 'Não foi possível cancelar a reserva. Tente novamente.'); reload(); }
    finally { setBusy(false); }
  }
  return (
    <div className="stack" style={{ maxWidth: 760 }}>
      <PageHeader title="Pagamento" subtitle={`Reserva ${r.code}`} />
      {waiting ? (
        <StatusPanel kind="warn" title="Reserva provisória: conclua o pagamento">
          <p>Tempo para pagar <strong className={styles.clock}>{duration(left)}</strong></p>
          <p className="small muted">Depois disso, o horário é liberado.</p>
          {refused && <p><b>O último pagamento foi recusado.</b> Você pode tentar novamente.</p>}
        </StatusPanel>
      ) : expired ? (
        <StatusPanel kind="error" title="A reserva provisória expirou" actions={<Link className="btn primary" href={`/jogos/${r.game.slug}`}>Fazer nova reserva</Link>}>
          <p>O prazo para pagar terminou e o horário foi liberado.</p>
        </StatusPanel>
      ) : (
        <StatusPanel kind={r.status === 'confirmed' ? 'ok' : 'warn'} title={`Reserva ${(RESERVATION_STATUS[r.status] || r.status).toLowerCase()}`}
          actions={r.status === 'confirmed' ? <Link className="btn primary" href={`/sessoes/${id}`}>Abrir sala de espera</Link> : <Link className="btn" href="/sessoes">Ver minhas sessões</Link>} />
      )}
      <section className="card">
        <dl className="kv">
          <dt>Jogo</dt><dd>{r.game.title}</dd>
          <dt>Console</dt><dd>{r.console_name}</dd>
          <dt>Tempo</dt><dd>{r.minutes} {r.minutes === 1 ? 'minuto' : 'minutos'}</dd>
          <dt>{r.mode === 'queue' ? 'Início estimado' : 'Início reservado'}</dt><dd>{dateTime(r.starts_at)}</dd>
          <dt>Término</dt><dd>{dateTime(r.ends_at)} (horário de Brasília)</dd>
          <dt>Preço</dt><dd>{moneyWithCents(r.price_cents)}</dd>
          {r.discount_cents > 0 && <><dt>Desconto</dt><dd>− {moneyWithCents(r.discount_cents)}</dd></>}
        </dl>
        {r.mode === 'queue' && <p className="small muted">O início é estimado: pode ser antecipado se a fila andar, nunca atrasado após a confirmação. O tempo conta a partir do início reservado.</p>}
        <div className="spread checkout-total"><span>{waiting ? 'Total a pagar' : 'Total'}</span><strong style={{ fontSize: 24 }}>{moneyWithCents(r.total_cents)}</strong></div>
      </section>
      <section className="card stack">
        <h2 style={{ margin: 0, fontSize: 17 }}>Teste de conexão</h2>
        <NetworkTest autoRun reservationId={r.id} source="checkout" onStatusChange={(status, result) => {
          setNetStatus(status); setNetResult(result ?? null);
        }} />
      </section>
      {err && <Alert kind="error">{err}</Alert>}
      {waiting && (
        <div className={styles.pay}>
          <button className="btn primary" disabled={busy} onClick={() => void pay('pix')}><QrCode aria-hidden />Pagar com Pix</button>
          {cardEnabled && <button className="btn" disabled={busy} onClick={() => void pay('card')}><CreditCard aria-hidden />Pagar com cartão</button>}
        </div>
      )}
      {waiting && <button type="button" className={styles.cancel} disabled={busy} onClick={() => void cancel()}>Cancelar reserva provisória</button>}
      <p className="small dim">O pagamento é feito pelo Mercado Pago. A timedefora não guarda os dados do seu cartão. Fechar esta página não cancela um pagamento em andamento.</p>
      {confirmation}
      {consentMethod && r.connection_policy && <PolicyConsent key={r.connection_policy.version}
        checkout policy={r.connection_policy} action="Aceitar e continuar o pagamento"
        onClose={() => setConsentMethod(null)} onConfirm={() => {
          const method = consentMethod;
          setConsentMethod(null);
          void pay(method, r.connection_policy!.version);
        }} />}
    </div>
  );
}
export default function Page() { return <RequireAuth><Checkout /></RequireAuth>; }
