'use client';
import Link from 'next/link';
import { useEffect, useId, useRef, useState } from 'react';
import { useSearchParams } from 'next/navigation';
import { Alert, Field, Loading, Modal, StatusPill } from '@/components/ui';
import AdminHeader from './AdminHeader';
import ConsoleProfileReviews from './ConsoleProfileReviews';
import { patch, post } from '@/lib/api';
import { CLOUD_STATUS_LABEL, type CloudBindingSummary } from '@/lib/ps5Cloud';
import { dateTime, moneyWithCents as money } from '@/lib/format';
import { useApi } from '@/lib/hooks';
import { useAuth } from '@/lib/auth';
import { useSeesMoney } from '@/lib/useSeesMoney';
import { DataTable, DropdownActions, useAction } from './common';
import { GameSummary, type Game } from './Games';
import LaunchScripts from '@/components/LaunchScripts';
import { CalendarClock, Check, CircleDashed, Gamepad2, Gavel, LayoutGrid, Network, Radio, UserRound } from 'lucide-react';
import { BusyButton, BusyOverlay } from '@/components/busy/Busy';
import { dailyOfferTimeline, recommendedAgents } from '@/lib/agentCapacity';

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
  cloud_binding?: CloudBindingSummary;
  min_minutes: number | null; max_minutes: number | null; rate_unit: string | null; rate_cents: number | null; windows: Window[];
};
const REVIEW_STATUS: Record<string, string> = { submitted: 'Em análise', changes_pending: 'Proprietário editando' };
type Rate = { min_minutes: number | null; max_minutes: number | null; rate_unit?: string | null; rate_cents?: number | null };
/** Card 503 (A2): sem o Financeiro a API não envia o valor; os minutos mostram que a tarifa existe. */
const hasRate = (r: Rate, seesMoney: boolean) => r.rate_cents != null || (!seesMoney && r.min_minutes != null);
const rateText = (r: Rate, seesMoney: boolean) => !hasRate(r, seesMoney) ? '—'
  : `${seesMoney ? `${money(r.rate_cents)} por ${r.rate_unit === 'hour' ? 'hora' : 'minuto'}` : 'Valor oculto'} · ${r.min_minutes} a ${r.max_minutes} min`;

function GameReview({ id, title, onClose, onPublished }: { id: string; title: string; onClose: () => void; onPublished: () => void }) {
  const game = useApi<Game>(`/admin/games/${id}`);
  const { run, msg, busy } = useAction();
  const [publishing, setPublishing] = useState(false);

  return <Modal title={`Cadastro de ${title}`} onClose={onClose} allowEscape>
    <div className="stack" style={{ minWidth: 0 }}>
      {msg}
      {game.loading && !game.data && !game.error && <Loading label="Carregando jogo…" />}
      {game.error && <p className="small err" role="alert">{game.error.message}</p>}
      {game.data && <><GameSummary game={game.data} />
        {game.data.status !== 'published' && <div className="row">
          <BusyButton busy={publishing} busyLabel="Publicando…" className="btn primary" style={{ height: 'auto', minHeight: 38, paddingBlock: 6, maxWidth: '100%', whiteSpace: 'normal' }} disabled={busy} onClick={() => run(async () => {
            setPublishing(true);
            try {
              await patch(`/admin/games/${id}`, { status: 'published' });
              await game.reload(); onPublished();
            } finally { setPublishing(false); }
          }, 'Jogo publicado.')}>Publicar jogo</BusyButton>
          <Link className="btn" style={{ height: 'auto', minHeight: 38, paddingBlock: 6, maxWidth: '100%', whiteSpace: 'normal', textAlign: 'center' }} href={`/admin/jogos?jogo=${id}`}>Editar cadastro e licença</Link>
        </div>}</>}
    </div>
  </Modal>;
}

type Check = { id: string; label: string; ok: boolean; detail: string };

function reviewChecks(r: Review, seesMoney: boolean): Check[] {
  const conn = r.pending.connection ?? (r.current_method && r.current_method !== 'unconfigured' ? { method: r.current_method } : null);
  const usesPsn = ['PS4', 'PS5'].includes(r.platform_code);
  const draftGames = r.windows.filter((w) => w.game_status !== 'published').length;
  const rate = r.pending.rate ?? (hasRate(r, seesMoney) ? r : null);
  return [
    { id: 'sent', label: 'Enviado para análise', ok: r.status === 'submitted', detail: r.status === 'submitted' ? (r.submitted_at ? dateTime(r.submitted_at) : 'Enviado') : 'Proprietário ainda editando' },
    { id: 'connection', label: 'Conexão configurada', ok: !!conn, detail: conn ? 'Remote Play definido' : 'Falta configurar a conexão' },
    ...(usesPsn ? [{ id: 'psn', label: 'Conta PSN conectada', ok: r.psn_status === 'linked', detail: r.psn_label ? (PSN_STATUS[r.psn_status ?? ''] ?? r.psn_status ?? '—') : 'Conta não vinculada' }] : []),
    ...(r.platform_code === 'PS5' ? [{
      id: 'cloud',
      label: 'Vínculo Cloud PS5',
      ok: r.cloud_binding?.status === 'active' || r.cloud_binding?.status === 'proposed' || r.cloud_binding?.status === 'approved_pending_apply',
      detail: r.cloud_binding?.display_name
        ? `${CLOUD_STATUS_LABEL[r.cloud_binding.status]} · ${r.cloud_binding.display_name}`
        : r.cloud_binding
          ? CLOUD_STATUS_LABEL[r.cloud_binding.status]
          : 'Sem vínculo Cloud',
    }] : []),
    { id: 'games', label: 'Jogos vinculados', ok: r.windows.length > 0, detail: r.windows.length ? `${r.windows.length} período(s)` : 'Nenhum jogo vinculado' },
    { id: 'published', label: 'Jogos publicados', ok: r.windows.length > 0 && draftGames === 0, detail: draftGames ? `${draftGames} jogo(s) aguardando publicação` : 'Todos publicados' },
    { id: 'rate', label: 'Tarifa definida', ok: !!rate, detail: rate ? rateText(rate, seesMoney) : 'Sem tarifa' },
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
  candidate_bands: { starts_at: string; ends_at: string; offered: number }[];
  worst_free: number | null;
  linked_consoles: number;
};

const WRAP_BTN_STYLE: React.CSSProperties = {
  height: 'auto',
  minHeight: 38,
  paddingBlock: 8,
  maxWidth: '100%',
  minWidth: 0,
  whiteSpace: 'normal',
  overflowWrap: 'anywhere',
  textAlign: 'center',
  lineHeight: 1.3,
};

const DECISION_CARD_STYLE: React.CSSProperties = {
  display: 'flex',
  flexDirection: 'column',
  gap: 10,
  minWidth: 0,
  padding: 12,
  borderRadius: 12,
  border: '1px solid var(--line)',
  background: 'rgba(255, 255, 255, .02)',
};

const hourLabel = (minute: number) => `${String(Math.floor(minute / 60)).padStart(2, '0')}:${String(minute % 60).padStart(2, '0')}`;

function ReviewCard({ r, agents, onDone, superadmin, initialTab = 'summary' }: { r: Review; agents: { id: string; name: string }[]; onDone: () => void; superadmin: boolean; initialTab?: 'summary' | 'games' }) {
  const seesMoney = useSeesMoney();
  const uid = useId();
  const [agent, setAgent] = useState(r.agent_id || '');
  const [notes, setNotes] = useState('');
  const [analysis, setAnalysis] = useState<string | null>(null);
  const [aiBusy, setAiBusy] = useState(false);
  const [linking, setLinking] = useState(false);
  const [sending, setSending] = useState<'' | 'capacity' | 'reject'>('');
  const aiBtnRef = useRef<HTMLButtonElement>(null);
  const restoreAiFocus = useRef(false);
  const [viewing, setViewing] = useState<Window | null>(null);
  const [tab, setTab] = useState<'summary' | 'games' | 'hours' | 'decision'>(initialTab);
  const { run, msg, busy } = useAction();
  useEffect(() => {
    if (!busy && !aiBusy && restoreAiFocus.current) {
      restoreAiFocus.current = false;
      const active = document.activeElement;
      if (!active || active === document.body || active.tagName === 'DIALOG') {
        aiBtnRef.current?.focus({ preventScroll: true });
      }
    }
  }, [busy, aiBusy]);
  const projections = useApi<AgentProjection[]>(tab === 'decision' ? `/admin/owner-reviews/${r.id}/agent-capacity` : null);
  const selected = projections.data?.find(item => item.id === agent);
  const allFull = projections.data?.length && projections.data.every(item => item.worst_free !== null && item.worst_free <= 0);
  const recommendations = recommendedAgents(projections.data ?? []);
  const draftGames = r.windows.filter((w) => w.game_status !== 'published');
  const psnPending = ['PS4', 'PS5'].includes(r.platform_code) && r.psn_status !== 'linked';
  const checks = reviewChecks({ ...r, agent_id: agent || r.agent_id, agent_name: agents.find((a) => a.id === agent)?.name ?? r.agent_name }, seesMoney);
  const done = checks.filter((c) => c.ok).length;
  const cn = r.pending.connection ?? (r.current_method && r.current_method !== 'unconfigured'
    ? { method: r.current_method, network_route: r.current_route ?? undefined, resolution: r.current_resolution ?? undefined, fps: r.current_fps ?? undefined, bitrate_kbps: r.current_bitrate ?? undefined } as Conn : null);
  const hours = r.pending.hours ?? r.hours;
  const TABS = [['summary', 'Resumo', LayoutGrid], ['games', 'Jogos', Gamepad2, r.windows.length], ['hours', 'Horários', CalendarClock], ['decision', 'Decisão', Gavel]] as const;
  return (
    <div className="rv" style={{ minWidth: 0 }}>
      {msg}
      {viewing && <GameReview id={viewing.game_id} title={viewing.title} onClose={() => setViewing(null)} onPublished={onDone} />}
      <header className="rv-hero">
        <span className="rv-hero-icon"><Gamepad2 size={30} aria-hidden /></span>
        <div style={{ minWidth: 0, overflowWrap: 'anywhere' }}><h3>{r.name}</h3>
          <p>{r.code} · {r.platform_code} · {r.approved_at ? 'Alteração de console aprovado' : 'Console novo'}</p>
          <div className="row" style={{ marginTop: 8 }}><StatusPill status={r.status} map={REVIEW_STATUS} />
            {r.submitted_at && <span className="pill" style={{ whiteSpace: 'normal', maxWidth: '100%' }}>Enviado {dateTime(r.submitted_at)}</span>}
            {r.approved_at && <span className={`pill ${r.is_published ? 'green' : 'amber'}`}>{r.is_published ? 'No ar' : 'Fora do ar'}</span>}</div></div>
        <ProgressRing value={done} total={checks.length} />
      </header>
      <div className="rv-checks" style={{ gridTemplateColumns: 'repeat(auto-fit, minmax(min(100%, 190px), 1fr))' }}>
        {checks.map((c, i) => <div key={c.id} className={`rv-check ${c.ok ? 'ok' : 'todo'}`} style={{ '--i': i, minWidth: 0 } as React.CSSProperties}>
          <span>{c.ok ? <Check size={15} aria-hidden /> : <CircleDashed size={15} aria-hidden />}</span>
          <div style={{ minWidth: 0, overflowWrap: 'anywhere' }}>{c.label}<small>{c.detail}</small></div></div>)}
      </div>
      <div className="rv-tabs" role="tablist" aria-label="Seções da análise" style={{ flexWrap: 'wrap', overflowX: 'visible' }}>{TABS.map(([id, label, Icon, count], idx) =>
        <button key={id} id={`${uid}-tab-${id}`} type="button" role="tab" aria-selected={tab === id} aria-controls={`${uid}-panel-${id}`}
          onClick={() => setTab(id)}
          onKeyDown={(e) => {
            if (!['ArrowRight', 'ArrowLeft', 'Home', 'End'].includes(e.key)) return;
            e.preventDefault();
            const nextIdx = e.key === 'Home' ? 0 : e.key === 'End' ? TABS.length - 1
              : (idx + (e.key === 'ArrowRight' ? 1 : -1) + TABS.length) % TABS.length;
            const nextId = TABS[nextIdx][0];
            setTab(nextId);
            document.getElementById(`${uid}-tab-${nextId}`)?.focus();
          }}>
          <Icon size={15} aria-hidden />{label}{count != null && <span className="pill">{count}</span>}</button>)}</div>

      {tab === 'summary' && <div className="rv-panel" id={`${uid}-panel-summary`} role="tabpanel" aria-labelledby={`${uid}-tab-summary`}><div className="rv-cards">
        <section className="rv-card" style={{ '--i': 0, minWidth: 0 } as React.CSSProperties}><h4><UserRound size={16} aria-hidden />Proprietário</h4><dl>
          <div><dt>Nome</dt><dd>{r.owner_name || '—'}</dd></div><div><dt>Usuário</dt><dd>{r.owner_username}</dd></div><div><dt>E-mail</dt><dd>{r.owner_email}</dd></div>
        </dl></section>
        <section className="rv-card" style={{ '--i': 1, minWidth: 0 } as React.CSSProperties}><h4><Gamepad2 size={16} aria-hidden />Console</h4><dl>
          <div><dt>Modelo</dt><dd>{r.model || '—'}</dd></div><div><dt>Local</dt><dd>{r.location || '—'}</dd></div>
          {r.description && <div><dt>Observações</dt><dd>{r.description}</dd></div>}
        </dl></section>
        <section className="rv-card" style={{ '--i': 2, minWidth: 0 } as React.CSSProperties}><h4 style={{ flexWrap: 'wrap' }}><Radio size={16} aria-hidden />Conexão e transmissão
          {r.pending.connection && r.approved_at && <span className="pill amber">alteração pedida</span>}</h4>
          {cn ? <dl>
            <div><dt>Método</dt><dd>Remote Play {cn.network_route === 'internet_psn' ? 'pela internet (PSN)' : cn.network_route ? `(${cn.network_route})` : ''}</dd></div>
            <div><dt>Identificação</dt><dd>{cn.console_identifier || '—'}</dd></div>
            <div><dt>Transmissão</dt><dd>{[cn.resolution, cn.fps && `${cn.fps} fps`, cn.bitrate_kbps && `${cn.bitrate_kbps} kbps`].filter(Boolean).join(' · ') || '—'}</dd></div>
            {cn.keep_awake_minutes != null && <div><dt>Energia</dt><dd>{cn.standby_after_session ? 'Repouso quando ocioso' : 'Sempre ligado'} · {cn.keep_awake_minutes} min</dd></div>}
          </dl> : <p className="small muted" style={{ margin: 0 }}>Não configurada.</p>}</section>
        <section className="rv-card" style={{ '--i': 3, minWidth: 0 } as React.CSSProperties}><h4><Network size={16} aria-hidden />Conta PSN e tarifa</h4><dl>
          <div><dt>Conta PSN</dt><dd>{r.psn_label ? `${r.psn_label}${r.psn_online_id ? ` (${r.psn_online_id})` : ''}` : '—'}</dd></div>
          <div><dt>Situação</dt><dd style={{ color: r.psn_status === 'linked' ? '#8ff0b9' : '#ffd98a' }}>{PSN_STATUS[r.psn_status ?? ''] ?? r.psn_status ?? '—'}</dd></div>
          {r.platform_code === 'PS5' && (
            <div><dt>Vínculo Cloud PS5</dt><dd>{r.cloud_binding?.display_name
              ? `${CLOUD_STATUS_LABEL[r.cloud_binding.status]} (${r.cloud_binding.display_name})`
              : (r.cloud_binding ? CLOUD_STATUS_LABEL[r.cloud_binding.status] : 'Sem vínculo Cloud')}</dd></div>
          )}
          <div><dt>Tarifa atual</dt><dd>{rateText(r, seesMoney)}</dd></div>
          {r.pending.rate && <div><dt>Tarifa pedida</dt><dd><b>{rateText(r.pending.rate, seesMoney)}</b></dd></div>}
        </dl></section>
      </div></div>}

      {tab === 'games' && <div className="rv-panel" id={`${uid}-panel-games`} role="tabpanel" aria-labelledby={`${uid}-tab-games`}>
        {r.windows.length ? <div className="rv-games">{r.windows.map((w, i) => <button key={w.id} type="button" className="rv-game" style={{ '--i': i, minWidth: 0 } as React.CSSProperties}
          onClick={() => setViewing(w)} aria-label={`Ver cadastro de ${w.title}`}>
          {w.cover_url ? <img src={w.cover_url} alt="" /> : <span className="rv-noimg">sem capa</span>}
          <div style={{ minWidth: 0, overflowWrap: 'anywhere', textAlign: 'left' }}><b>{w.title}</b>
            <span className="row">{w.status === 'pending_review' && <span className="pill amber">novo</span>}
              <span className={`pill ${w.game_status === 'published' ? 'green' : 'amber'}`}>{w.game_status === 'published' ? 'jogo publicado' : 'jogo pendente'}</span></span>
            <span className="muted">{dateTime(w.starts_at)} – {dateTime(w.ends_at)}</span>
            <span className="dim">{w.age_rating ? `Classificação ${w.age_rating}` : 'Sem classificação'} · {w.min_minutes}–{w.max_minutes} min</span>
          </div>
        </button>)}</div> : <p className="small muted" role="status">Nenhum período.</p>}
        {draftGames.length > 0 && <Alert inline kind="warn">Clique nos jogos pendentes para conferir as artes e publicar.</Alert>}
      </div>}

      {tab === 'hours' && <div className="rv-panel" id={`${uid}-panel-hours`} role="tabpanel" aria-labelledby={`${uid}-tab-hours`}>
        {r.pending.hours && r.approved_at && <span className="pill amber">alteração pedida</span>}
        <div className="rv-week" style={{ gridTemplateColumns: 'repeat(auto-fit, minmax(min(100%, 76px), 1fr))' }}>{DAYS.map((d, weekday) => {
          const slot = hours.filter((h) => h.weekday === weekday);
          const on = !hours.length || slot.length > 0;
          return <div key={d} className={on ? 'on' : ''} style={{ minWidth: 0, overflowWrap: 'anywhere' }}><b>{d}</b><small>{slot.length ? slot.map((h) => `${h.opens_at.slice(0, 5)}–${h.closes_at.slice(0, 5)}`).join(' ') : on ? 'Livre' : 'Fechado'}</small></div>;
        })}</div>
        {!hours.length && <p className="small muted" style={{ margin: 0 }}>Sem restrição de dia/horário: vale o período de cada jogo.</p>}
      </div>}

      {tab === 'decision' && <div className="rv-panel" id={`${uid}-panel-decision`} role="tabpanel" aria-labelledby={`${uid}-tab-decision`}><div className="rv-decision" style={{ minWidth: 0, overflowWrap: 'anywhere' }}>
        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(min(100%, 280px), 1fr))', gap: 16, alignItems: 'start', minWidth: 0 }}>
          <section aria-label="Vínculo do agente" style={DECISION_CARD_STYLE}>
            <fieldset style={{ border: 0, padding: 0, margin: 0, minWidth: 0 }}><legend>Agente que vai controlar o console</legend>
              <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(min(100%, 240px), 1fr))', gap: 12 }}>
              {projections.data?.map(item => {
                const free = item.worst_free;
                const consoleFree = item.max_simultaneous_consoles - item.linked_consoles;
                const badges = recommendations.find(recommendation => recommendation.id === item.id);
                const noOffer = item.candidate_bands.length > 0 && item.candidate_bands.every(band => band.offered === 0);
                const daily = dailyOfferTimeline(item.candidate_bands);
                const state = free === null ? 'Sem horários' : noOffer ? 'Sem oferta' : free < 0 ? 'Excesso' : free === 0 ? 'Lotado' : 'Com vaga';
                return <label key={item.id} style={{ ...DECISION_CARD_STYLE, cursor: 'pointer', borderColor: agent === item.id ? 'var(--purple)' : 'var(--line)' }}>
                  <span className="spread"><span><input type="radio" name={`${uid}-agent`} checked={agent === item.id} onChange={() => setAgent(item.id)} disabled={!superadmin} /> <b>{item.name}</b></span><span className={`pill ${noOffer || free === null ? '' : free < 0 ? 'red' : free === 0 ? 'amber' : 'green'}`}>{state}</span></span>
                  <span className="row">{badges?.bestHours && <span className="pill purple">Melhor nos horários</span>}{badges?.mostConsoleSpace && <span className="pill cyan">Mais vaga de console</span>}</span>
                  <span>Nos horários deste console, no pior momento: <b>{free === null ? 'sem oferta do console' : free < 0 ? `excesso de ${-free}` : `${free} vaga(s)`}</b></span>
                  <span aria-label={`Vagas nos horários de ${r.name}, considerando o pior dia`} style={{ display: 'flex', gap: 2, overflowX: 'auto', borderRadius: 8 }}>{daily.map(band => {
                    const left = item.max_simultaneous_consoles - band.offered;
                    const label = band.offered === 0 ? `${left} ociosa(s)` : left < 0 ? `excesso de ${-left}` : left === 0 ? 'lotado' : `${left} vaga(s)`;
                    const color = band.offered === 0 ? '#3b3b48' : left < 0 ? '#c8303f' : left === 0 ? '#e2a52e' : '#1f9d58';
                    return <span key={`${band.start}-${band.end}`} style={{ flex: `${band.end - band.start} 1 0`, minWidth: 92, padding: 6, background: color, color: left === 0 && band.offered > 0 ? '#1d1402' : '#fff', fontSize: 12, textAlign: 'center' }}>
                      {hourLabel(band.start)} – {hourLabel(band.end)}: {label}
                    </span>;
                  })}</span>
                  <span>Vaga de console: <b>{Math.max(0, consoleFree)}</b>{consoleFree < 0 && ` (${ -consoleFree } além da capacidade)`}</span>
                </label>;
              })}</div>
            </fieldset>
            {projections.loading && !projections.error && <Loading label="Carregando capacidade dos agentes…" />}
            {!projections.loading && !projections.error && projections.data?.length === 0 && <p className="small muted" role="status" style={{ margin: 0 }}>Nenhum agente cadastrado.</p>}
            {projections.error && <Alert inline kind="error">{projections.error.message}</Alert>}
            {!!allFull && <Alert inline kind="warn">Nenhum agente tem vaga em todas as faixas deste console.</Alert>}
            {selected && selected.worst_free !== null && (selected.worst_free <= 1
              ? <Alert inline kind="warn">Com este console: {dailyOfferTimeline(selected.candidate_bands).filter(b => b.offered + 1 >= selected.max_simultaneous_consoles).map(b => `${hourLabel(b.start)}–${hourLabel(b.end)}: ${b.offered + 1 > selected.max_simultaneous_consoles ? `excesso (${b.offered + 1} consoles para ${selected.max_simultaneous_consoles} vagas)` : 'lotado'}`).join('; ')}. A escolha não impede a aprovação.</Alert>
              : <Alert inline kind="ok">Com este console, o agente continua com vaga em todos os horários dele.</Alert>)}
            {projections.data?.filter(item => item.conflicts.length).map(item => <details key={item.id}
              style={{ minWidth: 0, overflowWrap: 'anywhere', padding: '8px 10px', borderRadius: 9, border: '1px solid var(--line)', background: 'rgba(15, 12, 32, .55)' }}>
              <summary style={{ cursor: 'pointer', fontWeight: 500 }}>{item.name} · Faixas sem capacidade</summary>
              <ul style={{ margin: '6px 0 0', paddingLeft: 18 }}>{item.conflicts.map(span => <li key={span.starts_at}>
                {dateTime(span.starts_at)} a {dateTime(span.ends_at)} · {span.consoles.join(', ')}
              </li>)}</ul>
            </details>)}
            {!superadmin && <p className="small muted" style={{ margin: 0 }}>Somente superadministradores aprovam e vinculam o agente.</p>}
          </section>

          <section aria-label="Observações da decisão" style={DECISION_CARD_STYLE}>
            <Field label="Motivo da recusa / observações" hint="Obrigatório para recusar: o proprietário vê este texto para corrigir e reenviar."><textarea
              style={{ width: '100%', maxWidth: '100%', minWidth: 0, minHeight: 90, boxSizing: 'border-box', resize: 'vertical' }}
              maxLength={1000} value={notes} onChange={(e) => setNotes(e.target.value)} /></Field>
          </section>
        </div>

        {superadmin && <section aria-label="Assistente de pré-análise" style={DECISION_CARD_STYLE}>
          <div className="spread" style={{ gap: '8px 12px' }}>
            <div className="row" style={{ gap: '8px 10px', minWidth: 0 }}>
              <button ref={aiBtnRef} type="button" className="btn sm"
                style={{ height: 'auto', minHeight: 32, paddingBlock: 5, maxWidth: '100%', whiteSpace: 'normal', textAlign: 'center' }}
                disabled={busy} aria-busy={aiBusy || undefined}
                onClick={() => {
                  restoreAiFocus.current = document.activeElement === aiBtnRef.current;
                  setAiBusy(true);
                  void run(async () => {
                    try {
                      const out = await post<{ content: string }>(`/admin/owner-reviews/${r.id}/ai-review`);
                      setAnalysis(out.content ?? '');
                    } finally {
                      setAiBusy(false);
                    }
                  });
                }}>Pré-análise da IA</button>
              <span className="small muted" style={{ minWidth: 0, overflowWrap: 'anywhere' }}>A IA só recomenda; a decisão é sua.</span>
            </div>
            {aiBusy && <Loading label="Gerando pré-análise…" />}
          </div>
          {analysis !== null && (analysis.trim()
            ? <div className="card" role="region" aria-label="Resultado da pré-análise da IA" tabIndex={0}
                style={{ margin: 0, padding: '12px 14px', whiteSpace: 'pre-wrap', overflowWrap: 'anywhere', wordBreak: 'break-word', minWidth: 0, maxWidth: '100%', maxHeight: 300, overflowY: 'auto', overflowX: 'hidden', lineHeight: 1.55 }}>{analysis}</div>
            : <p className="small muted" role="status" style={{ margin: 0 }}>A pré-análise não retornou observações.</p>)}
        </section>}

        {(r.status === 'changes_pending' || psnPending) && <div className="stack" style={{ gap: 6, minWidth: 0 }}>
          {r.status === 'changes_pending' && <p className="small muted" style={{ margin: 0 }}>O proprietário ainda está editando; aprove depois que ele reenviar.</p>}
          {psnPending && <p className="small muted" style={{ margin: 0 }}>O proprietário precisa concluir o login Sony para liberar a aprovação.</p>}
        </div>}

        <div className="row" style={{ alignItems: 'stretch', gap: 10 }}>
          <button type="button" className="btn primary" style={WRAP_BTN_STYLE}
            disabled={busy || !superadmin || r.status !== 'submitted' || !selected || !!draftGames.length || !r.windows.length || psnPending}
            onClick={() => run(async () => {
              setLinking(true);
              try { await post(`/admin/owner-reviews/${r.id}/approve`, { agent_id: agent || null, notes }); onDone(); } finally { setLinking(false); }
            }, 'Console aprovado e agente vinculado.')}>
            <Check size={16} aria-hidden style={{ flexShrink: 0 }} />Aprovar vínculo (agente + conta PSN)</button>
          <BusyOverlay active={linking} level={3} title="Vinculando console" message="Aprovando o vínculo do agente e da conta PSN…" stalledHref={null}
            stalledMessage="O pedido continua em andamento. Recarregue a página e confira o cadastro antes de tentar de novo." />
          {!!allFull && <BusyButton busy={sending === 'capacity'} busyLabel="Devolvendo…" className="btn" style={WRAP_BTN_STYLE} disabled={busy || r.status !== 'submitted'}
            onClick={() => run(async () => {
              const available = projections.data?.flatMap(item => item.suggestions.slice(0, 1).map(
                span => `${item.name}: ${dateTime(span.starts_at)} a ${dateTime(span.ends_at)}`,
              )).slice(0, 3).join('; ');
              const suggested = 'Os agentes estão com a capacidade preenchida em parte dos horários solicitados. '
                + (available ? `Faixas com vaga para revisar: ${available}. ` : '')
                + 'Ajuste os horários e reenvie o cadastro para conferência.';
              setSending('capacity');
              try { await post(`/admin/owner-reviews/${r.id}/await-capacity`, { notes: notes.trim() || suggested }); onDone(); }
              finally { setSending(''); }
            }, 'Cadastro devolvido para ajustar os horários.')}>Devolver por falta de vaga</BusyButton>}
          <BusyButton busy={sending === 'reject'} busyLabel="Recusando…" className="btn danger" style={WRAP_BTN_STYLE} disabled={busy || notes.trim().length < 5}
            onClick={() => run(async () => {
              setSending('reject');
              try { await post(`/admin/owner-reviews/${r.id}/reject`, { notes }); onDone(); } finally { setSending(''); }
            }, 'Ajustes solicitados ao proprietário.')}>
            Recusar com motivo</BusyButton>
        </div>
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
  const [sending, setSending] = useState<'' | 'approve' | 'reject'>('');
  const changed = Object.keys(CHANGE_FIELDS).filter((key) => JSON.stringify(change.before[key]) !== JSON.stringify(change.after[key]));
  const decide = (approve: boolean) => run(async () => {
    setSending(approve ? 'approve' : 'reject');
    try {
      await post(`/admin/owner-reviews/game-changes/${change.game_id}/decision`, { revision_id: change.revision_id, approve, notes });
      onDone();
    } finally { setSending(''); }
  }, approve ? 'Alteração aprovada.' : 'Alteração recusada.');
  return <div className="stack">
    {msg}
    <p>O jogo continua no catálogo com a versão aprovada. Esta decisão altera somente o jogo.</p>
    {changed.length === 0 && <p>Nenhum campo foi alterado.</p>}
    {changed.map((field) => <section className="card stack" key={field} style={{ minWidth: 0 }}>
      <h3 style={{ overflowWrap: 'anywhere' }}>{CHANGE_FIELDS[field]}</h3>
      <div className="grid2"><div style={{ minWidth: 0 }}><h4>Antes</h4><ChangeValue field={field} value={change.before[field]} version="antes" /></div>
        <div style={{ minWidth: 0 }}><h4>Depois</h4><ChangeValue field={field} value={change.after[field]} version="depois" /></div></div>
    </section>)}
    <Field label="Motivo da decisão (obrigatório para recusar)"><textarea style={{ width: '100%', maxWidth: '100%', minWidth: 0, boxSizing: 'border-box' }} maxLength={2000} value={notes} onChange={(e) => setNotes(e.target.value)} /></Field>
    <div className="row"><BusyButton busy={sending === 'approve'} busyLabel="Aprovando…" className="btn primary" style={WRAP_BTN_STYLE} disabled={busy} onClick={() => void decide(true)}>Aprovar alteração</BusyButton>
      <BusyButton busy={sending === 'reject'} busyLabel="Recusando…" className="btn danger" style={WRAP_BTN_STYLE} disabled={busy || notes.trim().length < 5} onClick={() => void decide(false)}>Recusar com motivo</BusyButton></div>
  </div>;
}

/** Parâmetro usado pelos botões do popup (card 501) é consumido uma vez: clicar de novo reabre, recarregar não. */
const clearDeepLink = () => window.history.replaceState(null, '', window.location.pathname);

function GameChanges() {
  const changes = useApi<GameChange[]>('/admin/owner-reviews/game-changes', 20000);
  // Conserva o snapshot aberto: polling nunca troca a versão que está sendo conferida.
  const [inspecting, setInspecting] = useState<GameChange>();
  const wanted = useSearchParams()?.get('jogo');
  const reloadChanges = changes.reload;
  useEffect(() => { if (wanted) void reloadChanges(); }, [wanted, reloadChanges]);
  useEffect(() => {
    const found = wanted && changes.data?.find((change) => change.game_id === wanted);
    if (found) { setInspecting(found); clearDeepLink(); }
  }, [wanted, changes.data]);

  return <section className="card stack"><h2>Alterações de jogos para conferir</h2>
    {changes.error && <Alert inline kind="error">{changes.error.message}</Alert>}
    <DataTable limit={8} rows={changes.data ?? (changes.error ? [] : null)} empty="Nenhuma alteração de jogo aguardando conferência." cols={[
      ['Jogo', (r) => <span style={{ overflowWrap: 'anywhere' }}>{r.title}</span>],
      ['Console', (r) => <span style={{ overflowWrap: 'anywhere' }}>{r.console_name}</span>],
      ['Enviado em', (r) => dateTime(r.submitted_at)],
      ['Ações', (r) => <DropdownActions label={`Ações de ${r.title}`} actions={[{ id: 'inspect', label: 'Conferir alteração', execute: () => setInspecting(r) }]} />],
    ]} />
    {inspecting && <Modal title={`Alteração de ${inspecting.title}`} onClose={() => setInspecting(undefined)} allowEscape>
      <GameChangeDecision key={inspecting.revision_id} change={inspecting} onDone={() => { setInspecting(undefined); void changes.reload(); }} />
    </Modal>}
  </section>;
}

type NoAgent = { consoles: { id: string; code: string; name: string; owner_name: string | null; owner_username: string; status: string }[]; released_agents: number };

/** Alerta da equipe (card 396): consoles de proprietários esperando agente. Sem agente liberado, o cadastro deles segue em rascunho. */
function NoAgentAlert() {
  const data = useApi<NoAgent>('/admin/owner-reviews/agent-pending', 30000).data;
  if (!data?.consoles.length) return null;
  return <Alert inline kind="warn"><span role="status">
    <b>{data.consoles.length} console(s) de proprietários sem agente:</b>{' '}
    {data.consoles.slice(0, 6).map((c) => `${c.name} (${c.owner_name ?? c.owner_username})`).join(', ')}{data.consoles.length > 6 ? '…' : ''}.{' '}
    {data.released_agents === 0
      ? 'Nenhum agente está liberado para proprietários: libere um em Agentes (“disponível para proprietários”) ou atribua o agente em Consoles.'
      : 'Há agente liberado: o proprietário o recebe sozinho quando houver apenas um; com vários, ele escolhe ou a equipe atribui em Consoles.'}
  </span></Alert>;
}

export default function OwnerReviews() {
  const seesMoney = useSeesMoney();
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
  const search = useSearchParams();
  const wantedConsole = search?.get('console');
  const wantedTab = search?.get('aba') === 'games' ? 'games' : 'summary';
  const wantedDetection = search?.get('reconhecimento');
  const [openTab, setOpenTab] = useState<'summary' | 'games'>('summary');
  const reloadList = list.reload;
  const reloadDetections = detections.reload;
  useEffect(() => { if (wantedConsole) void reloadList(); }, [wantedConsole, reloadList]);
  useEffect(() => { if (wantedDetection) void reloadDetections(); }, [wantedDetection, reloadDetections]);
  useEffect(() => {
    if (wantedConsole && list.data?.some((r) => r.id === wantedConsole)) {
      setOpenTab(wantedTab); setOpened(wantedConsole); clearDeepLink();
    }
  }, [wantedConsole, wantedTab, list.data]);
  useEffect(() => {
    const found = wantedDetection && detections.data?.find((r) => r.id === wantedDetection);
    if (found) { setInspecting(found); clearDeepLink(); }
  }, [wantedDetection, detections.data]);
  return (
    <div className="stack">
      <AdminHeader eyebrow="Consoles" title="Aprovação de consoles" subtitle="O proprietário configura tudo. Aqui a equipe apenas confere, vincula o agente e aprova a conta PSN — ou recusa explicando o motivo." />
      <NoAgentAlert />
      <section className="card review-filters" style={{ minWidth: 0 }}>
        <Field label="Buscar cadastro"><input style={{ width: '100%', minWidth: 0 }} type="search" placeholder="Console, código ou proprietário" value={query} onChange={(e) => setQuery(e.target.value)} /></Field>
        <Field label="Situação"><select style={{ width: '100%', minWidth: 0 }} value={status} onChange={(e) => setStatus(e.target.value)}>
          <option value="">Todas</option>
          {Object.entries(REVIEW_STATUS).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
        </select></Field>
        <div className="row review-filter-actions"><button type="button" className="btn" style={{ height: 'auto', minHeight: 42, paddingBlock: 6, whiteSpace: 'normal' }} onClick={() => { void list.reload(); void detections.reload(); }}>Atualizar status</button>
          {(status || query) && <button type="button" className="btn" style={{ height: 'auto', minHeight: 42, paddingBlock: 6, whiteSpace: 'normal' }} onClick={() => { setQuery(''); setStatus(''); }}>Limpar filtros</button>}</div>
      </section>
      {list.error && <Alert inline kind="error">{list.error.message}</Alert>}
      <section className="card" style={{ minWidth: 0 }}><h2>Cadastros para aprovação</h2>
        <DataTable limit={8} rows={rows ?? (list.error ? [] : null)} empty={status || normalized ? 'Nenhum cadastro corresponde aos filtros.' : 'Nenhum console aguardando análise.'} cols={[
          ['Console', (r) => <div className="review-grid-name" style={{ minWidth: 0, maxWidth: '100%' }}><span><Gamepad2 size={17} aria-hidden /></span>
            <div style={{ minWidth: 0, overflowWrap: 'anywhere' }}><b>{r.name}</b><small>{r.platform_code} · {r.approved_at ? 'Alteração' : 'Novo'}</small></div></div>],
          ['Proprietário', (r) => <div style={{ minWidth: 0, overflowWrap: 'anywhere' }}><div>{r.owner_name || r.owner_username}</div><small className="dim">{r.owner_email}</small></div>],
          ['Enviado em', (r) => r.submitted_at ? dateTime(r.submitted_at) : '—'],
          ['Situação', (r) => { const c = reviewChecks(r, seesMoney); const ok = c.filter((x) => x.ok).length;
            return <div className="stack" style={{ gap: 6, minWidth: 0 }}><StatusPill status={r.status} map={REVIEW_STATUS} />
              <div className="review-progress" style={{ minWidth: 0, width: '100%' }}><meter min={0} max={c.length} value={ok} aria-label="Itens validados" /><small>{ok}/{c.length}</small></div></div>; }],
          ['O que falta validar', (r) => { const todo = reviewChecks(r, seesMoney).filter((x) => !x.ok);
            return todo.length ? <div className="review-missing" style={{ maxWidth: '100%' }}>{todo.map((x) => <span key={x.id} className="pill amber" style={{ whiteSpace: 'normal', overflowWrap: 'anywhere', maxWidth: '100%' }} title={x.detail}>{x.label}</span>)}</div>
              : <span className="pill green" style={{ whiteSpace: 'normal', maxWidth: '100%' }}>Pronto para aprovar</span>; }],
          ['Ações', (r) => <DropdownActions label={`Ações de ${r.name}`} actions={[{ id: 'view', label: 'Ver cadastro', execute: () => { setOpenTab('summary'); setOpened(r.id); } }]} />],
        ]} />
      </section>
      <GameChanges />
      <ConsoleProfileReviews />
      {detections.error && <Alert inline kind="error">{detections.error.message}</Alert>}
      <section className="card" style={{ minWidth: 0 }}><h2>Reconhecimentos de jogos para conferir</h2>
        <DataTable limit={8} rows={detections.data ?? (detections.error ? [] : null)} empty="Nenhum reconhecimento aguardando conferência." cols={[
          ['Console', (r) => <div className="review-grid-name" style={{ minWidth: 0, maxWidth: '100%' }}><span><Gamepad2 size={17} aria-hidden /></span>
            <div style={{ minWidth: 0, overflowWrap: 'anywhere' }}><b>{r.name}</b><small>{r.code}</small></div></div>],
          ['Proprietário', (r) => <div style={{ minWidth: 0, overflowWrap: 'anywhere' }}><div>{r.owner_name || r.owner_username}</div><small className="dim">{r.owner_email}</small></div>],
          ['Jogos pendentes', (r) => <div className="review-missing" style={{ maxWidth: '100%' }}>{r.games.map((g) => <span key={g.game_id} className="pill amber" style={{ whiteSpace: 'normal', overflowWrap: 'anywhere', maxWidth: '100%' }}>{g.title}</span>)}</div>],
          ['Enviado em', (r) => r.games[0]?.submitted_at ? dateTime(r.games[0].submitted_at) : '—'],
          ['Ações', (r) => <DropdownActions label={`Ações dos reconhecimentos de ${r.name}`} actions={[{ id: 'inspect', label: 'Conferir reconhecimentos', execute: () => setInspecting(r) }]} />],
        ]} />
      </section>
      {selected && <Modal title="Análise do cadastro" onClose={() => setOpened(undefined)} allowEscape>
        <ReviewCard key={`${selected.id}:${openTab}`} initialTab={openTab} r={selected} agents={agents} superadmin={superadmin} onDone={list.reload} />
      </Modal>}
      {inspecting && <Modal title={`Reconhecimentos · ${inspecting.name}`} onClose={() => { setInspecting(undefined); void detections.reload(); }} allowEscape>
        <LaunchScripts base={`/admin/consoles/${inspecting.id}`} />
      </Modal>}
    </div>
  );
}
