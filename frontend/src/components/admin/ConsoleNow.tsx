'use client';
import { useState } from 'react';
import AdminHeader from '@/components/admin/AdminHeader';
import { Alert, Loading } from '@/components/ui';
import {
  CONSOLE_NOW_FILTERS,
  countConsoleNowFilters,
  filterConsoleNow,
} from '@/lib/consoleNow.mjs';
import { duration, timeWithDay } from '@/lib/format';
import { useApi, useServerClock } from '@/lib/hooks';
import styles from './ConsoleNow.module.css';

type State = 'livre' | 'sessao' | 'preparando' | 'limpeza' | 'manutencao' | 'offline' | 'desativado';
type Filter = State | 'todos' | 'falha_aberta';
type Receipt = { attempt: number; status: 'confirmada' | 'sem_envio' | 'liberada_manualmente' | 'aguardando'; at: string };
type Failure = {
  code: string; what: string; stage: string; reason: string; steps: string[]; at: string; open: boolean;
  attempts: number; receipts: Receipt[]; tried: string[]; reservation_code: string | null; game: string | null;
};
type ConsoleCard = {
  id: string; code: string; name: string; platform: string; state: State; status: string;
  agent_name: string | null; owner_name?: string | null;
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

const receiptText = (r: Receipt) =>
  `Tentativa ${r.attempt}: limpeza ${RECEIPT[r.status]} (${r.status === 'aguardando' ? 'pedida ' : ''}${timeWithDay(r.at)})`;

function FailureBox({ failure, consoleCode }: { failure: Failure; consoleCode: string }) {
  const last = failure.receipts[failure.receipts.length - 1];
  const hasExtra = Boolean(failure.reservation_code || failure.attempts > 0 || last);
  return <section className={`${styles.box} ${styles.failureBox} ${failure.open ? styles.open : styles.closed}`}>
    <div className={styles.failureHead}>
      <h3>Última falha - {timeWithDay(failure.at)} - {failure.open ? 'em aberto' : 'resolvida'}</h3>
      <p className={styles.failureWhat}>{failure.what}</p>
    </div>
    <dl className={styles.facts}>
      <div className={styles.factRow}><dt>Etapa</dt><dd>{failure.stage}</dd></div>
      <div className={styles.factRow}><dt>Motivo</dt><dd>{failure.reason}</dd></div>
      <div className={styles.factRow}><dt>Código</dt><dd>{failure.code} · console {consoleCode}</dd></div>
    </dl>
    <div className={styles.failureSection}>
      {failure.open
        ? <><h4>Como resolver</h4><ol>{failure.steps.map((s) => <li key={s}>{s}</li>)}</ol></>
        : <details><summary>Como resolver, se voltar a acontecer</summary><ol>{failure.steps.map((s) => <li key={s}>{s}</li>)}</ol></details>}
    </div>
    {hasExtra && <dl className={styles.facts}>
      {failure.reservation_code && <div className={styles.factRow}><dt>Reserva</dt><dd>{failure.reservation_code}{failure.game ? ` · ${failure.game}` : ''}</dd></div>}
      {failure.attempts > 0 && <div className={styles.factRow}><dt>Tentativas</dt><dd>{failure.attempts}</dd></div>}
      {last && <div className={styles.factRow}><dt>Recibo de limpeza</dt><dd>{receiptText(last)}</dd></div>}
    </dl>}
    {failure.tried.length > 0 && <div className={styles.failureSection}>
      <h4>O que o sistema já tentou</h4>
      <ul>{failure.tried.map((t) => <li key={t}>{t}</li>)}</ul>
    </div>}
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

/** Card 569: só consulta, sem botões de ação; grade uniforme com rolagem interna por cartão. */
export default function ConsoleNow() {
  const { data, error } = useApi<Snapshot>('/admin/console-now', 5000);
  const serverNow = useServerClock(data?.now);
  const [filter, setFilter] = useState<Filter>('todos');
  const all = data?.consoles ?? [];
  const counts = countConsoleNowFilters(all);
  const rows = filterConsoleNow(all, filter);
  const now = serverNow();
  return <div className="stack">
    <AdminHeader eyebrow="Operação" title="Agora" subtitle="Cada console neste momento. Atualiza sozinho; só consulta." />
    {error && <Alert inline kind="error">{data ? 'Não foi possível atualizar; os dados abaixo podem estar velhos.' : error.message}</Alert>}
    {!data && !error && <Loading />}
    {data && <>
      <div className={styles.filters} role="group" aria-label="Filtrar consoles">
        {CONSOLE_NOW_FILTERS.map(({ key, label }) => {
          const filterKey = key as Filter;
          return <button key={filterKey} type="button"
            className={`btn sm ${filter === filterKey ? 'primary' : ''}`} aria-pressed={filter === filterKey} onClick={() => setFilter(filterKey)}>
            {label} ({counts[filterKey] ?? 0})</button>;
        })}
      </div>
      {rows.length === 0 && <div className="empty">
        {filter === 'falha_aberta' ? 'Nenhum console com falha em aberto agora.' : 'Nenhum console neste estado agora.'}
      </div>}
      <div className={styles.grid}>
        {rows.map((card) => {
          const agentLabel = card.agent_name || 'Sem agente';
          const ownerLabel = card.owner_name || 'Não informado';
          const codePlatform = `${card.code} · ${card.platform}`;
          return <article key={card.id} className={styles.card} aria-label={card.name}>
            <div className={styles.head}>
              <div className={styles.headTop}>
                <b className={styles.name} title={card.name}>{card.name}</b>
                <span className={`${styles.pill} ${styles[card.state]}`}>{STATES[card.state]}</span>
              </div>
              <span className={styles.headMeta}>
                <span className={styles.headCode} title={codePlatform}>{codePlatform}</span>
                {card.failure?.open && <span className={styles.openAlert}>· Falha em aberto</span>}
              </span>
            </div>
            <dl className={styles.identity}>
              <div className={styles.idRow}>
                <dt>Agente</dt>
                <dd title={agentLabel}>{agentLabel}</dd>
              </div>
              <div className={styles.idRow}>
                <dt>Proprietário</dt>
                <dd title={ownerLabel}>{ownerLabel}</dd>
              </div>
            </dl>
            <div className={styles.body} data-testid="card-scroll" tabIndex={0} role="region" aria-label={`Detalhes de ${card.name}`}>
              <div className={styles.bodyContent}>
                <Details card={card} visible={data.sessions_visible} now={now} />
              </div>
              <span className={styles.scrollFade} aria-hidden="true" />
            </div>
          </article>;
        })}
      </div>
    </>}
  </div>;
}
