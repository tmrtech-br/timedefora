'use client';
import Link from 'next/link';
import { useEffect, useRef, useState } from 'react';
import { Alert, Field, Modal, StatusPill } from '@/components/ui';
import AdminHeader from './AdminHeader';
import ConsoleProfileReviews from './ConsoleProfileReviews';
import { patch, post } from '@/lib/api';
import { dateTime, money } from '@/lib/format';
import { useApi } from '@/lib/hooks';
import { useAuth } from '@/lib/auth';
import { DataTable, useAction } from './common';
import { GameSummary, type Game } from './Games';
import LaunchScripts from '@/components/LaunchScripts';
import { CalendarClock, Check, CircleDashed, Eye, Gamepad2, Gavel, LayoutGrid, Loader2, Network, Radio, UserRound } from 'lucide-react';

type Window = { id: string; game_id: string; status: string; starts_at: string; ends_at: string; title: string; game_status: string; slug: string;
  cover_url: string | null; banner_url: string | null; short_description: string; age_rating: string | null; min_minutes: number; max_minutes: number };
type Conn = { method?: string; network_route?: string; console_identifier?: string | null; resolution?: string; fps?: number; bitrate_kbps?: number;
  standby_after_session?: boolean; keep_awake_minutes?: number };
type Hour = { weekday: number; opens_at: string; closes_at: string };
const DAYS = ['Dom', 'Seg', 'Ter', 'Qua', 'Qui', 'Sex', 'Sáb'];
const PSN_STATUS: Record<string, string> = { pending: 'login Sony pendente — o proprietário ainda não conectou', linked: 'conectada', expired: 'expirada', error: 'com erro', disabled: 'desativada' };
type Review = {
  id: string; code: string; name: string; model: string; location: string; description: string; is_published: boolean; platform_code: string;
  status: 'submitted' | 'changes_pending'; notes: string; submitted_at: string | null; approved_at: string | null;
  pending: { rate?: { min_minutes: number; max_minutes: number; rate_unit: string; rate_cents: number }; connection?: Conn; hours?: Hour[] };
  owner_name: string | null; psn_status: string | null; current_method: string | null; current_route: string | null; current_resolution: string | null;
  current_fps: number | null; current_bitrate: number | null; validated_at: string | null; hours: Hour[];
  agent_id: string | null; agent_name: string | null; owner_username: string; owner_email: string;
  psn_label: string | null; psn_online_id: string | null;
  min_minutes: number | null; max_minutes: number | null; rate_unit: string | null; rate_cents: number | null; windows: Window[];
};
const REVIEW_STATUS: Record<string, string> = { submitted: 'Em análise', changes_pending: 'Proprietário editando' };
const rateText = (r: { min_minutes: number | null; max_minutes: number | null; rate_unit: string | null; rate_cents: number | null }) =>
  r.rate_cents == null ? '—' : `${money(r.rate_cents)} por ${r.rate_unit === 'hour' ? 'hora' : 'minuto'} · ${r.min_minutes} a ${r.max_minutes} min`;

function GameReview({ id, title, onClose, onPublished }: { id: string; title: string; onClose: () => void; onPublished: () => void }) {
  const game = useApi<Game>(`/admin/games/${id}`);
  const { run, msg, busy } = useAction();

  return <Modal title={`Cadastro de ${title}`} onClose={onClose} allowEscape>
    <div className="stack">
      {msg}
      {game.error && <p className="small err" role="alert">{game.error.message}</p>}
      {game.data && <><GameSummary game={game.data} />
        {game.data.status !== 'published' && <div className="row">
          <button className="btn primary" disabled={busy} onClick={() => run(async () => {
            await patch(`/admin/games/${id}`, { status: 'published' });
            await game.reload(); onPublished();
          }, 'Jogo publicado.')}>Publicar jogo</button>
          <Link className="btn" href={`/admin/jogos?jogo=${id}`}>Editar cadastro e licença</Link>
        </div>}</>}
    </div>
  </Modal>;
}

type Check = { id: string; label: string; ok: boolean; detail: string };

function reviewChecks(r: Review): Check[] {
  const conn = r.pending.connection ?? (r.current_method && r.current_method !== 'unconfigured' ? { method: r.current_method } : null);
  const usesPsn = ['PS4', 'PS5'].includes(r.platform_code);
  const draftGames = r.windows.filter((w) => w.game_status !== 'published').length;
  const rate = r.pending.rate ?? (r.rate_cents != null ? r : null);
  return [
    { id: 'sent', label: 'Enviado para análise', ok: r.status === 'submitted', detail: r.status === 'submitted' ? (r.submitted_at ? dateTime(r.submitted_at) : 'Enviado') : 'Proprietário ainda editando' },
    { id: 'connection', label: 'Conexão configurada', ok: !!conn, detail: conn ? 'Remote Play definido' : 'Falta configurar a conexão' },
    ...(usesPsn ? [{ id: 'psn', label: 'Conta PSN conectada', ok: r.psn_status === 'linked', detail: r.psn_label ? (PSN_STATUS[r.psn_status ?? ''] ?? r.psn_status ?? '—') : 'Conta não vinculada' }] : []),
    { id: 'games', label: 'Jogos vinculados', ok: r.windows.length > 0, detail: r.windows.length ? `${r.windows.length} período(s)` : 'Nenhum jogo vinculado' },
    { id: 'published', label: 'Jogos publicados', ok: r.windows.length > 0 && draftGames === 0, detail: draftGames ? `${draftGames} jogo(s) aguardando publicação` : 'Todos publicados' },
    { id: 'rate', label: 'Tarifa definida', ok: !!rate, detail: rate ? rateText(rate as Review) : 'Sem tarifa' },
    { id: 'agent', label: 'Agente vinculado', ok: !!r.agent_id, detail: r.agent_name ?? 'Escolha o agente ao aprovar' },
  ];
}

function ProgressRing({ value, total }: { value: number; total: number }) {
  const C = 2 * Math.PI * 32;
  return <div className="rv-ring" aria-label={`${value} de ${total} itens validados`}>
    <svg viewBox="0 0 78 78"><defs><linearGradient id="rv-grad" x1="0" x2="1"><stop offset="0" stopColor="#9b2ff0" /><stop offset="1" stopColor="#00a888" /></linearGradient></defs>
      <circle className="bg" cx="39" cy="39" r="32" /><circle className="fg" cx="39" cy="39" r="32" strokeDasharray={`${(value / Math.max(1, total)) * C} ${C}`} /></svg>
    <b>{value}/{total}</b>
  </div>;
}

type AgentProjection = {
  id: string;
  name: string;
  max_simultaneous_consoles: number;
  peak: number;
  projected_peak: number;
  suggestions: { starts_at: string; ends_at: string }[];
  conflicts: { starts_at: string; ends_at: string; consoles: string[] }[];
};

function ReviewCard({ r, agents, onDone, superadmin }: { r: Review; agents: { id: string; name: string }[]; onDone: () => void; superadmin: boolean }) {
  const [agent, setAgent] = useState(r.agent_id || '');
  const [notes, setNotes] = useState('');
  const [viewing, setViewing] = useState<Window | null>(null);
  const [tab, setTab] = useState<'summary' | 'games' | 'hours' | 'decision'>('summary');
  const { run, msg, busy } = useAction();
  const projections = useApi<AgentProjection[]>(tab === 'decision' ? `/admin/owner-reviews/${r.id}/agent-capacity` : null);
  const selected = projections.data?.find(item => item.id === agent);
  const allFull = projections.data?.length && projections.data.every(item => item.conflicts.length);
  const draftGames = r.windows.filter((w) => w.game_status !== 'published');
  const psnPending = ['PS4', 'PS5'].includes(r.platform_code) && r.psn_status !== 'linked';
  const checks = reviewChecks({ ...r, agent_id: agent || r.agent_id, agent_name: agents.find((a) => a.id === agent)?.name ?? r.agent_name });
  const done = checks.filter((c) => c.ok).length;
  const cn = r.pending.connection ?? (r.current_method && r.current_method !== 'unconfigured'
    ? { method: r.current_method, network_route: r.current_route ?? undefined, resolution: r.current_resolution ?? undefined, fps: r.current_fps ?? undefined, bitrate_kbps: r.current_bitrate ?? undefined } as Conn : null);
  const hours = r.pending.hours ?? r.hours;
  const TABS = [['summary', 'Resumo', LayoutGrid], ['games', 'Jogos', Gamepad2, r.windows.length], ['hours', 'Horários', CalendarClock], ['decision', 'Decisão', Gavel]] as const;
  return (
    <div className="rv">
      {msg}
      {viewing && <GameReview id={viewing.game_id} title={viewing.title} onClose={() => setViewing(null)} onPublished={onDone} />}
      <header className="rv-hero">
        <span className="rv-hero-icon"><Gamepad2 size={30} aria-hidden /></span>
        <div><h3>{r.name}</h3>
          <p>{r.code} · {r.platform_code} · {r.approved_at ? 'Alteração de console aprovado' : 'Console novo'}</p>
          <div className="row" style={{ marginTop: 8 }}><StatusPill status={r.status} map={REVIEW_STATUS} />
            {r.submitted_at && <span className="pill">Enviado {dateTime(r.submitted_at)}</span>}
            {r.approved_at && <span className={`pill ${r.is_published ? 'green' : 'amber'}`}>{r.is_published ? 'No ar' : 'Fora do ar'}</span>}</div></div>
        <ProgressRing value={done} total={checks.length} />
      </header>
      <div className="rv-checks">{checks.map((c, i) => <div key={c.id} className={`rv-check ${c.ok ? 'ok' : 'todo'}`} style={{ '--i': i } as React.CSSProperties}>
        <span>{c.ok ? <Check size={15} aria-hidden /> : <CircleDashed size={15} aria-hidden />}</span>
        <div>{c.label}<small>{c.detail}</small></div></div>)}</div>
      <div className="rv-tabs" role="tablist">{TABS.map(([id, label, Icon, count]) =>
        <button key={id} type="button" role="tab" aria-selected={tab === id} onClick={() => setTab(id)}>
          <Icon size={15} aria-hidden />{label}{count != null && <span className="pill">{count}</span>}</button>)}</div>

      {tab === 'summary' && <div className="rv-panel" role="tabpanel"><div className="rv-cards">
        <section className="rv-card" style={{ '--i': 0 } as React.CSSProperties}><h4><UserRound size={16} aria-hidden />Proprietário</h4><dl>
          <div><dt>Nome</dt><dd>{r.owner_name || '—'}</dd></div><div><dt>Usuário</dt><dd>{r.owner_username}</dd></div><div><dt>E-mail</dt><dd>{r.owner_email}</dd></div>
        </dl></section>
        <section className="rv-card" style={{ '--i': 1 } as React.CSSProperties}><h4><Gamepad2 size={16} aria-hidden />Console</h4><dl>
          <div><dt>Modelo</dt><dd>{r.model || '—'}</dd></div><div><dt>Local</dt><dd>{r.location || '—'}</dd></div>
          {r.description && <div><dt>Observações</dt><dd>{r.description}</dd></div>}
        </dl></section>
        <section className="rv-card" style={{ '--i': 2 } as React.CSSProperties}><h4><Radio size={16} aria-hidden />Conexão e transmissão
          {r.pending.connection && r.approved_at && <span className="pill amber">alteração pedida</span>}</h4>
          {cn ? <dl>
            <div><dt>Método</dt><dd>Remote Play {cn.network_route === 'internet_psn' ? 'pela internet (PSN)' : cn.network_route ? `(${cn.network_route})` : ''}</dd></div>
            <div><dt>Identificação</dt><dd>{cn.console_identifier || '—'}</dd></div>
            <div><dt>Transmissão</dt><dd>{[cn.resolution, cn.fps && `${cn.fps} fps`, cn.bitrate_kbps && `${cn.bitrate_kbps} kbps`].filter(Boolean).join(' · ') || '—'}</dd></div>
            {cn.keep_awake_minutes != null && <div><dt>Energia</dt><dd>{cn.standby_after_session ? 'Repouso quando ocioso' : 'Sempre ligado'} · {cn.keep_awake_minutes} min</dd></div>}
          </dl> : <p className="small muted" style={{ margin: 0 }}>Não configurada.</p>}</section>
        <section className="rv-card" style={{ '--i': 3 } as React.CSSProperties}><h4><Network size={16} aria-hidden />Conta PSN e tarifa</h4><dl>
          <div><dt>Conta PSN</dt><dd>{r.psn_label ? `${r.psn_label}${r.psn_online_id ? ` (${r.psn_online_id})` : ''}` : '—'}</dd></div>
          <div><dt>Situação</dt><dd style={{ color: r.psn_status === 'linked' ? '#8ff0b9' : '#ffd98a' }}>{PSN_STATUS[r.psn_status ?? ''] ?? r.psn_status ?? '—'}</dd></div>
          <div><dt>Tarifa atual</dt><dd>{rateText(r)}</dd></div>
          {r.pending.rate && <div><dt>Tarifa pedida</dt><dd><b>{rateText(r.pending.rate)}</b></dd></div>}
        </dl></section>
      </div></div>}

      {tab === 'games' && <div className="rv-panel" role="tabpanel">
        {r.windows.length ? <div className="rv-games">{r.windows.map((w, i) => <button key={w.id} type="button" className="rv-game" style={{ '--i': i } as React.CSSProperties}
          onClick={() => setViewing(w)} aria-label={`Ver cadastro de ${w.title}`}>
          {w.cover_url ? <img src={w.cover_url} alt="" /> : <span className="rv-noimg">sem capa</span>}
          <div><b>{w.title}</b>
            <span className="row">{w.status === 'pending_review' && <span className="pill amber">novo</span>}
              <span className={`pill ${w.game_status === 'published' ? 'green' : 'amber'}`}>{w.game_status === 'published' ? 'jogo publicado' : 'jogo pendente'}</span></span>
            <span className="muted">{dateTime(w.starts_at)} – {dateTime(w.ends_at)}</span>
            <span className="dim">{w.age_rating ? `Classificação ${w.age_rating}` : 'Sem classificação'} · {w.min_minutes}–{w.max_minutes} min</span>
          </div>
        </button>)}</div> : <p className="small muted">Nenhum período.</p>}
        {draftGames.length > 0 && <Alert inline kind="warn">Clique nos jogos pendentes para conferir as artes e publicar.</Alert>}
      </div>}

      {tab === 'hours' && <div className="rv-panel" role="tabpanel">
        {r.pending.hours && r.approved_at && <span className="pill amber">alteração pedida</span>}
        <div className="rv-week">{DAYS.map((d, weekday) => {
          const slot = hours.filter((h) => h.weekday === weekday);
          const on = !hours.length || slot.length > 0;
          return <div key={d} className={on ? 'on' : ''}><b>{d}</b><small>{slot.length ? slot.map((h) => `${h.opens_at.slice(0, 5)}–${h.closes_at.slice(0, 5)}`).join(' ') : on ? 'Livre' : 'Fechado'}</small></div>;
        })}</div>
        {!hours.length && <p className="small muted" style={{ margin: 0 }}>Sem restrição de dia/horário: vale o período de cada jogo.</p>}
      </div>}

      {tab === 'decision' && <div className="rv-panel" role="tabpanel"><div className="rv-decision">
        <div className="grid2">
          <Field label="Agente que vai controlar o console" hint="A aprovação vincula o console e a conta PSN a este agente."><select value={agent} onChange={(e) => setAgent(e.target.value)} disabled={!superadmin}>
            <option value="">Selecione</option>{projections.data?.map(item => {
              const first = item.conflicts[0];
              const capacity = item.max_simultaneous_consoles;
              return <option key={item.id} value={item.id} disabled={!!first}>
                {item.name} · {first ? `lotado de ${dateTime(first.starts_at)} a ${dateTime(first.ends_at)} (${capacity}/${capacity})`
                    : `pico ${item.peak}/${capacity}, passará a ${item.projected_peak}/${capacity}`}
              </option>;
            })}</select></Field>
          <Field label="Motivo da recusa / observações" hint="Obrigatório para recusar: o proprietário vê este texto para corrigir e reenviar."><textarea maxLength={1000} value={notes} onChange={(e) => setNotes(e.target.value)} /></Field>
        </div>
        {projections.error && <Alert inline kind="error">{projections.error.message}</Alert>}
        {!!allFull && <Alert inline kind="warn">Nenhum agente tem vaga em todas as faixas. Solicite ajustes nos horários e reavalie o cadastro.</Alert>}
        {projections.data?.filter(item => item.conflicts.length).map(item => <details key={item.id}>
          <summary>{item.name} · Faixas sem capacidade</summary>
          <ul>{item.conflicts.map(span => <li key={span.starts_at}>
            {dateTime(span.starts_at)} a {dateTime(span.ends_at)} · {span.consoles.join(', ')}
          </li>)}</ul>
        </details>)}
        {r.status === 'changes_pending' && <p className="small muted" style={{ margin: 0 }}>O proprietário ainda está editando; aprove depois que ele reenviar.</p>}
        {psnPending && <p className="small muted" style={{ margin: 0 }}>O proprietário precisa concluir o login Sony para liberar a aprovação.</p>}
        <div className="row">
          <button className="btn primary" disabled={busy || !superadmin || r.status !== 'submitted' || !selected || !!selected.conflicts.length || !!draftGames.length || !r.windows.length || psnPending}
            onClick={() => run(async () => { await post(`/admin/owner-reviews/${r.id}/approve`, { agent_id: agent || null, notes }); onDone(); }, 'Console aprovado e agente vinculado.')}>
            <Check size={16} aria-hidden />Aprovar vínculo (agente + conta PSN)</button>
          {!!allFull && <button className="btn" disabled={busy || r.status !== 'submitted'}
            onClick={() => run(async () => {
              const available = projections.data?.flatMap(item => item.suggestions.slice(0, 1).map(
                span => `${item.name}: ${dateTime(span.starts_at)} a ${dateTime(span.ends_at)}`,
              )).slice(0, 3).join('; ');
              const suggested = 'Os agentes estão com a capacidade preenchida em parte dos horários solicitados. '
                + (available ? `Faixas com vaga para revisar: ${available}. ` : '')
                + 'Ajuste os horários e reenvie o cadastro para conferência.';
              await post(`/admin/owner-reviews/${r.id}/await-capacity`, { notes: notes.trim() || suggested });
              onDone();
            }, 'Cadastro devolvido para ajustar os horários.')}>Devolver por falta de vaga</button>}
          <button className="btn danger" disabled={busy || notes.trim().length < 5}
            onClick={() => run(async () => { await post(`/admin/owner-reviews/${r.id}/reject`, { notes }); onDone(); }, 'Ajustes solicitados ao proprietário.')}>
            Recusar com motivo</button>
        </div>
        {!superadmin && <p className="small muted" style={{ margin: 0 }}>Somente superadministradores aprovam e vinculam o agente.</p>}
      </div></div>}
    </div>
  );
}

type DetectionReview = {
  id: string;
  code: string;
  name: string;
  owner_name: string | null;
  owner_username: string;
  owner_email: string;
  games: { game_id: string; title: string; submitted_at: string }[];
};

type GameChange = { game_id: string; revision_id: string; title: string; console_name: string; submitted_at: string;
  before: Record<string, unknown>; after: Record<string, unknown> };
const CHANGE_FIELDS: Record<string, string> = { short_description: 'Frase de destaque', description: 'Descrição',
  cover_url: 'Capa', banner_url: 'Banner', trailer_url: 'Trailer', age_rating: 'Classificação etária', release_date: 'Lançamento',
  requirements: 'Requisitos', min_minutes: 'Duração mínima (min)', max_minutes: 'Duração máxima (min)',
  image_rights_notes: 'Direitos de imagem / observações', genres: 'Gêneros' };

function ChangeValue({ field, value, version }: { field: string; value: unknown; version: string }) {
  const shown = Array.isArray(value) ? value.join(', ') : String(value ?? '');
  return <div className="stack">
    {shown && ['cover_url', 'banner_url'].includes(field) && <img src={shown} alt={`${CHANGE_FIELDS[field]} — ${version}`}
      referrerPolicy="no-referrer" style={{ maxWidth: '100%', maxHeight: 180, objectFit: 'contain' }} />}
    <span style={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }}>{shown || '—'}</span>
  </div>;
}

function GameChangeDecision({ change, onDone }: { change: GameChange; onDone: () => void }) {
  const [notes, setNotes] = useState('');
  const { run, msg, busy } = useAction();
  const changed = Object.keys(CHANGE_FIELDS).filter((key) => JSON.stringify(change.before[key]) !== JSON.stringify(change.after[key]));
  const decide = (approve: boolean) => run(async () => {
    await post(`/admin/owner-reviews/game-changes/${change.game_id}/decision`, { revision_id: change.revision_id, approve, notes });
    onDone();
  }, approve ? 'Alteração aprovada.' : 'Alteração recusada.');
  return <div className="stack">
    {msg}
    <p>O jogo continua no catálogo com a versão aprovada. Esta decisão altera somente o jogo.</p>
    {changed.length === 0 && <p>Nenhum campo foi alterado.</p>}
    {changed.map((field) => <section className="card stack" key={field}>
      <h3>{CHANGE_FIELDS[field]}</h3>
      <div className="grid2"><div><h4>Antes</h4><ChangeValue field={field} value={change.before[field]} version="antes" /></div>
        <div><h4>Depois</h4><ChangeValue field={field} value={change.after[field]} version="depois" /></div></div>
    </section>)}
    <Field label="Motivo da decisão (obrigatório para recusar)"><textarea maxLength={2000} value={notes} onChange={(e) => setNotes(e.target.value)} /></Field>
    <div className="row"><button className="btn primary" disabled={busy} onClick={() => void decide(true)}>Aprovar alteração</button>
      <button className="btn danger" disabled={busy || notes.trim().length < 5} onClick={() => void decide(false)}>Recusar com motivo</button></div>
  </div>;
}

function GameChanges() {
  const changes = useApi<GameChange[]>('/admin/owner-reviews/game-changes', 20000);
  // Conserva o snapshot aberto: polling nunca troca a versão que está sendo conferida.
  const [inspecting, setInspecting] = useState<GameChange>();
  const [refreshing, setRefreshing] = useState(false);
  const refreshingRef = useRef(false);
  const [notice, setNotice] = useState<{ id: number; kind: 'ok' | 'info' | 'error'; text: string } | null>(null);
  const noticeSeq = useRef(0);

  const refreshChanges = async () => {
    if (refreshingRef.current) return;
    refreshingRef.current = true;
    setRefreshing(true);
    setNotice(null);
    try {
      const result = await changes.refresh();
      if (!result) {
        setNotice({ id: ++noticeSeq.current, kind: 'error', text: 'Atualização interrompida. Tente novamente.' });
        return;
      }
      if (!result.ok) {
        setNotice({ id: ++noticeSeq.current, kind: 'error', text: result.error.message });
        return;
      }
      const count = result.data.length;
      const text = count === 0
        ? 'Nenhuma alteração de jogo pendente.'
        : `${count} ${count === 1 ? 'alteração de jogo pendente' : 'alterações de jogo pendentes'}.`;
      setNotice({ id: ++noticeSeq.current, kind: count === 0 ? 'info' : 'ok', text });
    } finally {
      refreshingRef.current = false;
      setRefreshing(false);
    }
  };

  return <section className="card stack"><h2>Alterações de jogos para conferir</h2>
    {notice && <Alert key={notice.id} kind={notice.kind}>{notice.text}</Alert>}
    {changes.error && <Alert inline kind="error">{changes.error.message}</Alert>}
    <button type="button" className="btn" disabled={refreshing} aria-busy={refreshing || undefined} onClick={() => void refreshChanges()}>
      {refreshing ? <><Loader2 className="spin" size={16} aria-hidden />Atualizando…</> : 'Atualizar alterações'}
    </button>
    <DataTable limit={8} rows={changes.data ?? (changes.error ? [] : null)} empty="Nenhuma alteração de jogo aguardando conferência." cols={[
      ['Jogo', (r) => r.title], ['Console', (r) => r.console_name], ['Enviado em', (r) => dateTime(r.submitted_at)],
      ['Ações', (r) => <button className="btn sm primary" onClick={() => setInspecting(r)}>Conferir alteração</button>],
    ]} />
    {inspecting && <Modal title={`Alteração de ${inspecting.title}`} onClose={() => setInspecting(undefined)} allowEscape>
      <GameChangeDecision key={inspecting.revision_id} change={inspecting} onDone={() => { setInspecting(undefined); void changes.reload(); }} />
    </Modal>}
  </section>;
}

export default function OwnerReviews() {
  const list = useApi<Review[]>('/admin/owner-reviews', 20000);
  const detections = useApi<DetectionReview[]>('/admin/owner-reviews/detections', 20000);
  useEffect(() => {
    if (list.data === null && !list.error) return;
    window.dispatchEvent(new CustomEvent('lp:owner-reviews-sync', {
      detail: { data: list.data, error: !!list.error },
    }));
  }, [list.data, list.error]);
  const [query, setQuery] = useState('');
  const [status, setStatus] = useState('');
  const [opened, setOpened] = useState<string>();
  const [inspecting, setInspecting] = useState<DetectionReview>();
  const agents = useApi<{ id: string; name: string }[]>('/admin/agents').data || [];
  const { me } = useAuth();
  const superadmin = !!me?.roles.includes('superadmin');
  const normalized = query.trim().toLocaleLowerCase('pt-BR');
  const rows = list.data?.filter((r) => (!status || r.status === status) && (!normalized
    || [r.name, r.code, r.owner_name, r.owner_username, r.owner_email].some((value) => value?.toLocaleLowerCase('pt-BR').includes(normalized))));
  const selected = list.data?.find((r) => r.id === opened);
  return (
    <div className="stack">
      <AdminHeader eyebrow="Consoles" title="Aprovação de consoles" subtitle="O proprietário configura tudo. Aqui a equipe apenas confere, vincula o agente e aprova a conta PSN — ou recusa explicando o motivo." />
      <section className="card stack">
        <div className="grid2">
          <Field label="Buscar cadastro"><input type="search" placeholder="Console, código ou proprietário" value={query} onChange={(e) => setQuery(e.target.value)} /></Field>
          <Field label="Situação"><select value={status} onChange={(e) => setStatus(e.target.value)}>
            <option value="">Todas</option>
            {Object.entries(REVIEW_STATUS).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
          </select></Field>
        </div>
        <div className="row"><button className="btn" onClick={() => { void list.reload(); void detections.reload(); }}>Atualizar status</button>
          {(status || query) && <button className="btn" onClick={() => { setQuery(''); setStatus(''); }}>Limpar filtros</button>}</div>
      </section>
      {list.error && <Alert inline kind="error">{list.error.message}</Alert>}
      <section className="card"><h2>Cadastros para aprovação</h2>
        <DataTable limit={8} rows={rows ?? (list.error ? [] : null)} empty={status || normalized ? 'Nenhum cadastro corresponde aos filtros.' : 'Nenhum console aguardando análise.'} cols={[
          ['Console', (r) => <div className="review-grid-name"><span><Gamepad2 size={17} aria-hidden /></span>
            <div><b>{r.name}</b><small>{r.platform_code} · {r.approved_at ? 'Alteração' : 'Novo'}</small></div></div>],
          ['Proprietário', (r) => <div><div>{r.owner_name || r.owner_username}</div><small className="dim">{r.owner_email}</small></div>],
          ['Enviado em', (r) => r.submitted_at ? dateTime(r.submitted_at) : '—'],
          ['Situação', (r) => { const c = reviewChecks(r); const ok = c.filter((x) => x.ok).length;
            return <div className="stack" style={{ gap: 6 }}><StatusPill status={r.status} map={REVIEW_STATUS} />
              <div className="review-progress"><meter min={0} max={c.length} value={ok} aria-label="Itens validados" /><small>{ok}/{c.length}</small></div></div>; }],
          ['O que falta validar', (r) => { const todo = reviewChecks(r).filter((x) => !x.ok);
            return todo.length ? <div className="review-missing">{todo.map((x) => <span key={x.id} className="pill amber" title={x.detail}>{x.label}</span>)}</div>
              : <span className="pill green">Pronto para aprovar</span>; }],
          ['Ações', (r) => <button className="btn sm primary" aria-label={`Ver cadastro de ${r.name}`} onClick={() => setOpened(r.id)}><Eye size={14} aria-hidden />Ver</button>],
        ]} />
      </section>
      <GameChanges />
      <ConsoleProfileReviews />
      {detections.error && <Alert inline kind="error">{detections.error.message}</Alert>}
      <section className="card"><h2>Reconhecimentos de jogos para conferir</h2>
        <DataTable limit={8} rows={detections.data ?? (detections.error ? [] : null)} empty="Nenhum reconhecimento aguardando conferência." cols={[
          ['Console', (r) => <div className="review-grid-name"><span><Gamepad2 size={17} aria-hidden /></span>
            <div><b>{r.name}</b><small>{r.code}</small></div></div>],
          ['Proprietário', (r) => <div><div>{r.owner_name || r.owner_username}</div><small className="dim">{r.owner_email}</small></div>],
          ['Jogos pendentes', (r) => <div className="review-missing">{r.games.map((g) => <span key={g.game_id} className="pill amber">{g.title}</span>)}</div>],
          ['Enviado em', (r) => r.games[0]?.submitted_at ? dateTime(r.games[0].submitted_at) : '—'],
          ['Ações', (r) => <button className="btn sm primary" aria-label={`Conferir reconhecimentos de ${r.name}`} onClick={() => setInspecting(r)}><Eye size={14} aria-hidden />Conferir</button>],
        ]} />
      </section>
      {selected && <Modal title="Análise do cadastro" onClose={() => setOpened(undefined)} allowEscape>
        <ReviewCard key={selected.id} r={selected} agents={agents} superadmin={superadmin} onDone={list.reload} />
      </Modal>}
      {inspecting && <Modal title={`Reconhecimentos · ${inspecting.name}`} onClose={() => { setInspecting(undefined); void detections.reload(); }} allowEscape>
        <LaunchScripts base={`/admin/consoles/${inspecting.id}`} />
      </Modal>}
    </div>
  );
}
