'use client';
import Link from 'next/link';
import { useParams, useRouter } from 'next/navigation';
import { useState } from 'react';
import { CreditCard, QrCode, Wifi } from 'lucide-react';
import RequireAuth from '@/components/RequireAuth';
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
  const { data: r, error, reload } = useApi<Reservation>(`/reservations/${id}`, 5000);
  const now = useServerClock(r?.server_time);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState('');
  const [connectionAccepted, setConnectionAccepted] = useState(false);
  const [sure, confirmation] = useConfirm();
  const features = useFeatures();
  // Cartão só com o parâmetro ligado (Parâmetros → Pagamento com cartão); por padrão apenas Pix.
  const cardEnabled = features?.card_payments_enabled === true;
  const minMbps = features?.min_download_mbps ?? 50;
  if (error) return <ErrorBox error={error} onRetry={reload} />;
  if (!r) return <Skeleton h={300} />;
  const left = r.hold_expires_at ? (new Date(r.hold_expires_at).getTime() - now()) / 1000 : 0;
  const waiting = r.status === 'pending_payment' && left > 0;
  const expired = r.status === 'expired' || (r.status === 'pending_payment' && left <= 0);
  const refused = waiting && r.payment?.status === 'rejected';
  async function pay(method: 'pix' | 'card') {
    if (!connectionAccepted) {
      setErr('Confirme a ciência dos requisitos mínimos de conexão para prosseguir com o pagamento.');
      return;
    }
    setBusy(true); setErr('');
    try {
      const res = await post<{ checkout_url?: string; free?: boolean; simulated?: boolean }>(`/reservations/${id}/checkout`, { method, accept_policy: connectionAccepted });
      if (res.free) return router.push(`/sessoes/${id}`);
      if (res.checkout_url?.startsWith('/')) router.push(res.checkout_url);
      else if (res.checkout_url) window.location.href = res.checkout_url;   // Mercado Pago (Checkout Pro)
    } catch (e) { setErr(e instanceof ApiError ? e.message : 'Erro ao iniciar pagamento.'); }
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
          <dt>Tempo</dt><dd>{r.minutes} minutos</dd>
          <dt>{r.mode === 'queue' ? 'Início estimado' : 'Início reservado'}</dt><dd>{dateTime(r.starts_at)}</dd>
          <dt>Término</dt><dd>{dateTime(r.ends_at)} (horário de Brasília)</dd>
          <dt>Preço</dt><dd>{moneyWithCents(r.price_cents)}</dd>
          {r.discount_cents > 0 && <><dt>Desconto</dt><dd>− {moneyWithCents(r.discount_cents)}</dd></>}
        </dl>
        {r.mode === 'queue' && <p className="small muted">O início é estimado: pode ser antecipado se a fila andar, nunca atrasado após a confirmação. O tempo conta a partir do início reservado.</p>}
        <div className="spread checkout-total"><span>{waiting ? 'Total a pagar' : 'Total'}</span><strong style={{ fontSize: 24 }}>{moneyWithCents(r.total_cents)}</strong></div>
      </section>
      {waiting && (
        <section className={`card ${styles.connectionCard}`} aria-labelledby="t-conexao">
          <div className={styles.connectionHead}>
            <Wifi size={18} aria-hidden />
            <h2 id="t-conexao">Requisitos mínimos de conexão</h2>
          </div>
          <p className="small">
            Para jogar com qualidade, recomenda-se internet estável com velocidade mínima de download de{' '}
            <strong>{minMbps} Mbps</strong>. Abaixo desse mínimo, podem ocorrer travamentos ou perda de qualidade.
          </p>
          <p className="small muted">
            O sistema não bloqueia o pagamento por causa da conexão: quem continua fica ciente dos requisitos e de que não há reembolso pelo período afetado somente quando ficar comprovado que a falha foi exclusivamente da sua conexão ou equipamento; em caso de dúvida, há análise humana. Seus direitos pelo CDC são preservados.{' '}
            <Link className="link-purple" href="/politica-cancelamento" target="_blank">Ver política completa</Link>.
          </p>
          <label className={styles.consentCheck}>
            <input
              type="checkbox"
              checked={connectionAccepted}
              onChange={(e) => {
                setConnectionAccepted(e.target.checked);
                if (e.target.checked && err) setErr('');
              }}
            />
            <span>
              Li os requisitos mínimos de conexão ({minMbps} Mbps de download) e estou ciente para prosseguir com o pagamento.
            </span>
          </label>
          {!connectionAccepted && <p className="small muted">Marque a caixa acima para liberar o pagamento.</p>}
        </section>
      )}
      {err && <Alert kind="error">{err}</Alert>}
      {waiting && (
        <div className={styles.pay}>
          <button className="btn primary" disabled={busy || !connectionAccepted} onClick={() => void pay('pix')}><QrCode aria-hidden />Pagar com Pix</button>
          {cardEnabled && <button className="btn" disabled={busy || !connectionAccepted} onClick={() => void pay('card')}><CreditCard aria-hidden />Pagar com cartão</button>}
        </div>
      )}
      {waiting && <button type="button" className={styles.cancel} disabled={busy} onClick={() => void cancel()}>Cancelar reserva provisória</button>}
      <p className="small dim">O pagamento é feito pelo Mercado Pago. A timedefora não guarda os dados do seu cartão. Fechar esta página não cancela um pagamento em andamento.</p>
      {confirmation}
    </div>
  );
}
export default function Page() { return <RequireAuth><Checkout /></RequireAuth>; }
