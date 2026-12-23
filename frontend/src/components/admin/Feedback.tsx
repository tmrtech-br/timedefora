'use client';
import { useEffect, useRef, useState } from 'react';
import Stars from '@/components/Stars';
import { Field, Switch } from '@/components/ui';
import AdminHeader from './AdminHeader';
import { ApiError, patch } from '@/lib/api';
import { toast } from '@/components/Toaster';
import { useApi } from '@/lib/hooks';
import { dateTime, duration } from '@/lib/format';
import { DataTable, DropdownActions, FilterBar } from './common';
import styles from './feedback.module.css';

type Item = {
  id: string; rating: number; comment: string; created_at: string; hidden_at: string | null; hidden_reason: string;
  username: string; game: string; console: string;
  reservation_code: string; end_reason: string | null; seconds_used: number; input_device: string | null;
};
type Report = {
  summary: { total: number; average: number | null; with_comment: number; by_rating: Record<string, number> };
  items: Item[];
};

const END: Record<string, string> = { time_up: 'Tempo encerrado', user_ended: 'Encerrada pelo jogador', admin: 'Encerrada pela equipe', failure: 'Falha da plataforma' };
const DEVICE: Record<string, string> = { gamepad: 'Controle', keyboard_mouse: 'Teclado e mouse' };

const VISIBLE_LIMIT = 5;

const matchInfo = (r: Item) => `${END[r.end_reason ?? ''] ?? 'Encerrada'} · ${duration(r.seconds_used)} jogados${r.input_device ? ` · ${DEVICE[r.input_device] ?? r.input_device}` : ''}`;

export default function Feedback() {
  const [rating, setRating] = useState('');
  const [withComment, setWithComment] = useState(false);
  const { data, error, reload } = useApi<Report>(`/admin/feedback?${new URLSearchParams({ ...(rating && { rating }), ...(withComment && { with_comment: 'true' }) })}`, 30000);
  const [busyId, setBusyId] = useState<string | null>(null);
  async function toggleHidden(item: Item) {
    if (busyId) return;
    setBusyId(item.id);
    try {
      await patch(`/admin/feedback/${item.id}`, { hidden: !item.hidden_at });
      toast('ok', item.hidden_at ? 'Avaliação reexibida.' : 'Avaliação ocultada pela moderação.');
      reload();
    } catch (e) {
      toast('error', e instanceof ApiError ? e.message : 'Não foi possível moderar a avaliação.');
    } finally {
      setBusyId(null);
    }
  }
  const summary = data?.summary;
  const items = data?.items ?? null;
  const cardsScrollable = (items?.length ?? 0) > VISIBLE_LIMIT;
  const cardsRef = useRef<HTMLUListElement>(null);

  useEffect(() => {
    const container = cardsRef.current;
    const fifth = container?.querySelector<HTMLLIElement>(`li:nth-child(${VISIBLE_LIMIT})`);
    if (!container || !fifth || !cardsScrollable) {
      container?.style.removeProperty('max-height');
      return;
    }
    const measure = () => {
      if (!fifth.getBoundingClientRect().height) {
        container.style.removeProperty('max-height');
        return;
      }
      container.style.maxHeight = `${Math.ceil(fifth.getBoundingClientRect().bottom - container.getBoundingClientRect().top + container.scrollTop)}px`;
    };
    const observer = new ResizeObserver(measure);
    observer.observe(container);
    Array.from(container.children).slice(0, VISIBLE_LIMIT).forEach((item) => observer.observe(item));
    measure();
    return () => observer.disconnect();
  }, [items, cardsScrollable]);
  return (
    <div className="stack">
      <AdminHeader eyebrow="Atendimento" title="Avaliações das partidas" subtitle="O que os jogadores acharam. Use os comentários para decidir o que melhorar." />
      <section className={`card ${styles.summary}`} aria-label="Resumo das avaliações">
        <div className={styles.average}>
          <strong>{summary?.average != null ? summary.average.toLocaleString('pt-BR', { minimumFractionDigits: 1 }) : '—'}</strong>
          <Stars value={Math.round(summary?.average ?? 0)} />
          <span className="small muted">{summary ? `${summary.total} ${summary.total === 1 ? 'avaliação' : 'avaliações'} · ${summary.with_comment} com comentário` : 'Carregando…'}</span>
        </div>
        <ul className={styles.bars}>
          {[5, 4, 3, 2, 1].map((n) => {
            const count = summary?.by_rating[String(n)] ?? 0;
            const share = summary?.total ? (count / summary.total) * 100 : 0;
            return <li key={n}><span>{n} {n === 1 ? 'estrela' : 'estrelas'}</span><i aria-hidden><b style={{ width: `${share}%` }} /></i><span>{count}</span></li>;
          })}
        </ul>
      </section>
      <FilterBar>
        <Field label="Filtrar por nota"><select value={rating} onChange={(e) => setRating(e.target.value)}>
          <option value="">Todas as notas</option>
          {[1, 2, 3, 4, 5].map((n) => <option key={n} value={n}>{n} {n === 1 ? 'estrela' : 'estrelas'}</option>)}
        </select></Field>
        <Switch label="Somente com comentário" checked={withComment} onChange={setWithComment} />
      </FilterBar>
      <section className="card"><h2>Avaliações recebidas</h2>
        {/* no celular a tabela esconderia o comentário: vira uma lista de cartões */}
        <ul
          ref={cardsRef}
          className={`${styles.cards} limited-scroll`}
          data-scrollable={cardsScrollable || undefined}
          tabIndex={cardsScrollable ? 0 : undefined}
          aria-label={cardsScrollable ? 'Avaliações recebidas com rolagem' : undefined}
        >
          {data?.items.map((r) => (
            <li key={r.id}>
              <div className="spread"><Stars value={r.rating} size={16} /><span className="small muted">{dateTime(r.created_at)}</span></div>
              {r.comment && <p>{r.comment}</p>}
              <span className="small">{r.game} · {r.console} · {r.username}</span>
              <span className="small muted">{r.reservation_code} · {matchInfo(r)}</span>
              <div className="spread" style={{ marginTop: 6 }}>
                {r.hidden_at ? <span className="pill amber">Ocultada</span> : <span className="small dim">Visível</span>}
                <DropdownActions label={`Moderação da avaliação de ${r.username}`} disabled={busyId === r.id} actions={[{ id: 'moderate', label: r.hidden_at ? 'Reexibir' : 'Ocultar', execute: () => toggleHidden(r) }]} />
              </div>
            </li>
          ))}
          {data && !data.items.length && <li className="muted">Nenhuma avaliação encontrada.</li>}
          {!data && <li className="muted">{error?.message ?? 'Carregando…'}</li>}
        </ul>
        <div className={styles.table}><DataTable limit={VISIBLE_LIMIT} rows={items} error={error?.message} empty="Nenhuma avaliação encontrada." cols={[
          ['Quando', (r) => dateTime(r.created_at)],
          ['Nota', (r) => <Stars value={r.rating} size={15} />],
          ['Comentário', (r) => r.comment ? <div className={styles.comment}>{r.comment}</div> : <span className="muted">—</span>],
          ['Jogo', (r) => <div>{r.game}<div className="small muted">{r.console}</div></div>],
          ['Jogador', (r) => r.username],
          ['Partida', (r) => <div>{r.reservation_code}<div className="small muted">{matchInfo(r)}</div></div>],
          ['Moderação', (r) => <div className="row" style={{ gap: 6 }}>{r.hidden_at && <span className="pill amber">Ocultada</span>}<DropdownActions label={`Moderação da avaliação de ${r.username}`} disabled={busyId === r.id} actions={[{ id: 'moderate', label: r.hidden_at ? 'Reexibir' : 'Ocultar', execute: () => toggleHidden(r) }]} /></div>],
        ]} /></div>
        <p className="small muted">A lista mostra as 200 avaliações mais recentes do filtro. O resumo considera todas.</p>
      </section>
    </div>
  );
}
