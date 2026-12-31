'use client';
import LimitedScroll from '@/components/LimitedScroll';
import { useSearchParams } from 'next/navigation';
import { useEffect, useRef, useState } from 'react';
import { Empty, ErrorBox, Field, Loading, Modal, StatusPill, Switch } from '@/components/ui';
import AdminHeader from './AdminHeader';
import DateFilter from '@/components/DateFilter';
import { toast } from '@/components/Toaster';
import { ApiError, patch, post } from '@/lib/api';
import { useApi } from '@/lib/hooks';
import { BusyButton, BusyControl } from '@/components/busy/Busy';
import { useActing } from '@/components/busy/useActing';
import { PAGE_SIZE, usePaged } from '@/lib/usePaged';
import { useAuth } from '@/lib/auth';
import { useSeesMoney } from '@/lib/useSeesMoney';
import { CANCEL_REQUEST_STATUS, dateTime, minutesLabel, moneyWithCents as money, QUEUE_STATUS, RESERVATION_STATUS, time } from '@/lib/format';
import { adapterMethodLabel } from '@/lib/adminLabels';
import { groupAnalysisSections, parseAnalysis } from '@/lib/analysisBlocks';
import { DataTable, DropdownActions, fromLocalInput, need, NewRecord, Pager, toLocalInput, type GridSort, useAction, useAsk, useConfirm, useDelete, sortRows, FilterBar } from './common';
import { LIVE_REFUND, LiveRefundNotice, type LiveSession, NEEDS_CONFIRMATION } from './liveRefund';

type R = Record<string, unknown>;
const INPUT_LABEL: Record<string, string> = { gamepad: 'Controle', keyboard_mouse: 'Teclado e mouse' };
const INCIDENT_LABEL: Record<string, string> = { console_failure: 'Falha de console', stream_failure: 'Falha de stream', platform_delay: 'Atraso da plataforma', agent_offline: 'Agente offline', other: 'Outro' };
const COMPENSATION: Record<string, { label: string; hint: string }> = {
  none: { label: 'Sem compensação', hint: 'O incidente é encerrado sem crédito ao cliente.' },
  extension: { label: 'Tempo extra', hint: 'Registre nas observações quantos minutos extras foram concedidos.' },
  reschedule: { label: 'Remarcação', hint: 'Registre nas observações a nova data/horário combinado com o cliente.' },
  refund: { label: 'Reembolso', hint: 'Se houver reserva vinculada com pagamento aprovado, o valor integral é reembolsado.' },
};
const PROVIDER_LABEL: Record<string, string> = { twitch: 'Twitch', kick: 'Kick', external: 'Link externo' };

export function Queues() {
  const { data, error, reload } = useApi<{ id: string; name: string; status: string; queue: R[] }[]>('/admin/queues', 5000);
  const [draft, setDraft] = useState({ console: '', player: '', status: '' });
  const [filters, setFilters] = useState(draft);
  const [expanded, setExpanded] = useState<string>();
  const player = filters.player.trim().toLocaleLowerCase('pt-BR');
  const matchesEntries = Boolean(player || filters.status);
  const consoles = data?.filter((c) => !filters.console || c.id === filters.console).map((c) => ({
    ...c,
    entries: c.queue.filter((r) => (!player || [r.username, r.code].some((v) => String(v ?? '').toLocaleLowerCase('pt-BR').includes(player)))
      && (!filters.status || r.status === filters.status)),
  })).filter((c) => !matchesEntries || c.entries.length > 0);
  return (
    <div className="stack">
      <AdminHeader eyebrow="Operação" title="Filas" subtitle="Atualização automática a cada 5 segundos." />
      <form className="card stack audit-filters" onSubmit={(e) => { e.preventDefault(); setFilters(draft); setExpanded(undefined); }}>
        <div className="audit-filter-grid">
          <Field label="Console"><select value={draft.console} onChange={(e) => setDraft({ ...draft, console: e.target.value })}>
            <option value="">Todos</option>{data?.map((c) => <option key={String(c.id)} value={String(c.id)}>{String(c.name)}</option>)}
          </select></Field>
          <Field label="Jogador ou reserva"><input type="search" value={draft.player} onChange={(e) => setDraft({ ...draft, player: e.target.value })} /></Field>
          <Field label="Situação"><select value={draft.status} onChange={(e) => setDraft({ ...draft, status: e.target.value })}>
            <option value="">Todas</option>{Object.entries(QUEUE_STATUS).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
          </select></Field>
        </div>
        <div className="row"><button className="btn primary">Filtrar</button><button type="button" className="btn" onClick={() => {
          const empty = { console: '', player: '', status: '' };
          setDraft(empty); setFilters(empty); setExpanded(undefined);
        }}>Limpar filtros</button></div>
      </form>
      <ErrorBox error={error} onRetry={reload} />
      {consoles && !consoles.length && <Empty>Nenhuma fila encontrada.</Empty>}
      <LimitedScroll label="Filas por console">
        {(consoles ?? []).map((c) => {
          const id = String(c.id);
          const open = expanded === id;
          return <section key={id} className="card queue-admin-card">
            <button type="button" className="queue-admin-toggle" aria-expanded={open} onClick={() => setExpanded(open ? undefined : id)}>
              <strong>{String(c.name)}</strong><span className="row"><StatusPill status={String(c.status)} />
                <span>{c.entries.length} na fila</span><span aria-hidden>{open ? '▾' : '▸'}</span></span>
            </button>
            {open && <DataTable limit={5} rows={c.entries} empty="Fila vazia." cols={[
              ['#', (r) => String(r.position)], ['Jogador', (r) => String(r.username)], ['Situação', (r) => QUEUE_STATUS[String(r.status)] ?? '—'],
              ['Previsão', (r) => `${time(String(r.estimated_start_at))}–${time(String(r.estimated_end_at))}`],
              ['Reserva', (r) => `${r.code} (${r.mode === 'queue' ? 'fila' : 'fixo'})`],
            ]} />}
          </section>;
        })}
      </LimitedScroll>
    </div>
  );
}

export function Reservations() {
  const seesMoney = useSeesMoney();
  const [status, setStatus] = useState(useSearchParams()?.get('status') ?? '');
  const [q, setQ] = useState('');
  const [from, setFrom] = useState('');
  const [to, setTo] = useState('');
  const [sort, setSort] = useState<GridSort>({ key: 'starts_at', direction: 'desc' });
  // o servidor novo entrega filtrado e ordenado; com a API antiga o mesmo é feito na lista inteira, antes de paginar
  const day = (iso: unknown) => toLocalInput(String(iso)).slice(0, 10);
  const local = (rows: R[]) => sortRows(rows.filter((r) => (!from || day(r.starts_at) >= from) && (!to || day(r.starts_at) <= to)), sort);
  const list = usePaged<R>(`/admin/reservations?status=${status}&q=${encodeURIComponent(q)}&date_from=${from}&date_to=${to}&sort=${sort.key}&direction=${sort.direction}`.replace(/&date_(from|to)=(?=&)/g, ''), 100, 15000, PAGE_SIZE, local);
  const onSort = Object.assign((next: GridSort) => setSort(next), { server: true });
  const crs = useApi<R[]>('/admin/cancellation-requests');
  const { run, msg } = useAction();
  const [sending, setSending] = useState(false);
  const [ask, askDialog] = useAsk();
  const [resched, setResched] = useState<{ id: string; start: string; reason: string } | null>(null);
  return (
    <div className="stack">
      <AdminHeader eyebrow="Operação" title="Reservas" subtitle="Cancelamentos e remarcações exigem justificativa e ficam auditados." />
      {msg}
      <FilterBar><Field label="Status"><select value={status} onChange={(e) => setStatus(e.target.value)}><option value="">Todos os status</option>{Object.entries(RESERVATION_STATUS).map(([k, v]) => <option key={k} value={k}>{v}</option>)}</select></Field>
        <Field label="Código ou usuário"><input type="search" value={q} onChange={(e) => setQ(e.target.value)} /></Field>
        <DateFilter label="Reservas a partir de" value={from} max={to || undefined} onChange={setFrom} />
        <DateFilter label="Reservas até" value={to} min={from || undefined} onChange={setTo} /></FilterBar>
      <section className="card"><h2>Reservas</h2><DataTable sort={sort} onSort={onSort} limit={PAGE_SIZE} rows={list.rows} error={list.error?.message} cols={[['Código', (r) => String(r.code), 'code'], ['Jogador', (r) => String(r.username), 'username'], ['Jogo / console', (r) => `${r.game_title} · ${r.console_name}`, 'game_title'],
        ['Período', (r) => `${dateTime(String(r.starts_at))}–${time(String(r.ends_at))}`, 'starts_at'], ...(seesMoney ? [['Total', (r: R) => money(Number(r.total_cents)), 'total_cents'] as [string, (r: R) => React.ReactNode, string]] : []), ['Status', (r) => <StatusPill status={String(r.status)} map={RESERVATION_STATUS} />, 'status'],
        ['Ações', (r) => ['pending_payment', 'confirmed', 'active', 'needs_resolution'].includes(String(r.status)) ? <DropdownActions label={`Ações da reserva ${String(r.code)}`} actions={[
          { id: 'cancel', label: 'Cancelar', execute: async () => {
            const reason = await ask({ title: `Cancelar a reserva ${r.code}?`, label: 'Justificativa', danger: true, confirm: 'Cancelar e reembolsar',
              message: <>O pagamento de <b>{String(r.username)}</b> será <b>reembolsado</b> e o horário liberado. A justificativa fica na auditoria.</> });
            if (reason) run(async () => { await post(`/admin/reservations/${r.id}/cancel`, { reason, refund: true }); list.reload(); }, 'Cancelada e reembolsada.');
          } },
          ...(['confirmed', 'needs_resolution'].includes(String(r.status)) ? [{ id: 'reschedule', label: 'Remarcar', execute: () => setResched({ id: String(r.id), start: '', reason: '' }) }] : []),
        ]} /> : null]]} /><Pager list={list} /></section>
      {resched && <Modal title="Remarcar reserva" onClose={() => setResched(null)}>
        <div className="stack">
          <Field label="Novo horário"><input type="datetime-local" value={resched.start} onChange={(e) => setResched({ ...resched, start: e.target.value })} /></Field>
          <Field label="Justificativa"><input value={resched.reason} onChange={(e) => setResched({ ...resched, reason: e.target.value })} /></Field>
          <div><BusyButton busy={sending} busyLabel="Remarcando…" className="btn primary" disabled={sending} onClick={() => run(async () => {
            setSending(true);
            try {
              await post(`/admin/reservations/${resched.id}/reschedule`, { start_at: fromLocalInput(resched.start), reason: resched.reason });
              setResched(null); list.reload();
            } finally { setSending(false); }
          }, 'Remarcada.')}>Remarcar</BusyButton></div>
        </div>
      </Modal>}
      <section className="card" id="cancelamentos"><h2>Solicitações de cancelamento</h2>
        <DataTable rows={crs.data} error={crs.error?.message} empty="Nenhuma solicitação." cols={[['Reserva', (r) => String(r.code)], ['Jogador', (r) => String(r.username)], ['Início', (r) => dateTime(String(r.starts_at))],
          ['Motivo', (r) => String(r.reason)], ['Status', (r) => <StatusPill status={String(r.status)} map={CANCEL_REQUEST_STATUS} tone={({ requested: 'amber', approved: 'green', denied: 'red' } as Record<string, string>)[String(r.status)]} />], ['', (r) => r.status === 'requested' ? <DropdownActions label={`Ações da solicitação ${String(r.code)}`} actions={[
            { id: 'approve', label: 'Aprovar', execute: async () => {
              const notes = await ask({ title: `Aprovar o cancelamento de ${r.code}?`, label: 'Observação para o cliente', confirm: 'Aprovar e reembolsar', message: r.policy_text
                ? `Sugestão da regra: ${String(r.policy_text)} Aprovar cancela a reserva, devolve todo o saldo ainda não devolvido${r.refundable_cents === undefined ? '' : ` (${money(Number(r.refundable_cents))})`} e avisa o cliente.`
                : 'A reserva é cancelada com devolução do saldo ainda não devolvido e o cliente é avisado.' });
              if (notes) run(async () => { await post(`/admin/cancellation-requests/${r.id}/decide`, { approve: true, notes }); crs.reload(); list.reload(); }, 'Aprovada.');
            } },
            { id: 'deny', label: 'Negar', execute: async () => {
              const notes = await ask({ title: `Negar o cancelamento de ${r.code}?`, label: 'Motivo da negativa (o cliente verá)', danger: true, confirm: 'Negar' });
              if (notes) run(async () => { await post(`/admin/cancellation-requests/${r.id}/decide`, { approve: false, notes }); crs.reload(); }, 'Negada.');
            } },
          ]} /> : String(r.decision_notes || '')]]} /></section>
      {askDialog}
    </div>
  );
}

type Analysis = { content: string; created_at: string };

function IncidentAnalysis({ incident, onClose }: { incident: { id: string; label: string }; onClose: () => void }) {
  const path = `/admin/incidents/${incident.id}/ai-analysis`;
  const saved = useApi<{ analysis: Analysis | null }>(path);
  const [fresh, setFresh] = useState<Analysis | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const analyzeBtn = useRef<HTMLButtonElement>(null);
  const restoreFocus = useRef(false);
  // Trava síncrona: dois cliques no mesmo quadro chegam antes de o `busy` redesenhar.
  const inFlight = useRef(false);
  const current = fresh ?? saved.data?.analysis ?? null;
  useEffect(() => {
    if (!busy && restoreFocus.current) {
      restoreFocus.current = false;
      const active = document.activeElement;
      if (!active || active === document.body || active.tagName === 'DIALOG') {
        analyzeBtn.current?.focus({ preventScroll: true });
      }
    }
  }, [busy]);
  const analyze = async () => {
    if (inFlight.current) return;
    inFlight.current = true;
    restoreFocus.current = document.activeElement === analyzeBtn.current;
    setBusy(true); setError('');
    try {
      setFresh(await post<Analysis>(path));
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : 'Não foi possível analisar agora.');
    } finally {
      inFlight.current = false;
      setBusy(false);
    }
  };
  const sections = current ? groupAnalysisSections(parseAnalysis(current.content)) : [];
  return <Modal title="Análise do incidente pela IA" compact allowEscape closeButtonClassName="sm btn-wrap" onClose={onClose}>
    <div className="stack ai-analysis">
      <p className="small muted ai-analysis-incident">{incident.label}</p>
      {saved.loading && !saved.data && !saved.error && <Loading label="Carregando análise…" />}
      <ErrorBox error={saved.error} onRetry={saved.reload} />
      {error && <p role="alert" className="ai-analysis-error">{error}</p>}
      {current && <>
        <p className="small dim ai-analysis-meta" data-state={fresh ? 'fresh' : 'saved'}>Sugestão gerada em {dateTime(current.created_at)}. Confira antes de agir: a IA pode errar.</p>
        <div className="ai-analysis-body" data-testid="ai-analysis-body">
          {sections.length ? sections.map((section, index) => (
            <section key={index} className="ai-analysis-section">
              {section.heading && <h3 className="ai-analysis-title">{section.heading}</h3>}
              {section.blocks.map((block, bi) => block.kind === 'list'
                ? <ul key={bi} className="ai-analysis-list">{block.items.map((item, i) => <li key={i}>{item}</li>)}</ul>
                : <p key={bi} className="ai-analysis-text">{block.text}</p>)}
            </section>
          )) : <p className="ai-analysis-text muted">A análise não retornou observações.</p>}
        </div>
      </>}
      <div className="ai-analysis-actions"><BusyButton ref={analyzeBtn} className="btn primary btn-wrap" busy={busy} busyLabel="Analisando…" aria-disabled={busy} disabled={!saved.data && !saved.error} onClick={analyze}>
        {current ? 'Analisar de novo' : 'Analisar agora'}</BusyButton></div>
    </div>
  </Modal>;
}

export function Sessions() {
  const s = useApi<R[]>('/admin/sessions', 5000);
  const inc = useApi<R[]>('/admin/incidents');
  const all = useApi<R[]>('/admin/incidents?open_only=false');
  const cloudInc = useApi<R[]>('/admin/incidents/cloud');
  const solutions = useApi<R[]>('/admin/incidents/solutions');
  const aiOn = Boolean(useApi<{ enabled: boolean }>('/admin/incidents/ai-status').data?.enabled);
  const [analysis, setAnalysis] = useState<{ id: string; label: string } | null>(null);
  const aiButton = (r: R) => aiOn && <DropdownActions label={`Ações do incidente ${String(r.id)}`} actions={[{ id: 'analysis', label: 'Analisar com a IA', execute: () => setAnalysis({ id: String(r.id), label: String(r.description) }) }]} />;
  const { me } = useAuth();
  const canPropose = !!me?.roles.some((role) => role === 'admin' || role === 'superadmin');
  const isSuper = !!me?.roles.includes('superadmin');
  const resolved = all.data ? all.data.filter((r) => r.resolved_at) : null;
  const { run, msg, busy } = useAction();
  const [suggesting, setSuggesting] = useState('');
  const [ask, askDialog] = useAsk();
  const [i, setI] = useState({ description: '', kind: '', reservationId: '' });
  const [tried, setTried] = useState(false);
  const [registering, setRegistering] = useState(false);
  // Botão "Ver incidente" do popup (card 501): busca a lista de novo (quem já está na tela tem a antiga),
  // destaca a linha e rola até ela depois que as sessões, acima, carregarem.
  const wanted = useSearchParams()?.get('incidente');
  const [highlight, setHighlight] = useState<string | null>(null);
  const reloadOpen = inc.reload;
  const reloadAll = all.reload;
  useEffect(() => {
    if (!wanted) return;
    setHighlight(wanted);
    void reloadOpen();
    void reloadAll();
  }, [wanted, reloadOpen, reloadAll]);
  const sessionsLoaded = !!s.data;
  const highlightListed = !!all.data?.some((r) => String(r.id) === highlight);
  useEffect(() => {
    if (!sessionsLoaded || window.location.hash !== '#incidentes') return;
    (document.querySelector('#incidentes mark') ?? document.getElementById('incidentes'))?.scrollIntoView({ block: 'center' });
    // Consumido: recarregar a página não repete, e outro aviso do mesmo incidente volta a buscar.
    if (highlightListed && window.location.search) window.history.replaceState(null, '', window.location.pathname + window.location.hash);
  }, [sessionsLoaded, highlight, highlightListed]);
  const describe = (r: R) => String(r.id) === highlight ? <mark>{String(r.description)}</mark> : String(r.description);
  const [res, setRes] = useState<{ id: string; label: string; compensation: string; notes: string; ownerRental: boolean; fault: string; ownerCents: string } | null>(null);
  const [confirm, confirmDialog] = useConfirm();
  return (
    <div className="stack">
      <AdminHeader eyebrow="Operação" title="Sessões ativas e incidentes" />
      {msg}
      <section className="card"><h2>Sessões ativas</h2><DataTable rows={s.data} error={s.error?.message} empty="Nenhuma sessão ativa." cols={[['Jogador', (r) => String(r.username)], ['Jogo / console', (r) => `${r.title} · ${r.console_name}`],
        ['Término', (r) => time(String(r.contract_ends_at))], ['Entrada', (r) => INPUT_LABEL[String(r.input_device)] || '—'], ['Método', (r) => adapterMethodLabel(r.adapter_method ? String(r.adapter_method) : null)],
        ['', (r) => <DropdownActions label={`Ações da sessão de ${String(r.username)}`} actions={[
          { id: 'terminate', label: 'Encerrar', execute: async () => {
            const reason = await ask({ title: `Encerrar a sessão de ${String(r.username)}?`, label: 'Justificativa do encerramento', danger: true, confirm: 'Encerrar sessão', minLength: 5, message: 'O controle é revogado na hora, sem compensação. Use "Falha → compensar" se o problema foi da plataforma.' });
            if (reason) run(async () => { await post(`/admin/sessions/${r.id}/terminate`, { reason, compensation: 'none' }); s.reload(); }, 'Sessão encerrada.');
          } },
          { id: 'failure', label: 'Falha → compensar', execute: async () => {
            const reason = await ask({ title: 'Encerrar por falha operacional?', label: 'Descreva a falha', confirm: 'Encerrar e compensar', minLength: 5, message: 'A sessão é encerrada, um incidente é aberto e fica registrada compensação por reembolso ao cliente.' });
            if (reason) run(async () => { await post(`/admin/sessions/${r.id}/terminate`, { reason, compensation: 'refund' }); s.reload(); inc.reload(); }, 'Encerrada por falha; incidente aberto.');
          } },
        ]} />]]} /></section>
      {askDialog}
      <section className="card stack" id="incidentes"><h2>Incidentes</h2>
        <FilterBar onSubmit={(e) => {
          e.preventDefault();
          setTried(true);
          if (!i.kind || !i.description.trim()) return;
          run(async () => {
            setRegistering(true);
            try {
              await post('/admin/incidents', { description: i.description, kind: i.kind, reservation_id: i.reservationId || null });
              setI({ description: '', kind: '', reservationId: '' });
              setTried(false);
              inc.reload();
            } finally { setRegistering(false); }
          }, 'Incidente registrado.');
        }}>
          <Field label="Tipo de incidente" required error={tried && !i.kind ? 'Escolha o tipo do incidente.' : undefined}>
            <select value={i.kind} onChange={(e) => setI({ ...i, kind: e.target.value })}><option value="">Selecione</option><option value="console_failure">Falha de console</option><option value="stream_failure">Falha de stream</option><option value="agent_offline">Agente offline</option><option value="platform_delay">Atraso da plataforma</option><option value="other">Outro</option></select></Field>
          <Field label="Reserva afetada"><select value={i.reservationId} onChange={(e) => setI({ ...i, reservationId: e.target.value })}>
            <option value="">Sem reserva associada</option>
            {s.data?.map((item) => <option key={String(item.id)} value={String(item.reservation_id)}>{String(item.code)} · {String(item.console_name)}</option>)}
          </select></Field>
          <div className="filter-wide"><Field label="Descrição do incidente" required error={tried && !i.description.trim() ? 'Descreva o que aconteceu.' : undefined}>
            <input value={i.description} onChange={(e) => setI({ ...i, description: e.target.value })} /></Field></div>
          <BusyButton type="submit" className="btn btn-wrap" busy={registering} busyLabel="Registrando…" disabled={busy}>Registrar</BusyButton></FilterBar>
        <DataTable limit={5} rows={inc.data} error={inc.error?.message} empty="Nenhum incidente aberto." cols={[['Tipo', (r) => INCIDENT_LABEL[String(r.kind)] || String(r.kind)], ['Console', (r) => String(r.console_name || '—')], ['Descrição', (r) => <span className="incident-desc">{describe(r)}</span>],
          ['Desde', (r) => dateTime(String(r.started_at))], ['', (r) => <DropdownActions label={`Ações do incidente ${String(r.id)}`} actions={[
            { id: 'resolve', label: 'Resolver', execute: () => setRes({ id: String(r.id), label: String(r.description), compensation: 'none', notes: '', ownerRental: Boolean(r.owner_rental), fault: '', ownerCents: '' }) },
            ...(aiOn ? [{ id: 'analysis', label: 'Analisar com a IA', execute: () => setAnalysis({ id: String(r.id), label: String(r.description) }) }] : []),
          ]} />]]} />
      </section>
      <section className="card stack incidents-resolved"><h2>Histórico de incidentes resolvidos</h2>
        <DataTable limit={5} rows={resolved} empty="Nenhum incidente resolvido ainda." cols={[
          ['Tipo', (r) => INCIDENT_LABEL[String(r.kind)] || String(r.kind)], ['Console', (r) => String(r.console_name || '—')],
          ['Descrição', (r) => <span className="small incident-desc" style={{ display: 'block', maxWidth: 360 }}>{String(r.description)}</span>],
          ['Aberto em', (r) => dateTime(String(r.started_at))], ['Resolvido em', (r) => dateTime(String(r.resolved_at))],
          ['Duração', (r) => minutesLabel(Math.max(1, Math.round((new Date(String(r.resolved_at)).getTime() - new Date(String(r.started_at)).getTime()) / 60000)))],
          ['Compensação', (r) => <span className={`pill ${r.compensation === 'refund' ? 'amber' : r.compensation && r.compensation !== 'none' ? 'purple' : ''}`}>{COMPENSATION[String(r.compensation || 'none')]?.label || String(r.compensation)}</span>],
          ['Observações', (r) => <span className="small muted incident-desc" style={{ display: 'block', maxWidth: 280 }}>{String(r.compensation_notes || '—')}</span>],
          ...(aiOn ? [['', aiButton] as [string, (r: R) => React.ReactNode]] : [])]} />
      </section>
      <section className="card stack"><h2>Incidentes de abertura cloud (PS5)</h2>
        <DataTable limit={5} rows={cloudInc.data} error={cloudInc.error?.message} empty="Nenhum incidente de abertura cloud." cols={[
          ['Data', (r) => dateTime(String(r.created_at))],
          ['Reserva', (r) => String(r.reservation_code || '—')],
          ['Console', (r) => String(r.console_name || '—')],
          ['Jogo', (r) => String(r.game_title || '—')],
          ['Motivo', (r) => String(r.reason || '—')],
          ['Regra', (r) => String(r.rule || '—')],
          ['Tentativa', (r) => String(r.attempt ?? '—')],
          ['Desfecho', (r) => <StatusPill status={String(r.outcome)} map={{ paused: 'Pausado', failed: 'Falhou' }} tone={r.outcome === 'failed' ? 'red' : 'amber'} />],
          ['Solução aprovada', (r) => r.solution_guidance
            ? <span className="small incident-desc" style={{ display: 'block', maxWidth: 320 }}>{String(r.solution_guidance)}</span>
            : canPropose
              ? <BusyButton compact busy={suggesting === String(r.id)} busyLabel="Enviando…" className="btn sm btn-wrap" disabled={suggesting !== ''} onClick={async () => {
                const guidance = await ask({ title: `Sugerir solução para ${String(r.game_title || 'o jogo')}`, label: 'Orientação para a equipe', minLength: 5, confirm: 'Enviar para aprovação',
                  message: `Motivo: ${String(r.reason || '—')}${r.rule ? ` · Regra: ${String(r.rule)}` : ''}. A orientação só aparece nos próximos incidentes depois de aprovada por um superadministrador.` });
                if (guidance) run(async () => {
                  setSuggesting(String(r.id));
                  try {
                    await post('/admin/incidents/solutions', { game_id: r.game_id, reason: r.reason, rule: r.rule || '', guidance });
                    solutions.reload();
                  } finally { setSuggesting(''); }
                }, 'Solução enviada para aprovação.');
              }}>Sugerir solução</BusyButton>
              : <span className="small muted">—</span>],
        ]} />
      </section>
      <section className="card stack"><h2>Soluções para incidentes de abertura</h2>
        <p className="small muted" style={{ margin: 0 }}>Uma orientação aprovada por jogo, motivo e regra aparece na tabela acima nos próximos incidentes iguais.</p>
        <DataTable limit={5} rows={solutions.data} error={solutions.error?.message} empty="Nenhuma solução cadastrada." cols={[
          ['Jogo', (r) => String(r.game_title || '—')],
          ['Motivo', (r) => String(r.reason || '—') + (r.rule ? ` · ${String(r.rule)}` : '')],
          ['Orientação', (r) => <span className="small incident-desc" style={{ display: 'block', maxWidth: 360 }}>{String(r.guidance)}</span>],
          ['Situação', (r) => <StatusPill status={String(r.status)} map={{ pending: 'Pendente', approved: 'Aprovada', retired: 'Aposentada' }} tone={r.status === 'approved' ? 'green' : r.status === 'pending' ? 'amber' : 'gray'} />],
          ['', (r) => isSuper && (r.status === 'pending' || r.status === 'approved') ? <DropdownActions label={`Ações da solução ${String(r.id)}`} disabled={busy} actions={[
            r.status === 'pending'
              ? { id: 'approve', label: 'Aprovar', execute: () => run(async () => { await post(`/admin/incidents/solutions/${r.id}/approve`, {}); solutions.reload(); cloudInc.reload(); }, 'Solução aprovada.') }
              : { id: 'retire', label: 'Aposentar', execute: () => run(async () => { await post(`/admin/incidents/solutions/${r.id}/retire`, {}); solutions.reload(); cloudInc.reload(); }, 'Solução aposentada.') },
          ]} /> : null],
        ]} />
      </section>
      {analysis && <IncidentAnalysis incident={analysis} onClose={() => setAnalysis(null)} />}
      {res && (
        <Modal title="Resolver incidente" onClose={() => setRes(null)}>
          <div className="stack">
            <p className="small muted" style={{ margin: 0 }}>{res.label}</p>
            {res.ownerRental && <Field label="Causa" required>
              <select value={res.fault} onChange={(e) => setRes({ ...res, fault: e.target.value })}>
                <option value="">Selecione</option><option value="renter">Locatário</option><option value="console">Proprietário ou console</option>
              </select>
            </Field>}
            {res.ownerRental && res.fault === 'console' && <Field label="Parcela aprovada em centavos" hint="Em branco, aplica a parcela definida na reserva.">
              <input type="number" min={0} step={1} value={res.ownerCents} onChange={(e) => setRes({ ...res, ownerCents: e.target.value })} />
            </Field>}
            {res.fault === 'renter' ? <p>O cliente recebe o estorno integral e o proprietário fica sem repasse.</p> : <>
            <Field label="Compensação ao cliente" required>
              <select value={res.compensation} onChange={(e) => setRes({ ...res, compensation: e.target.value })}>
                {Object.entries(COMPENSATION).map(([k, v]) => <option key={k} value={k}>{v.label}</option>)}</select></Field>
            <p className="small dim" style={{ margin: 0 }}>{COMPENSATION[res.compensation].hint}</p></>}
            <Field label="Justificativa da decisão" required={res.ownerRental || res.compensation !== 'none'}>
              <textarea maxLength={1000} value={res.notes} onChange={(e) => setRes({ ...res, notes: e.target.value })} /></Field>
            <div className="row">
              <BusyButton shared busy={busy} busyLabel="Salvando…" className={`btn ${res.compensation === 'refund' ? 'danger' : 'primary'}`} disabled={busy} onClick={async () => {
                const ok = await run(async () => {
                  need(!res.ownerRental || res.fault, 'Informe a causa do incidente.');
                  need((!res.ownerRental && res.compensation === 'none') || res.notes.trim().length >= 5, 'Justifique a decisão (mínimo 5 caracteres).');
                  const send = (confirmed: boolean) => post<{ ok: boolean; message?: string }>(`/admin/incidents/${res.id}/resolve`, {
                    compensation: res.compensation, compensation_notes: res.notes.trim(),
                    owner_fault: res.fault || null,
                    owner_approved_cents: res.fault === 'console' && res.ownerCents ? Number(res.ownerCents) : null,
                    confirm_active_session: confirmed,
                  });
                  let result: { ok: boolean; message?: string };
                  try { result = await send(false); }
                  catch (e) {
                    if (!(e instanceof ApiError) || e.code !== NEEDS_CONFIRMATION) throw e;
                    if (!await confirm({ ...LIVE_REFUND, message: <LiveRefundNotice session={e.data.session as LiveSession} justification={res.notes.trim()} /> })) return false;
                    result = await send(true);
                  }
                  need(result.ok, result.message || 'O incidente permanece aberto.');
                  inc.reload(); all.reload(); return true;
                });
                if (ok) { toast('ok', 'Incidente resolvido.'); setRes(null); }
              }}>Resolver incidente</BusyButton>
              <button className="btn" onClick={() => setRes(null)}>Voltar</button>
            </div>
          </div>
        </Modal>)}
      {confirmDialog}
    </div>
  );
}

export function Channels() {
  const deletion = useDelete();
  const ch = useApi<R[]>('/admin/channels');
  const games = useApi<{ id: string; title: string }[]>('/admin/games').data;
  const consoles = useApi<{ id: string; name: string }[]>('/admin/consoles').data;
  const EMPTY = { provider: 'twitch', channel_name: '', external_url: '', console_id: '', game_id: '', privacy_mask_enabled: true, notes: '' };
  const [f, setF] = useState(EMPTY);
  const [editing, setEditing] = useState<string | null>(null);
  const { run, msg } = useAction();
  const { isActing, act } = useActing();
  const [saving, setSaving] = useState(false);
  function edit(r: R) {
    setF({ provider: String(r.provider || 'twitch'), channel_name: String(r.channel_name || ''), external_url: String(r.external_url || ''),
      console_id: String(r.console_id || ''), game_id: String(r.game_id || ''), privacy_mask_enabled: r.privacy_mask_enabled !== false, notes: String(r.notes || '') });
    setEditing(String(r.id));
  }
  function stopEditing() { setEditing(null); setF(EMPTY); }
  return (
    <div className="stack">
      <AdminHeader eyebrow="Operação" title="Transmissões públicas" subtitle="Somente espectadores. Nunca exiba credenciais, telas de compra/configuração ou dados pessoais." />
      {msg}
      {deletion.dialog}
      <NewRecord title="Nova transmissão" editingTitle={editing ? 'Editar transmissão' : undefined} onClose={stopEditing}>{(close) => <><div className="grid3">
        <Field label="Plataforma"><select value={f.provider} onChange={(e) => setF({ ...f, provider: e.target.value })}><option value="twitch">Twitch</option><option value="kick">Kick</option><option value="external">Link externo</option></select></Field>
        {f.provider === 'external' ? <Field label="URL https"><input maxLength={500} value={f.external_url} onChange={(e) => setF({ ...f, external_url: e.target.value })} /></Field>
          : <Field label="Nome do canal"><input value={f.channel_name} onChange={(e) => setF({ ...f, channel_name: e.target.value })} /></Field>}
        <Field label="Console"><select value={f.console_id} onChange={(e) => setF({ ...f, console_id: e.target.value })}><option value="">—</option>{consoles?.map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}</select></Field>
        <Field label="Jogo"><select value={f.game_id} onChange={(e) => setF({ ...f, game_id: e.target.value })}><option value="">—</option>{games?.map((g) => <option key={g.id} value={g.id}>{g.title}</option>)}</select></Field>
        <Switch className="field-switch" label="Máscara/corte de telas sensíveis ativo" checked={f.privacy_mask_enabled} onChange={(privacy_mask_enabled) => setF({ ...f, privacy_mask_enabled })} /></div>
        <Field label="Observações (opcional)"><input maxLength={500} value={f.notes} onChange={(e) => setF({ ...f, notes: e.target.value })} /></Field>
        <BusyButton busy={saving} busyLabel="Salvando…" className="btn primary" disabled={saving} onClick={() => run(async () => {
          need(Boolean(f.console_id || f.game_id), 'Escolha um console ou um jogo.');
          need(f.provider === 'external' ? /^https:\/\/\S+$/.test(f.external_url) : f.channel_name.trim().length > 0,
            f.provider === 'external' ? 'Informe uma URL começando com https://.' : 'Informe o nome do canal.');
          const body = { ...f, console_id: f.console_id || null, game_id: f.game_id || null,
            channel_name: f.provider === 'external' ? null : f.channel_name.trim(), external_url: f.provider === 'external' ? f.external_url.trim() : null };
          setSaving(true);
          try {
            if (editing) await patch(`/admin/channels/${editing}`, body);
            else await post('/admin/channels', body);
          } finally { setSaving(false); }
          ch.reload(); close();
        }, editing ? 'Transmissão atualizada.' : 'Canal cadastrado.')}>{editing ? 'Salvar alterações' : 'Cadastrar'}</BusyButton></>}</NewRecord>
      <section className="card"><h2>Transmissões</h2><DataTable limit={5} rows={ch.data} error={ch.error?.message} cols={[['Plataforma', (r) => PROVIDER_LABEL[String(r.provider)] || String(r.provider)], ['Canal', (r) => String(r.channel_name || r.external_url)], ['Console / jogo', (r) => [r.console_name, r.game_title].filter(Boolean).join(' · ')],
        ['Aparece no site?', (r) => { const issues = (r.issues as string[]) || []; const shown = (r.shown_on as string[]) || [];
          return issues.length ? <div className="stack" style={{ gap: 4 }}>{shown.length > 0 && <span className="pill amber">parcial: {shown.join(', ')}</span>}
            {!shown.length && <span className="pill red">não aparece</span>}<ul className="small" style={{ margin: 0, paddingLeft: 16 }}>{issues.map((x) => <li key={x}>{x}</li>)}</ul></div>
            : <span className="pill green">sim — {shown.join(', ')}</span>; }],
        ['Status', (r) => <BusyControl busy={isActing(String(r.id))} label="Salvando…">{(working) => <select className="btn sm" value={String(r.status)} disabled={working} onChange={(e) => { const status = e.target.value; void act(String(r.id), () => run(async () => { await patch(`/admin/channels/${r.id}`, { status }); await ch.reload(); })); }}><option value="offline">offline</option><option value="live">ao vivo</option><option value="disabled">desativado</option></select>}</BusyControl>],
        ['', (r) => <DropdownActions label={`Ações do canal ${String(r.channel_name || r.external_url)}`} actions={[
          { id: 'edit', label: 'Editar', execute: () => edit(r) },
          { id: 'delete', label: 'Excluir', execute: () => deletion.remove(`/admin/channels/${r.id}`, 'Excluir canal?', (request) => run(async () => { await request(); ch.reload(); }, 'Removido.')) },
        ]} />]]} /></section>
    </div>
  );
}
