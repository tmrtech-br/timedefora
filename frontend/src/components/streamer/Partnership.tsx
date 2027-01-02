'use client';

import Link from 'next/link';
import { useRef, useState } from 'react';
import {
  Calendar, CalendarClock, CalendarX, CircleAlert, CircleCheck, CirclePause, CircleX, Coins, LogOut, Mail,
  MessageSquare, Monitor, Percent, Send, Tag, UserRound,
} from 'lucide-react';
import DataRows from '@/components/DataRows';
import { Alert, ModalShell } from '@/components/ui';
import { post, type ApiError } from '@/lib/api';
import { useApi } from '@/lib/hooks';
import { PAUSE_WARNING_DAYS, partnershipDay, partnershipView } from '@/lib/partnership.mjs';
import styles from './Partnership.module.css';

export type PartnershipData = {
  state: string;
  notices_enabled: boolean;
  coupon_paused: boolean;
  can_request_exit: boolean;
  can_cancel_exit: boolean;
  exit_origin: 'streamer' | 'platform' | null;
  exit_requested_at: string | null;
  exit_preview_date: string | null;
  effective_date: string | null;
  paused_at: string | null;
  pause_until: string | null;
  portal_notice_at: string | null;
  email_sent_at: string | null;
  ended_at: string | null;
  coupon_code: string | null;
  commission_bps: number;
  since: string;
  history: { event: string; actor_role: string; reason: string; effective_date: string | null; occurred_at: string }[];
};

const KEEPS = [
  'Comissões de vendas feitas antes continuam suas, mesmo que a sessão seja depois.',
  'Elas são pagas nas regras de sempre (sessão sem incidente, cadastro de pagamento em dia).',
  'Você continua vendo o histórico e os repasses aqui e pode atualizar a chave Pix.',
];

function ChangesAndKeeps({ changes }: { changes: string[] }) {
  return (
    <div className={styles.pair}>
      <div className={`${styles.block} ${styles.changes}`}>
        <b><CircleX size={18} aria-hidden />O que muda</b>
        <ul>{changes.map((item) => <li key={item}>{item}</li>)}</ul>
      </div>
      <div className={`${styles.block} ${styles.keeps}`}>
        <b><CircleCheck size={18} aria-hidden />O que continua</b>
        <ul>{KEEPS.map((item) => <li key={item}>{item}</li>)}</ul>
      </div>
    </div>
  );
}

/** Com o cupom pausado, a data é o fim da parceria e não a validade do cupom. */
function endChanges(data: PartnershipData, end: string) {
  const coupon = data.coupon_code ?? '';
  return data.coupon_paused
    ? [`O cupom ${coupon} segue pausado.`, `A parceria termina em ${end}, 23:59 (Brasília), sem comissão nova.`]
    : [`O cupom ${coupon} vale até ${end}, 23:59 (Brasília).`, 'Depois disso o cupom deixa de funcionar e não há comissão nova.'];
}

function Head({ icon: Icon, title, pill, tone }: { icon: typeof Tag; title: string; pill: string; tone: string }) {
  return (
    <div className={styles.head}>
      <h2><Icon size={22} aria-hidden />{title}</h2>
      <span className={`pill ${tone}`}>{pill}</span>
    </div>
  );
}

/** Pedir e cancelar a saída, com confirmação. A chave se repete até a resposta, para não duplicar. */
function useExit(onChanged: () => void) {
  const [ask, setAsk] = useState<'exit' | 'cancel' | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const key = useRef('');
  const open = (kind: 'exit' | 'cancel') => { key.current = crypto.randomUUID(); setError(''); setAsk(kind); };
  const confirm = async () => {
    setBusy(true);
    setError('');
    try {
      await post(ask === 'exit' ? '/streamer/partnership/exit' : '/streamer/partnership/exit/cancel',
        { idempotency_key: key.current });
      setAsk(null);
      onChanged();
    } catch (failure) {
      setError((failure as ApiError).message);
    } finally {
      setBusy(false);
    }
  };
  return { ask, busy, error, open, confirm, close: () => setAsk(null) };
}

function ExitDialog({ data, exit }: { data: PartnershipData; exit: ReturnType<typeof useExit> }) {
  if (!exit.ask) return null;
  const leaving = exit.ask === 'exit';
  const coupon = `Cupom ${data.coupon_code ?? ''}`.trim();
  return (
    <ModalShell title={leaving ? 'Pedir saída da parceria?' : 'Cancelar o pedido de saída?'} onClose={exit.close}
      allowEscape closeLabel="Voltar">
      <div className="stack">
        <DataRows rows={leaving ? [
          { icon: CalendarClock, label: 'A parceria termina em', tone: 'now',
            value: `${partnershipDay(data.exit_preview_date)}, 23:59`, hint: '7 dias úteis a partir de hoje' },
          { icon: Tag, label: coupon, value: data.coupon_paused ? 'segue pausado' : 'vale até lá' },
          { icon: Coins, label: 'Comissões já geradas', value: 'continuam suas' },
        ] : [
          { icon: Tag, label: coupon, value: data.coupon_paused ? 'segue pausado' : 'continua valendo' },
          { icon: CalendarX, label: 'Encerramento em', value: partnershipDay(data.effective_date),
            hint: 'deixa de existir' },
        ]} />
        {leaving && <Alert inline kind="info">Você pode cancelar este pedido a qualquer momento antes da data.</Alert>}
        {exit.error && <Alert inline kind="error">{exit.error}</Alert>}
        <div className="row">
          <button type="button" className="btn primary" disabled={exit.busy} onClick={exit.confirm}>
            {exit.busy ? 'Enviando…' : leaving ? 'Confirmar pedido de saída' : 'Sim, continuar parceiro'}
          </button>
        </div>
      </div>
    </ModalShell>
  );
}

type Props = { data: PartnershipData | null; onChanged: () => void; onSupport?: () => void };

/** Card 666: aviso de encerramento, saída e pausa, no alto do resumo. */
export function PartnershipBanner({ data, onChanged }: Props) {
  const exit = useExit(onChanged);
  const view = partnershipView(data);
  if (!data || !view) return null;
  const coupon = data.coupon_code ?? '';
  const end = partnershipDay(data.effective_date);
  const support = <Link className="btn primary" href="/suporte">Falar com o suporte</Link>;
  const askExit = data.can_request_exit
    && <button type="button" className="btn" onClick={() => exit.open('exit')}>Pedir saída</button>;

  return (
    <>
      {view.recent === 'resumed' && view.banner === null && (
        <Alert inline kind="ok">
          <b>Pausa encerrada: sua parceria está ativa de novo.</b> O cupom {coupon} voltou a ser aceito em {partnershipDay(view.recentAt)}.
        </Alert>
      )}
      {view.recent === 'cancelled' && view.banner === null && (
        <Alert inline kind="ok">
          <b>Encerramento cancelado.</b> {data.coupon_paused
            ? `Sua parceria continua; o cupom ${coupon} segue pausado.`
            : `Sua parceria e o cupom ${coupon} continuam ativos.`}
        </Alert>
      )}

      {view.banner === 'termination_pending' && (
        <section className={`card stack ${styles.amber}`} aria-label="Aviso de encerramento">
          <Head icon={CalendarClock} title="Sua parceria vai ser encerrada" pill="Data ainda não vale" tone="amber" />
          <DataRows rows={[
            { icon: Monitor, label: 'Aviso no portal', value: partnershipDay(data.portal_notice_at) },
            { icon: Mail, label: 'E-mail do aviso', value: 'ainda não saiu', tone: 'kept' },
            { icon: CalendarClock, label: 'Último dia do cupom', value: 'a definir',
              hint: 'os 7 dias úteis só contam depois que o e-mail sair; a data aparece aqui' },
            { icon: MessageSquare, label: 'Motivo', hint: view.reason },
          ]} />
          <p className="small muted" style={{ margin: 0 }}>Até lá o cupom {coupon} {data.coupon_paused ? 'segue pausado' : 'continua valendo'}.</p>
          <div className="row">{support}</div>
        </section>
      )}

      {view.banner === 'termination' && (
        <>
          {view.redated && (
            <Alert inline kind="info">
              <b>Data definida: {end}, 23:59.</b> O e-mail do aviso saiu em {partnershipDay(data.email_sent_at)}, e os 7 dias úteis contam a partir daí.
            </Alert>
          )}
          <section className={`card stack ${styles.amber}`} aria-label="Aviso de encerramento">
            <Head icon={CalendarClock} title={`Sua parceria será encerrada em ${end}`} pill="Aviso de encerramento" tone="amber" />
            <DataRows rows={[
              { icon: Monitor, label: 'Aviso no portal', value: partnershipDay(data.portal_notice_at) },
              { icon: Mail, label: 'E-mail enviado', value: partnershipDay(data.email_sent_at) },
              { icon: CalendarClock, label: data.coupon_paused ? 'Último dia da parceria' : 'Último dia do cupom', value: `${end}, 23:59`, tone: 'now',
                hint: '7 dias úteis depois do aviso' },
              { icon: MessageSquare, label: 'Motivo', hint: view.reason },
              { icon: UserRound, label: 'Quem encerrou', value: 'Time de Fora' },
            ]} />
            <ChangesAndKeeps changes={endChanges(data, end)} />
            <p className="small muted" style={{ margin: 0 }}>Dúvidas ou discorda? Abra um chamado em Suporte.</p>
            <div className="row">{support}</div>
          </section>
        </>
      )}

      {view.banner === 'exit' && (
        <section className={`card stack ${styles.amber}`} aria-label="Saída da parceria">
          <Head icon={LogOut} title={`Você pediu para sair: parceria termina em ${end}`} pill="Saída agendada" tone="amber" />
          <DataRows rows={[
            { icon: Send, label: 'Pedido feito em', value: partnershipDay(data.exit_requested_at) },
            { icon: CalendarClock, label: data.coupon_paused ? 'Último dia da parceria' : 'Último dia do cupom', value: `${end}, 23:59`, tone: 'now',
              hint: '7 dias úteis depois do pedido' },
          ]} />
          <ChangesAndKeeps changes={endChanges(data, end)} />
          {data.can_cancel_exit && (
            <div className="row">
              <button type="button" className="btn primary" onClick={() => exit.open('cancel')}>Cancelar pedido de saída</button>
            </div>
          )}
        </section>
      )}

      {view.pause && data.state !== 'ended' && (
        <section className={`card stack ${styles.amber}`} aria-label="Parceria pausada">
          <Head icon={CirclePause}
            title={view.pause.daysLeft <= PAUSE_WARNING_DAYS ? 'Sua pausa está perto do fim' : 'Sua parceria está pausada'}
            pill={view.pause.daysLeft <= PAUSE_WARNING_DAYS ? `Faltam ${view.pause.daysLeft} dias` : 'Pausada'} tone="amber" />
          <div className={styles.bar} role="img" aria-label={`Dia ${view.pause.day} de 30 da pausa`}>
            <i style={{ width: `${Math.round((view.pause.day / 30) * 100)}%` }} />
          </div>
          <p className="small muted" style={{ margin: 0 }}>Dia {view.pause.day} de 30 da pausa · termina no máximo em {partnershipDay(view.pause.until)}</p>
          <DataRows rows={[
            { icon: Calendar, label: 'Desde', value: partnershipDay(view.pause.since) },
            { icon: MessageSquare, label: 'Motivo', hint: view.pause.reason },
            { icon: Tag, label: `Cupom ${coupon}`, value: 'não é aceito' },
            { icon: CalendarClock, label: 'Pausa termina até', value: <span style={{ whiteSpace: 'nowrap' }}>{partnershipDay(view.pause.until)}</span>, tone: 'now',
              hint: 'máximo de 30 dias: depois a parceria volta ou é encerrada com 7 dias úteis' },
          ]} />
          <div className="row">{support}{askExit}</div>
        </section>
      )}

      {view.banner === 'ended' && (
        <Alert inline kind="info">
          <b>Parceria encerrada em {partnershipDay(data.ended_at)}.</b> O cupom {coupon} não funciona mais. Suas comissões e o histórico continuam disponíveis aqui.
        </Alert>
      )}

      {view.banner === 'ended_now' && (
        <section className={`card stack ${styles.red}`} aria-label="Parceria encerrada">
          <Head icon={CircleAlert} title="Sua parceria foi encerrada" pill="Encerrada imediatamente" tone="red" />
          <DataRows rows={[
            { icon: Calendar, label: 'Encerrada em', value: partnershipDay(data.ended_at) },
            { icon: MessageSquare, label: 'Motivo registrado', hint: view.reason },
            { icon: Tag, label: `Cupom ${coupon}`, value: 'desativado' },
          ]} />
          <ChangesAndKeeps changes={['O cupom parou de funcionar.', 'Não há comissão nova.']} />
          <div className="row"><Link className="btn primary" href="/suporte">Contestar pelo suporte</Link></div>
        </section>
      )}
      <ExitDialog data={data} exit={exit} />
    </>
  );
}

/** Card 666: quadro "Sua parceria" da parceria ativa; o botão só existe com o pedido de saída ligado. */
export function PartnershipCard({ data, onChanged }: Props) {
  const exit = useExit(onChanged);
  const view = partnershipView(data);
  if (!data || !view?.showCard) return null;
  return (
    <section className="card stack" aria-label="Sua parceria">
      <Head icon={UserRound} title="Sua parceria" pill="Ativa" tone="green" />
      <DataRows rows={[
        data.coupon_code && { icon: Tag, label: 'Cupom', value: data.coupon_code },
        { icon: Percent, label: 'Comissão', value: `${(data.commission_bps / 100).toLocaleString('pt-BR')}%` },
        { icon: Calendar, label: 'Parceiro desde', value: partnershipDay(data.since) },
      ]} />
      {data.can_request_exit && (
        <>
          <p className="small muted" style={{ margin: 0 }}>Quer encerrar? O pedido vale em 7 dias úteis e pode ser cancelado antes da data. Precisa sair na mesma hora? Fale com o Suporte.</p>
          <div className="row">
            <button type="button" className="btn" onClick={() => exit.open('exit')}>Pedir saída</button>
          </div>
        </>
      )}
      <ExitDialog data={data} exit={exit} />
    </section>
  );
}

/** Telas sem o resumo (termo pendente): o prazo corre do mesmo jeito, e o pedido de saída não exige o aceite. */
export function PartnershipStandalone() {
  const api = useApi<PartnershipData>('/streamer/partnership', 60000);
  const props = { data: api.data, onChanged: () => void api.reload() };
  if (!partnershipView(api.data)) return null;
  return (
    <div className="stack">
      <PartnershipBanner {...props} />
      {api.data?.can_request_exit && <PartnershipCard {...props} />}
    </div>
  );
}
