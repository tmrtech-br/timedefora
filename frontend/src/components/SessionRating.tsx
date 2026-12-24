'use client';
import { useId, useState, type FormEvent } from 'react';
import { Star } from 'lucide-react';
import Stars from './Stars';
import { ApiError, post } from '@/lib/api';
import { useApi } from '@/lib/hooks';
import styles from './SessionRating.module.css';
import { BusyButton } from '@/components/busy/Busy';

type State = { can_rate: boolean; feedback: { rating: number; comment: string } | null };

const RATING_LABELS: Record<number, string> = {
  1: 'Muito ruim',
  1.5: 'Muito ruim / Ruim',
  2: 'Ruim',
  2.5: 'Ruim / Regular',
  3: 'Regular',
  3.5: 'Regular / Boa',
  4: 'Boa',
  4.5: 'Boa / Excelente',
  5: 'Excelente',
};

const fmtRating = (v: number) => (Number.isInteger(v) ? String(v) : v.toLocaleString('pt-BR', { minimumFractionDigits: 1, maximumFractionDigits: 1 }));

/**
 * Avaliação no fim da partida (1 a 5 estrelas, permitindo meia estrela).
 * É opcional: os botões da tela continuam disponíveis.
 * Se a consulta falhar, nada aparece, para não atrapalhar o encerramento.
 */
export default function SessionRating({ sessionId }: { sessionId: string }) {
  const { data, setData } = useApi<State>(`/sessions/${sessionId}/feedback`);
  const [rating, setRating] = useState(0);
  const [comment, setComment] = useState('');
  const [sending, setSending] = useState(false);
  const [error, setError] = useState('');
  const name = useId();

  if (!data) return null;
  if (data.feedback) return (
    <div className={styles.done} role="status">
      <b>Obrigado pela avaliação!</b>
      <Stars value={data.feedback.rating} />
    </div>
  );
  if (!data.can_rate) return null;

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!rating || sending) return;
    setSending(true); setError('');
    try {
      const feedback = await post<{ rating: number; comment: string }>(`/sessions/${sessionId}/feedback`, { rating, comment: comment.trim() });
      setData({ can_rate: false, feedback });
    } catch (e) {
      setError(e instanceof ApiError ? e.message : 'Não foi possível enviar. Tente novamente.');
    } finally {
      setSending(false);
    }
  }

  return (
    <form className={styles.form} onSubmit={submit}>
      <fieldset className={styles.stars}>
        <legend>Como foi a sua partida?</legend>
        <div className={styles.starRow}>
          {[1, 2, 3, 4, 5].map((n) => {
            const half = n - 0.5;
            const full = rating >= n;
            const isHalf = !full && rating >= half;
            return (
              <div key={n} className={styles.starSlot}>
                {n === 1 ? (
                  <label className={styles.fullHit} title={`1 de 5: ${RATING_LABELS[1]}`}>
                    <input type="radio" className="sr-only" name={name} value={1} checked={rating === 1}
                      onChange={() => { setRating(1); setError(''); }} />
                    <span className="sr-only">1 de 5 estrelas: {RATING_LABELS[1]}</span>
                  </label>
                ) : (
                  <>
                    <label className={styles.halfLeft} title={`${fmtRating(half)} de 5: ${RATING_LABELS[half]}`}>
                      <input type="radio" className="sr-only" name={name} value={half} checked={rating === half}
                        onChange={() => { setRating(half); setError(''); }} />
                      <span className="sr-only">{fmtRating(half)} de 5 estrelas: {RATING_LABELS[half]}</span>
                    </label>
                    <label className={styles.halfRight} title={`${n} de 5: ${RATING_LABELS[n]}`}>
                      <input type="radio" className="sr-only" name={name} value={n} checked={rating === n}
                        onChange={() => { setRating(n); setError(''); }} />
                      <span className="sr-only">{n} de 5 estrelas: {RATING_LABELS[n]}</span>
                    </label>
                  </>
                )}
                <span className={styles.starVisual} aria-hidden>
                  <Star size={32} data-on={full ? 'true' : 'false'} />
                  {isHalf && (
                    <span className={styles.halfFill}>
                      <Star size={32} data-on="true" />
                    </span>
                  )}
                </span>
              </div>
            );
          })}
        </div>
        <p aria-live="polite">{rating ? `${fmtRating(rating)} de 5 · ${RATING_LABELS[rating]}` : 'Toque em uma estrela (esquerda para meia estrela)'}</p>
      </fieldset>
      {rating > 0 && <>
        <label className={styles.comment}>
          <span>Quer deixar um comentário? (opcional)</span>
          <textarea rows={3} maxLength={1000} value={comment} placeholder="O que podemos melhorar?" onChange={(e) => setComment(e.target.value)} />
          <small aria-hidden>{comment.length}/1000</small>
        </label>
        {error && <p className={styles.error} role="alert">{error}</p>}
        <BusyButton type="submit" className="btn primary" busy={sending} busyLabel="Enviando…" disabled={sending}>Enviar avaliação</BusyButton>
      </>}
    </form>
  );
}
