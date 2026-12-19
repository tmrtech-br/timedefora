'use client';
import { useParams, useRouter } from 'next/navigation';
import { useRef, useState } from 'react';
import { Activity, CalendarClock, Check, Coins, Copy, CreditCard, FlaskConical, Info, Zap } from 'lucide-react';
import QrCode from '@/components/QrCode';
import { WhatsAppIcon } from '@/components/ShareStream';
import RequireAuth from '@/components/RequireAuth';
import { toast } from '@/components/Toaster';
import { Alert, ErrorBox, PageHeader, Skeleton, StatusPill } from '@/components/ui';
import { ApiError, post } from '@/lib/api';
import { useApi } from '@/lib/hooks';
import { moneyWithCents, PAYMENT_STATUS } from '@/lib/format';
import styles from './simulado.module.css';

type Pay = { id: string; status: string; method: string; amount_cents: number; reservation_id: string; code: string; title: string; simulated: boolean };

/** Código "copia e cola" de exemplo: formato parecido com o Pix, mas inválido de propósito e marcado como SIMULADO. */
function simulatedPixCode(p: Pay) {
  return `00020126SIMULADO-NAO-PAGAVEL0014BR.GOV.BCB.PIX5204000053039865802BR5909TIMEDEFORA6009SAO PAULO62${p.code}6304SIM0`;
}

function Sim() {
  const { paymentId } = useParams<{ paymentId: string }>();
  const router = useRouter();
  const { data, error, reload } = useApi<Pay>(`/payments/${paymentId}`);
  const [err, setErr] = useState('');
  const [copied, setCopied] = useState(false);
  const [processing, setProcessing] = useState(false);
  const processingRef = useRef(false);
  if (error) return <ErrorBox error={error} />;
  if (!data) return <Skeleton h={200} />;
  const pix = data.method === 'pix';
  const code = simulatedPixCode(data);
  async function notify(outcome: 'approved' | 'rejected') {
    if (processingRef.current) return;
    processingRef.current = true;
    setProcessing(true);
    setErr('');
    try { await post(`/payments/simulated/${paymentId}/notify`, { outcome }); router.push(`/checkout/retorno?reserva=${data!.reservation_id}`); }
    catch (e) { setErr(e instanceof ApiError ? e.message : 'Erro'); processingRef.current = false; setProcessing(false); reload(); }
  }
  async function copy() {
    try {
      await navigator.clipboard.writeText(code);
      setCopied(true); toast('ok', 'Chave Pix copiada.');
      window.setTimeout(() => setCopied(false), 2500);
    } catch { toast('error', 'Não foi possível copiar. Selecione o texto da chave e copie manualmente.'); }
  }
  const whatsappText = [
    '🎮 *Time de Fora* — pagamento da reserva',
    '',
    `*Jogo:* ${data.title}`,
    `*Reserva:* ${data.code}`,
    `*Valor:* ${moneyWithCents(data.amount_cents)}`,
    '',
    '*Pix copia e cola:*',
    code,
    '',
    '_Pagamento SIMULADO: este código não é pagável._',
  ].join('\n');
  return (
    <div className="stack" style={{ maxWidth: 980 }}>
      <PageHeader title="Pagamento SIMULADO" subtitle="Ambiente de desenvolvimento — nenhuma cobrança real." />
      <Alert kind="warn">Esta tela substitui o Mercado Pago apenas em desenvolvimento. O resultado é enviado ao backend pelo mesmo fluxo de webhook (registro idempotente e máquina de estados).</Alert>
      <div className={styles.layout}>
        <section className={`card ${styles.panel}`} aria-labelledby="sim-resumo">
          <span className="legal-eyebrow">Resumo</span>
          <h2 id="sim-resumo" style={{ margin: 0, fontSize: 20 }}>{data.title}</h2>
          <dl className={`kv ${styles.summary}`} aria-live="polite">
            <dt><CalendarClock size={18} aria-hidden />Reserva</dt><dd>{data.code}</dd>
            <dt>{pix ? <Zap size={18} aria-hidden /> : <CreditCard size={18} aria-hidden />}Meio</dt><dd>{pix ? 'Pix' : 'Cartão'}</dd>
            <dt><Activity size={18} aria-hidden />Status</dt><dd><StatusPill status={data.status} map={PAYMENT_STATUS} /></dd>
            <dt><Coins size={18} aria-hidden />Valor</dt><dd><strong className={styles.amount}>{moneyWithCents(data.amount_cents)}</strong></dd>
          </dl>
          {err && <Alert kind="error">{err}</Alert>}
          {processing && <p role="status" className="small muted">Processando pagamento…</p>}
          <div className="row"><button className="btn primary" onClick={() => notify('approved')} disabled={processing || data.status === 'approved'}>Simular pagamento aprovado</button>
            <button className="btn danger" onClick={() => notify('rejected')} disabled={processing || data.status === 'approved'}>Simular recusa</button></div>
        </section>
        {pix && (
          <section className={`card ${styles.panel} ${styles.pix}`} aria-labelledby="sim-pix">
            <span className={styles.badge}><FlaskConical size={13} aria-hidden />Código de exemplo · simulado</span>
            <h2 id="sim-pix" className={styles.pixTitle}><Zap size={28} aria-hidden />Pague com Pix</h2>
            <p className={`small dim ${styles.guidance}`}>Escaneie o QR Code abaixo ou copie o código Pix</p>
            <div className={styles.qrSurface}><QrCode value={code} size={220} label="QR code do Pix simulado" /></div>
            <div className={styles.key}>
              <label className="small muted" htmlFor="sim-chave"><Copy size={16} aria-hidden />Pix copia e cola</label>
              <textarea id="sim-chave" className="input" readOnly value={code} onFocus={(e) => e.currentTarget.select()} />
            </div>
            <div className={styles.actions}>
              <button type="button" className="btn primary" onClick={() => void copy()}>{copied ? <Check size={16} aria-hidden /> : <Copy size={16} aria-hidden />}{copied ? 'Copiado' : 'Copiar'}</button>
              <a className={`btn ${styles.whatsapp}`} href={`https://wa.me/?text=${encodeURIComponent(whatsappText)}`} target="_blank" rel="noopener noreferrer"
                aria-label="Enviar chave pelo WhatsApp" title="Enviar chave pelo WhatsApp">{WhatsAppIcon}</a>
            </div>
            <p className={`small dim ${styles.notice}`}><Info size={18} aria-hidden />Este código não é pagável. Use os botões ao lado para simular o resultado.</p>
          </section>
        )}
      </div>
    </div>
  );
}
export default function Page() { return <RequireAuth><Sim /></RequireAuth>; }
