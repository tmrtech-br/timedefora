'use client';
import { useEffect, useState } from 'react';
import DateFilter from '@/components/DateFilter';
import { FieldHelp } from '@/components/ui';
import { ApiError, post, put } from '@/lib/api';
import { time } from '@/lib/format';
import { useScrollToNow } from '@/lib/useScrollTo';
import { useApi } from '@/lib/hooks';
import { useAction } from '@/components/admin/common';
import type { GameWindow } from './OwnerGames';
import { useDraftValue } from './registrationDraft';
import { ConsolePicker, type OwnerConsole } from './shared';
import switchStyles from '@/app/configuracoes/settings.module.css';
import { BusyButton } from '@/components/busy/Busy';

type Hour = { weekday: number; opens_at: string; closes_at: string };
const DAYS = ['Domingo', 'Segunda', 'Terça', 'Quarta', 'Quinta', 'Sexta', 'Sábado'];
type DayRow = { on: boolean; opens_at: string; closes_at: string };
const DAY_MS = 86400000;
const dayLabel = (timestamp: number) => new Date(timestamp - 10800000).toISOString().slice(0, 10);
const today = () => dayLabel(Date.now());

export function AvailabilityCalendar({ assignments, error, week }: {
  /** `week[dia]`: faixas disponíveis daquele dia da semana (0 = domingo). */
  assignments?: GameWindow[]; error?: string; week: { opens_at: string; closes_at: string }[][];
}) {
  const [day, setDay] = useState(today);
  const start = Date.parse(day + 'T00:00:00-03:00');
  const end = start + DAY_MS;
  const pct = (instant: number) => Math.min(100, Math.max(0, (instant - start) / DAY_MS * 100));
  const now = Date.now();
  const calendar = useScrollToNow(day, true);
  const nowLine = now >= start && now < end ? <span className="cal2-now" style={{ left: `${pct(now)}%` }} aria-hidden /> : null;
  const ranges = week[new Date(day + 'T00:00:00Z').getUTCDay()].filter((r) => r.opens_at < r.closes_at);
  const blocks = (assignments ?? []).filter((item) => Date.parse(item.starts_at) < end && Date.parse(item.ends_at) > start);

  return <div className="card stack">
    <div className="spread"><h2 style={{ margin: 0 }}>Calendário do dia</h2>
      <div className="row agenda-day-picker">
        <button className="btn" disabled={day <= today()} onClick={() => setDay(dayLabel(start - DAY_MS))} aria-label="Dia anterior">‹</button>
        <DateFilter label="Dia" help="Dia mostrado no calendário." value={day} min={today()} onChange={(value) => { if (value) setDay(value); }} />
        <button className="btn" onClick={() => setDay(dayLabel(end))} aria-label="Próximo dia">›</button>
      </div>
    </div>
    <div className="cal2-legend">
      <span><i className="reservation" />Horário selecionado</span>
      <span><i className="assignment" />Período ativo</span>
      <span><i className="assignment owner-calendar-pending" />Período em análise</span>
    </div>
    <div className="cal2 owner-calendar" ref={calendar}>
      <div className="cal2-row"><span /><div className="cal2-ruler">{Array.from({ length: 13 }, (_, i) =>
        <span key={i} style={{ left: `${i / 12 * 100}%` }}>{String(i * 2).padStart(2, '0')}h</span>)}</div></div>
      <div className="cal2-row"><div className="cal2-name">Disponibilidade</div>
        <div className="cal2-track">
          {ranges.length ? ranges.map((r) => {
            const left = pct(Date.parse(`${day}T${r.opens_at}:00-03:00`));
            return <span key={r.opens_at} className="cal2-ev reservation"
              style={{ left: `${left}%`, width: `${pct(Date.parse(`${day}T${r.closes_at}:00-03:00`)) - left}%` }}>
              {r.opens_at}–{r.closes_at}
            </span>;
          }) : <span className="owner-calendar-empty">{week.some((r) => r.length) ? 'Sem horário selecionado para este dia' : 'Vale o período de cada jogo'}</span>}
          {nowLine}
        </div>
      </div>
      {blocks.map((item) => {
        const left = pct(Date.parse(item.starts_at));
        const width = Math.max(0.5, pct(Date.parse(item.ends_at)) - left);
        const title = item.title.replace(/ \(aguardando validação\)$/, '');
        const range = `${Date.parse(item.starts_at) < start ? '00:00' : time(item.starts_at)}–${Date.parse(item.ends_at) >= end ? '24:00' : time(item.ends_at)}`;
        return <div key={item.id} className="cal2-row">
          <div className="cal2-name">{title}<small>{range}</small></div>
          <div className="cal2-track"><span className={`cal2-ev assignment${item.status === 'pending_review' ? ' owner-calendar-pending' : ''}`}
            style={{ left: `${left}%`, width: `${width}%` }} title={`${title} · ${range}`}>{title} · {range}</span></div>
        </div>;
      })}
    </div>
    {error && <p className="small err">{error}</p>}
    {assignments && !blocks.length && <p className="small muted" style={{ margin: 0 }}>Nenhum período de jogo neste dia.</p>}
  </div>;
}

/** Dias e horários da semana em que o console fica disponível para aluguel. */
export default function OwnerHours({ consoles, selected, setSelected, onReviewChange, wizard = false, onAdvance }: {
  consoles: OwnerConsole[] | null; selected: string; setSelected: (id: string) => void; onReviewChange: () => void; wizard?: boolean; onAdvance?: () => void;
}) {
  const current = consoles?.find((c) => c.id === selected);
  const data = useApi<{ hours: Hour[]; pending: Hour[] | null }>(current ? `/owner/consoles/${current.id}/hours` : null);
  const [rows, setRows, cached] = useDraftValue<DayRow[]>('hours', DAYS.map(() => ({ on: false, opens_at: '08:00', closes_at: '22:00' })));
  const { busy, msg, run } = useAction();
  const [suggestions, setSuggestions] = useState<{ starts_at: string; ends_at: string }[]>([]);
  const date = (value: string) => new Date(value).toLocaleString('pt-BR', { timeZone: 'America/Sao_Paulo' });
  useEffect(() => {
    const src = data.data?.pending ?? data.data?.hours;
    if (!src || cached) return;
    setRows(DAYS.map((_, wd) => {
      const h = src.find((x) => x.weekday === wd);
      return h ? { on: true, opens_at: h.opens_at, closes_at: h.closes_at } : { on: false, opens_at: '08:00', closes_at: '22:00' };
    }));
  }, [data.data, cached]);
  const games = useApi<{ assignments: GameWindow[] }>(current ? `/owner/consoles/${current.id}/games` : null);
  const set = (i: number, patch: Partial<DayRow>) => setRows((r) => r.map((x, j) => (j === i ? { ...x, ...patch } : x)));
  const invalid = rows.some((r) => r.on && r.opens_at >= r.closes_at);
  const locked = current?.review_status === 'submitted';
  return <section className="stack" id="disponibilidade">
    {!wizard && <div className="card"><ConsolePicker consoles={consoles} value={selected} onChange={setSelected} /></div>}
    {msg}
    {current && <AvailabilityCalendar assignments={games.data?.assignments} error={games.error?.message}
      week={rows.map((r) => (r.on ? [r] : []))} />}
    {current && <div className="card stack">
      <div className="row" style={{ gap: 8, alignItems: 'center' }}><h2 style={{ margin: 0 }}>Dias e horários disponíveis</h2>
        <FieldHelp text="Ligue cada dia e informe a hora de abrir e de fechar." /></div>
      <p className="small muted" style={{ margin: 0 }}>O console só aceita reservas nesses horários (horário de Brasília), dentro dos períodos dos jogos.
        Sem nenhum dia marcado, vale o período inteiro de cada jogo.</p>
      <p role="status" className="alert warn">O horário do seu console pode estar cheio por causa de outros consoles. Não há garantia de aluguel em todos os horários.</p>
      {data.data?.pending && <p className="small muted">{locked ? 'Os novos horários foram enviados para análise.' : 'Há horários salvos para enviar à análise.'} Os horários em vigor valem até a aprovação.</p>}
      {locked && <p className="small muted">Para editar, cancele o envio em Cadastro de console.</p>}
      <div className="owner-hours">
        {rows.map((r, i) => {
          const wrong = r.on && r.opens_at >= r.closes_at;
          return <div key={DAYS[i]} className={`owner-hour${r.on ? ' on' : ''}${wrong ? ' wrong' : ''}`}>
            <label className="owner-hour-day">
              <span>{DAYS[i]}</span>
              <input type="checkbox" role="switch" className={`switch ${switchStyles.toggle}`} checked={r.on} disabled={locked} onChange={(e) => set(i, { on: e.target.checked })} />
            </label>
            <div className="owner-hour-times">
              <input type="time" step={60} value={r.opens_at} disabled={!r.on || locked} aria-label={`${DAYS[i]}: abre às`} onChange={(e) => set(i, { opens_at: e.target.value })} />
              <span className="small muted">até</span>
              <input type="time" step={60} value={r.closes_at} disabled={!r.on || locked} aria-label={`${DAYS[i]}: fecha às`} onChange={(e) => set(i, { closes_at: e.target.value })} />
            </div>
            <small className="owner-hour-note">{wrong ? 'Abertura deve ser antes do fechamento' : r.on ? 'Disponível' : 'Fechado'}</small>
          </div>;
        })}
      </div>
      {!!suggestions.length && <div aria-live="polite">
        <strong>Faixas com vagas para revisar</strong>
        <ul>{suggestions.map(span => <li key={span.starts_at}>{date(span.starts_at)} a {date(span.ends_at)}</li>)}</ul>
      </div>}
      <div className="row">
        <BusyButton shared busy={busy} busyLabel="Salvando…" type="button" className="btn primary" disabled={busy || invalid || locked || data.loading} onClick={() => run(async () => {
          const payload = { hours: rows.flatMap((r, weekday) => r.on
            ? [{ weekday, opens_at: r.opens_at, closes_at: r.closes_at }] : []) };
          setSuggestions([]);
          let result: { pending: boolean };
          try {
            if (current.approved_at) await post(`/owner/consoles/${current.id}/hours/capacity-preview`, payload);
            result = await put<{ pending: boolean }>(`/owner/consoles/${current.id}/hours`, payload);
          } catch (error) {
            if (error instanceof ApiError && Array.isArray(error.data.suggestions)) {
              setSuggestions(error.data.suggestions);
            }
            throw error;
          }
          try {
            if (result.pending && !wizard) await post(`/owner/consoles/${current.id}/submit`);
            onAdvance?.();
          } finally {
            data.reload();
            onReviewChange();
          }
        }, current.approved_at && !wizard ? 'Novos horários enviados para análise.' : 'Horários salvos.')}>{wizard ? 'Salvar e continuar' : current.approved_at ? 'Salvar e enviar para análise' : 'Salvar horários'}</BusyButton>
        <button className="btn" disabled={locked} onClick={() => setRows((r) => r.map((x, i) => ({ ...x, on: i >= 1 && i <= 5 })))}>Segunda a sexta</button>
        <button className="btn" disabled={locked} onClick={() => setRows((r) => r.map((x) => ({ ...x, on: true })))}>Todos os dias</button>
      </div>
    </div>}
  </section>;
}
