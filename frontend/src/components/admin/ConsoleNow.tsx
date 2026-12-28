'use client';
import { useEffect, useState } from 'react';
import { ChevronDown, ChevronRight } from 'lucide-react';
import AdminHeader from '@/components/admin/AdminHeader';
import { Alert, Loading } from '@/components/ui';
import { duration, timeWithDay } from '@/lib/format';
import { useApi, useServerClock } from '@/lib/hooks';
import styles from './ConsoleNow.module.css';

type State = 'livre' | 'sessao' | 'preparando' | 'limpeza' | 'manutencao' | 'offline' | 'desativado';
type Receipt = { attempt: number; status: 'confirmada' | 'sem_envio' | 'liberada_manualmente' | 'aguardando'; at: string };
type Failure = {
  code: string; what: string; stage: string; reason: string; steps: string[]; at: string; open: boolean;
  attempts: number; receipts: Receipt[]; tried: string[]; reservation_code: string | null; game: string | null;
};
type ConsoleCard = {
  id: string; code: string; name: string; platform: string; state: State; status: string; agent_name: string | null;
  note: string | null; last_signal_at: string | null; next_reservation_at: string | null;
  session: { client: string; game: string; reservation_code: string; ends_at: string } | null;
  preparation: { ready: boolean; attempts: number; client: string; game: string; reservation_code: string; starts_at: string; receipts: Receipt[] } | null;
  failure: Failure | null;
};
type Snapshot = { now: string; sessions_visible: boolean; consoles: ConsoleCard[] };

const STATES: Record<State, string> = { livre: 'Livre', sessao: 'Em sessão', preparando: 'Preparando',
  limpeza: 'Aguardando limpeza', manutencao: 'Manutenção', offline: 'Offline', desativado: 'Desativado' };
const STATUS_NOTE: Record<string, string> = { unconfigured: 'Ainda não configurado.', disabled: 'Console desativado.',
  maintenance: 'Marcado como em manutenção.', degraded: 'Funcionando com instabilidade.' };
const RECEIPT: Record<Receipt['status'], string> = { confirmada: 'confirmada', sem_envio: 'o comando nem chegou ao agente, nada a limpar',
  liberada_manualmente: 'liberada manualmente', aguardando: 'ainda não confirmada pelo agente' };
const COMPACT = '(max-width: 900px)';

const receiptText = (r: Receipt) =>
  `Tentativa ${r.attempt}: limpeza ${RECEIPT[r.status]} (${r.status === 'aguardando' ? 'pedida ' : ''}${timeWithDay(r.at)})`;

function useCompact() {
  const [compact, setCompact] = useState(false);
  useEffect(() => {
    const media = window.matchMedia(COMPACT);
    const sync = () => setCompact(media.matches);
    sync();
    media.addEventListener('change', sync);
    return () => media.removeEventListener('change', sync);
  }, []);
  return compact;
}

function FailureBox({ failure, consoleCode }: { failure: Failure; consoleCode: string }) {
  const last = failure.receipts[failure.receipts.length - 1];
  return <section className={`${styles.box} ${failure.open ? styles.open : styles.closed}`}>
    <h3>Última falha · {timeWithDay(failure.at)} · {failure.open ? 'em aberto' : 'resolvida'}</h3>
    <p><b>{failure.what}</b></p>
    <dl className={styles.facts}>
      <dt>Etapa</dt><dd>{failure.stage}</dd>
      <dt>Motivo</dt><dd>{failure.reason}</dd>
      <dt>Código</dt><dd>{failure.code} · console {consoleCode}</dd>
      {failure.reservation_code && <><dt>Reserva</dt><dd>{failure.reservation_code}{failure.game ? ` · ${failure.game}` : ''}</dd></>}
      {failure.attempts > 0 && <><dt>Tentativas</dt><dd>{failure.attempts}</dd></>}
      {last && <><dt>Recibo de limpeza</dt><dd>{receiptText(last)}</dd></>}
    </dl>
    {failure.tried.length > 0 && <><h4>O que o sistema já tentou</h4><ul>{failure.tried.map((t) => <li key={t}>{t}</li>)}</ul></>}
    {failure.open
      ? <><h4>Como resolver</h4><ol>{failure.steps.map((s) => <li key={s}>{s}</li>)}</ol></>
      : <details><summary>Como resolver, se voltar a acontecer</summary><ol>{failure.steps.map((s) => <li key={s}>{s}</li>)}</ol></details>}
  </section>;
}

function Details({ card, visible, now }: { card: ConsoleCard; visible: boolean; now: number }) {
  const { session, preparation: prep } = card;
  return <>
    {STATUS_NOTE[card.status] && <p className={styles.meta}>{STATUS_NOTE[card.status]}</p>}
    {card.note && <p className={styles.meta}>{card.note}</p>}
    {card.state === 'offline' && <p className={styles.meta}>Último sinal do agente: {card.last_signal_at ? timeWithDay(card.last_signal_at) : 'nunca'}.</p>}
    {session && <section className={styles.box}>
      <h3>Sessão atual</h3>
      <p><b>{session.game}</b></p>
      <p>Cliente {session.client} · reserva {session.reservation_code} · restam <b>{duration((Date.parse(session.ends_at) - now) / 1000)}</b></p>
    </section>}
    {prep && <section className={styles.box}>
      <h3>{prep.ready ? 'Pronto, aguardando o cliente' : 'Preparo em andamento'}</h3>
      <p><b>{prep.game}</b></p>
      <p>Cliente {prep.client} · reserva {prep.reservation_code} · início {timeWithDay(prep.starts_at)}</p>
      <p>Tentativa {prep.attempts || 'ainda não iniciada'}</p>
      {prep.receipts.map((r) => <p key={r.attempt} className={styles.meta}>{receiptText(r)}</p>)}
    </section>}
    {!visible && card.state === 'sessao' && !card.note && <p className={styles.meta}>Detalhes da sessão exigem acesso a “Sessões e incidentes”.</p>}
    {card.state === 'livre' && visible && <p className={styles.meta}>{card.next_reservation_at
      ? `Próxima reserva: ${timeWithDay(card.next_reservation_at)}.` : 'Sem reservas nas próximas 24 horas.'}</p>}
    {card.failure ? <FailureBox failure={card.failure} consoleCode={card.code} />
      : <p className={styles.meta}>Nenhuma falha nas últimas 24 horas.</p>}
  </>;
}

function summary(card: ConsoleCard, now: number) {
  const failed = card.failure?.open ? ' · falha em aberto' : '';
  if (card.session) return `${card.session.game} · restam ${duration((Date.parse(card.session.ends_at) - now) / 1000)}${failed}`;
  if (card.preparation) return `${card.preparation.game} · ${card.preparation.attempts ? `tentativa ${card.preparation.attempts}` : 'ainda não iniciada'}${failed}`;
  if (card.failure?.open) return card.failure.what;
  return card.note ?? STATES[card.state];
}

/** Card 569, pacote 1: só consulta, sem botões de ação. */
export default function ConsoleNow() {
  const { data, error } = useApi<Snapshot>('/admin/console-now', 5000);
  const serverNow = useServerClock(data?.now);
  const compact = useCompact();
  const [filter, setFilter] = useState<State | 'todos'>('todos');
  const [open, setOpen] = useState<Record<string, boolean>>({});
  const all = data?.consoles ?? [];
  const rows = all.filter((c) => filter === 'todos' || c.state === filter);
  const now = serverNow();
  return <div className="stack">
    <AdminHeader eyebrow="Operação" title="Agora" subtitle="Cada console neste momento. Atualiza sozinho; só consulta." />
    {error && <Alert inline kind="error">{data ? 'Não foi possível atualizar; os dados abaixo podem estar velhos.' : error.message}</Alert>}
    {!data && !error && <Loading />}
    {data && <>
      <div className={styles.filters} role="group" aria-label="Filtrar por estado">
        {(['todos', ...Object.keys(STATES)] as (State | 'todos')[]).map((k) => <button key={k} type="button"
          className={`btn sm ${filter === k ? 'primary' : ''}`} aria-pressed={filter === k} onClick={() => setFilter(k)}>
          {k === 'todos' ? 'Todos' : STATES[k]} ({k === 'todos' ? all.length : all.filter((c) => c.state === k).length})</button>)}
      </div>
      {rows.length === 0 && <div className="empty">Nenhum console neste estado agora.</div>}
      <div className={compact ? styles.list : styles.grid}>
        {rows.map((card) => {
          const head = <>
            <span className={styles.name}><b>{card.name}</b><span className={styles.meta}>{card.code} · {card.agent_name || 'sem agente'}</span></span>
            <span className={`${styles.pill} ${styles[card.state]}`}>{STATES[card.state]}</span>
          </>;
          if (!compact) return <article key={card.id} className={styles.card} aria-label={card.name}>
            <div className={styles.head}>{head}</div>
            <Details card={card} visible={data.sessions_visible} now={now} />
          </article>;
          const expanded = Boolean(open[card.id]);
          return <article key={card.id} className={styles.row} aria-label={card.name}>
            <button type="button" className={styles.toggle} aria-expanded={expanded} onClick={() => setOpen((o) => ({ ...o, [card.id]: !expanded }))}>
              {head}
              {expanded ? <ChevronDown size={16} aria-hidden /> : <ChevronRight size={16} aria-hidden />}
              <span className={`${styles.line} ${card.failure?.open ? styles.warn : ''}`}>{summary(card, now)}</span>
            </button>
            {expanded && <div className={styles.details}><Details card={card} visible={data.sessions_visible} now={now} /></div>}
          </article>;
        })}
      </div>
    </>}
  </div>;
}
