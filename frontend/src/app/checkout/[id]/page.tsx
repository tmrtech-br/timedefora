'use client';
import Link from 'next/link';
import NotFoundView from '@/components/NotFoundView';
import { useParams, useRouter } from 'next/navigation';
import { useState } from 'react';
import { Activity, CalendarCheck2, CalendarClock, Clock3, CreditCard, Gamepad2, QrCode, Tag, Timer } from 'lucide-react';
import RequireAuth from '@/components/RequireAuth';
import { policySections } from '@/components/PolicyPage';
import NetworkTest, { type NetworkTestResult, type NetworkTestStatus } from '@/components/NetworkTest';
import StatusPanel from '@/components/StatusPanel';
import { DirectTestNotice, useDirectTest } from '@/components/DirectTest';
import { useConfirm } from '@/components/admin/common';
import { BusyButton, BusyOverlay } from '@/components/busy/Busy';
import { Alert, ErrorBox, ModalShell, Skeleton } from '@/components/ui';
import { ApiError, post } from '@/lib/api';
import { useApi, useServerClock } from '@/lib/hooks';
import { dateTime, duration, moneyWithCents, RESERVATION_STATUS } from '@/lib/format';
import type { Reservation } from '@/lib/types';
import { useFeatures } from '@/lib/features';
import styles from './checkout.module.css';

/** Textos por quem cobra. Sem a informação (API anterior), nenhum intermediador é nomeado. */
const PROVIDERS = {
  mercadopago: {
    seal: 'Processado por Mercado Pago', logo: '/assets/mercado-pago.svg', page: 'o Mercado Pago',
    note: (cardEnabled: boolean) => `O pagamento ${cardEnabled ? 'é processado' : 'por Pix é processado'} pelo Mercado Pago.${cardEnabled ? ' A timedefora não guarda os dados do seu cartão.' : ''}`,
  },
  stripe: {
    seal: 'Processado por Stripe (ambiente de teste)', logo: null, page: 'o Stripe',
    note: () => 'O pagamento por Pix é processado pelo Stripe, em ambiente de teste: nenhuma cobrança real é feita.',
  },
  simulated: {
    seal: 'Pagamento simulado', logo: null, page: null,
    note: () => 'Pagamento simulado: nenhuma cobrança real é feita.',
  },
};

/** Minuta em janela própria; o aceite continua sendo o clique em pagar. */
function ConnectionTerms({ policy, onClose }: { policy: { title: string; body: string }; onClose: () => void }) {
  const { intro, sections } = policySections(policy.body);
  return (
    <ModalShell title={policy.title} onClose={onClose} allowEscape compact showCloseButton={false}>
      <div className={styles.terms} tabIndex={0} role="region" aria-label={policy.title}>
        {intro.map((p, i) => <p key={i}>{p}</p>)}
        {sections.map((s) => <section key={s.title}>
          <h3>{s.title}</h3>
          {s.paragraphs.map((p, i) => <p key={i}>{p}</p>)}
        </section>)}
      </div>
      <button type="button" className={`btn primary ${styles.termsClose}`} onClick={onClose}>Entendi!</button>
    </ModalShell>
  );
}

function Checkout() {
  const { id } = useParams<{ id: string }>();
  const router = useRouter();
  const { data: r, error, reload } = useApi<Reservation & {
    connection_policy?: { title: string; body: string; version: string } | null;
    checkout_provider?: { name: keyof typeof PROVIDERS; environment: 'live' | 'test' } | null;
  }>(`/reservations/${id}`, 5000);
  const now = useServerClock(r?.server_time);
  const [busy, setBusy] = useState(false);
  const [cancelling, setCancelling] = useState(false);
  const [paying, setPaying] = useState<'pix' | 'card' | null>(null);
  const [err, setErr] = useState('');
  const [netStatus, setNetStatus] = useState<NetworkTestStatus>('idle');
  const [netResult, setNetResult] = useState<NetworkTestResult | null>(null);
  // Só apresentação: abrir/fechar a janela não mexe no status nem no resultado do teste.
  const [netOpen, setNetOpen] = useState(false);
  const [termsOpen, setTermsOpen] = useState(false);
  const [sure, confirmation] = useConfirm();
  // Cartão só com o parâmetro ligado (Parâmetros → Pagamento com cartão); por padrão apenas Pix.
  const features = useFeatures();
  const direct = useDirectTest(id, r?.status === 'pending_payment');
  const cardEnabled = features?.card_payments_enabled === true;
  if (error && 'status' in error && error.status === 404) return <NotFoundView />;
  // Card 500 (E1): tela de erro só sem dados; com dados, mantém tudo e avisa em linha.
  if (error && !r) return <ErrorBox error={error} onRetry={reload} />;
  if (!r) return <Skeleton h={300} />;
  const left = r.hold_expires_at ? (new Date(r.hold_expires_at).getTime() - now()) / 1000 : 0;
  const waiting = r.status === 'pending_payment' && left > 0;
  const expired = r.status === 'expired' || (r.status === 'pending_payment' && left <= 0);
  const refused = waiting && r.payment?.status === 'rejected';
  const provider = r.checkout_provider ? PROVIDERS[r.checkout_provider.name] : undefined;
  const paymentPage = provider ? provider.page : 'a página de pagamento';
  const maxRtt = features?.max_rtt_ms ?? 100;
  const maxJitter = features?.max_jitter_ms ?? 30;
  const slow = netStatus === 'good' && ((netResult?.rttMs ?? 0) > maxRtt || (netResult?.jitterMs ?? 0) > maxJitter);
  async function pay(method: 'pix' | 'card') {
    // Só um resultado ruim pede confirmação; teste inconclusivo ou em andamento não atrasa o pagamento.
    if (netStatus === 'poor' || slow) {
      const proceed = await sure({
        title: 'Conexão abaixo do recomendado',
        confirm: 'Continuar mesmo assim',
        compact: true,
        message: `Você pode jogar mesmo assim, mas ${slow ? 'o tempo de resposta ou a variação ficou acima' : 'a velocidade de download ficou abaixo'} do recomendado — a qualidade pode ser afetada, com travamentos ou atraso nos comandos. Para melhorar a conexão, use cabo de rede ou Wi-Fi 5 GHz perto do roteador e feche outros downloads. Deseja continuar com o pagamento mesmo assim?`,
      });
      if (!proceed) return;
    }
    const consentVersion = r?.connection_policy?.version;   // clicar em pagar é o aceite
    setBusy(true); setPaying(method); setErr('');
    try {
      const res = await post<{ checkout_url?: string; free?: boolean; simulated?: boolean }>(`/reservations/${id}/checkout`, {
        method, ...(direct.proof.current ? { direct_proof: direct.proof.current } : {}),
        ...(consentVersion ? { connection_consent: {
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
    } catch (e) {
      // O teto pode ter ficado curto (ou o comprovante vencido) depois que a tela abriu.
      if (e instanceof ApiError && e.code === 'direct_connection_required') void direct.run();
      setErr(e instanceof ApiError ? e.message : 'Erro ao iniciar pagamento.'); reload();
    }
    finally { setBusy(false); setPaying(null); }
  }
  async function cancel() {
    const confirmed = await sure({
      title: 'Cancelar a reserva provisória?', confirm: 'Cancelar reserva', danger: true, compact: true, noClose: true,
      message: <>O horário de <b>{r!.game.title}</b> será liberado para outros jogadores. Se você já fez o Pix, volte e aguarde a confirmação.</>,
    });
    if (!confirmed) return;
    setBusy(true); setCancelling(true); setErr('');
    try {
      await post(`/reservations/${id}/cancel`, { reason: 'Desistiu no checkout' });
      router.push('/jogos');
    } catch (e) { setErr(e instanceof ApiError ? e.message : 'Não foi possível cancelar a reserva. Tente novamente.'); reload(); }
    finally { setBusy(false); setCancelling(false); }
  }
  // O teste roda sozinho ao abrir o checkout: fica montado na janela fechada, sem repetir a medição ao reabrir.
  const testWindow = (
    <ModalShell title="Teste de conexão" open={netOpen} onClose={() => setNetOpen(false)} allowEscape compact>
      <NetworkTest autoRun reservationId={r.id} source="checkout" variant="showcase" onStatusChange={(status, result) => {
        setNetStatus(status); setNetResult(result ?? null);
      }} />
    </ModalShell>
  );
  return (
    <div className="stack" style={{ maxWidth: 1040 }}>
      <div className={styles.head}><h1>Pagamento</h1><span className={styles.code}>Reserva {r.code}</span></div>
      {error && <Alert inline kind="warn">Reconectando… os dados podem estar desatualizados.</Alert>}
      <div className={styles.layout}>
        <div className={styles.col}>
          <section className={`card ${styles.summary}`} aria-labelledby="checkout-resumo">
            <span className={`legal-eyebrow ${styles.eyebrow}`}>Resumo da reserva</span>
            <div className={styles.game}>
              <div className={styles.cover} style={r.game.cover_url ? { backgroundImage: `url(${r.game.cover_url})` } : undefined} aria-hidden />
              <div className={styles.gameInfo}>
                <h2 id="checkout-resumo" className={styles.gameTitle}>{r.game.title}</h2>
                <ul className={styles.chips}>
                  <li><Gamepad2 size={15} aria-hidden />Console: {r.console_name}</li>
                  <li><Clock3 size={15} aria-hidden />Tempo: {r.minutes} {r.minutes === 1 ? 'minuto' : 'minutos'}</li>
                </ul>
              </div>
            </div>
            <dl className={`kv ${styles.details}`} aria-live="polite">
              <dt><CalendarClock size={18} aria-hidden />{r.mode === 'queue' ? 'Início estimado' : 'Início reservado'}</dt><dd>{dateTime(r.starts_at)}</dd>
              <dt><CalendarCheck2 size={18} aria-hidden />Término</dt><dd>{dateTime(r.ends_at)} (horário de Brasília)</dd>
              <dt><Tag size={18} aria-hidden />Preço</dt><dd>{moneyWithCents(r.price_cents)}</dd>
              {r.discount_cents > 0 && <><dt><Tag size={18} aria-hidden />Desconto</dt><dd>− {moneyWithCents(r.discount_cents)}</dd></>}
            </dl>
            {r.mode === 'queue' && <p className="small muted">No modo fila, o início é estimado e pode ser antecipado ou ajustado conforme as sessões anteriores, com aviso por notificação. Caso não possa jogar no novo horário, solicite cancelamento em Sessões ou fale com o Suporte.</p>}
          </section>
          <section className={`card ${styles.net}`} aria-labelledby="checkout-conexao">
            <h2 id="checkout-conexao" className={styles.cardTitle}>Teste de conexão</h2>
            <div className={styles.netActions}>
              <button type="button" className="btn" aria-haspopup="dialog" onClick={() => setNetOpen(true)}>
                <Activity size={17} aria-hidden />Abrir teste de conexão
              </button>
            </div>
          </section>
        </div>
        <section className={`card ${styles.payCard}`} aria-label="Pagamento da reserva">
          {waiting ? (
            <>
              {/* só o nome é anunciado: o contador muda a cada segundo */}
              <p className={styles.hold}><Timer size={18} aria-hidden /><span role="status">Reserva provisória</span>
                <span><span aria-hidden>• </span><strong className={styles.clock}>{duration(left)}</strong> restantes</span></p>
              <p className="small muted">Depois disso, o horário é liberado.{paymentPage && ` Pague o Pix dentro deste prazo, mesmo que ${paymentPage} mostre um prazo maior: pagamento atrasado pode ser devolvido.`}</p>
              {refused && <Alert inline kind="error"><b>O último pagamento foi recusado.</b> Você pode tentar novamente.</Alert>}
            </>
          ) : expired ? (
            <StatusPanel kind="error" title="A reserva provisória expirou" actions={<Link className="btn primary" href={`/jogos/${r.game.slug}`}>Fazer nova reserva</Link>}>
              <p>O prazo para pagar terminou e o horário foi liberado.</p>
            </StatusPanel>
          ) : (
            <StatusPanel kind={r.status === 'confirmed' ? 'ok' : 'warn'} title={`Reserva ${(RESERVATION_STATUS[r.status] || r.status).toLowerCase()}`}
              actions={r.status === 'confirmed' ? <Link className="btn primary" href={`/sessoes/${id}`}>Abrir sala de espera</Link> : <Link className="btn" href="/sessoes">Ver minhas sessões</Link>} />
          )}
          <p className="sr-only" role="status" aria-live="polite" aria-atomic="true">
            {netStatus === 'running' ? 'Testando sua conexão…'
              : netStatus === 'good' ? (slow ? 'Download ok · resposta lenta' : 'Conexão ótima para jogar')
              : netStatus === 'poor' ? 'Download abaixo do recomendado'
              : netStatus === 'inconclusive' ? 'Teste não concluído. Isso não significa internet ruim.' : ''}
          </p>
          <div className={styles.total}><span>{waiting ? 'Total a pagar' : 'Total'}</span><strong className={styles.totalValue}>{moneyWithCents(r.total_cents)}</strong></div>
          {err && <Alert kind="error">{err}</Alert>}
          {waiting && <DirectTestNotice state={direct.state} onRetry={() => void direct.run()} />}
          {waiting && (
            <div className={styles.pay}>
              <button className="btn primary" disabled={busy || direct.blocked} onClick={() => void pay('pix')}><QrCode aria-hidden />Pagar com Pix</button>
              {cardEnabled && <button className="btn" disabled={busy || direct.blocked} onClick={() => void pay('card')}><CreditCard aria-hidden />Pagar com cartão</button>}
            </div>
          )}
          {waiting && (
            <div className={`small muted ${styles.accept}`}>
              <p>
                Ao pagar, você declara ciência {r.connection_policy ? 'dos documentos abaixo:' : 'da política abaixo:'}
              </p>
              <div className={styles.acceptLinks}>
                <Link className="link-purple" href="/politica-cancelamento" target="_blank" rel="noopener noreferrer">Política de cancelamento e reembolso</Link>
                {r.connection_policy && (
                  <button type="button" className={styles.inlineLink} aria-haspopup="dialog" onClick={() => setTermsOpen(true)}>{r.connection_policy.title}</button>
                )}
              </div>
            </div>
          )}
          {waiting && <BusyButton className={`btn danger ${styles.cancel}`} busy={cancelling} busyLabel="Cancelando…" disabled={busy} onClick={() => void cancel()}>Cancelar reserva provisória</BusyButton>}
          {waiting && provider && <span className={styles.provider}>{/* eslint-disable-next-line @next/next/no-img-element */}
            {provider.logo && <img src={provider.logo} alt="" width={22} height={22} />}{provider.seal}</span>}
        </section>
      </div>
      <p className={`small dim ${styles.note}`}>{provider ? `${provider.note(cardEnabled)} ` : ''}Fechar esta página não cancela um pagamento em andamento.</p>
      {testWindow}
      {termsOpen && r.connection_policy && <ConnectionTerms policy={r.connection_policy} onClose={() => setTermsOpen(false)} />}
      {confirmation}
      <BusyOverlay level={3} active={paying !== null} title="Iniciando o pagamento"
        message={paying === 'card' ? 'Abrindo o pagamento com cartão…' : 'Gerando a cobrança Pix…'}
        stalledMessage="O pedido de pagamento continua em andamento. Confira em Minhas sessões antes de pagar de novo." />
    </div>
  );
}
export default function Page() { return <RequireAuth><Checkout /></RequireAuth>; }
