'use client';
import { useState } from 'react';
import Stars from '@/components/Stars';
import { Switch } from '@/components/ui';
import AdminHeader from './AdminHeader';
import { useApi } from '@/lib/hooks';
import { dateTime, duration } from '@/lib/format';
import { DataTable } from './common';
import styles from './feedback.module.css';

type Item = {
  id: string; rating: number; comment: string; created_at: string; username: string; game: string; console: string;
  reservation_code: string; end_reason: string | null; seconds_used: number; input_device: string;
};
type Report = {
  summary: { total: number; average: number | null; with_comment: number; by_rating: Record<string, number> };
  items: Item[];
};

const END: Record<string, string> = { time_up: 'Tempo encerrado', user_ended: 'Encerrada pelo jogador', admin: 'Encerrada pela equipe', failure: 'Falha da plataforma' };
const DEVICE: Record<string, string> = { gamepad: 'Controle', keyboard_mouse: 'Teclado e mouse' };

const matchInfo = (r: Item) => `${END[r.end_reason ?? ''] ?? 'Encerrada'} · ${duration(r.seconds_used)} jogados · ${DEVICE[r.input_device] ?? r.input_device}`;

export default function Feedback() {
  const [rating, setRating] = useState('');
  const [withComment, setWithComment] = useState(false);
  const { data, error } = useApi<Report>(`/admin/feedback?${new URLSearchParams({ ...(rating && { rating }), ...(withComment && { with_comment: 'true' }) })}`, 30000);
  const summary = data?.summary;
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
      <div className="row">
        <select className="btn" aria-label="Filtrar por nota" value={rating} onChange={(e) => setRating(e.target.value)}>
          <option value="">Todas as notas</option>
          {[1, 2, 3, 4, 5].map((n) => <option key={n} value={n}>{n} {n === 1 ? 'estrela' : 'estrelas'}</option>)}
        </select>
        <Switch label="Somente com comentário" checked={withComment} onChange={setWithComment} />
      </div>
      <section className="card"><h2>Avaliações recebidas</h2>
        {/* no celular a tabela esconderia o comentário: vira uma lista de cartões */}
        <ul className={styles.cards}>
          {data?.items.map((r) => (
            <li key={r.id}>
              <div className="spread"><Stars value={r.rating} size={16} /><span className="small muted">{dateTime(r.created_at)}</span></div>
              {r.comment && <p>{r.comment}</p>}
              <span className="small">{r.game} · {r.console} · {r.username}</span>
              <span className="small muted">{r.reservation_code} · {matchInfo(r)}</span>
            </li>
          ))}
          {data && !data.items.length && <li className="muted">Nenhuma avaliação encontrada.</li>}
          {!data && <li className="muted">{error?.message ?? 'Carregando…'}</li>}
        </ul>
        <div className={styles.table}><DataTable limit={8} rows={data?.items ?? null} error={error?.message} empty="Nenhuma avaliação encontrada." cols={[
          ['Quando', (r) => dateTime(r.created_at)],
          ['Nota', (r) => <Stars value={r.rating} size={15} />],
          ['Comentário', (r) => r.comment ? <div className={styles.comment}>{r.comment}</div> : <span className="muted">—</span>],
          ['Jogo', (r) => <div>{r.game}<div className="small muted">{r.console}</div></div>],
          ['Jogador', (r) => r.username],
          ['Partida', (r) => <div>{r.reservation_code}<div className="small muted">{matchInfo(r)}</div></div>],
        ]} /></div>
        <p className="small muted">A lista mostra as 200 avaliações mais recentes do filtro. O resumo considera todas.</p>
      </section>
    </div>
  );
}
