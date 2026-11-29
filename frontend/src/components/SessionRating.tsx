'use client';
import { useId, useState, type FormEvent } from 'react';
import { Star } from 'lucide-react';
import Stars from './Stars';
import { ApiError, post } from '@/lib/api';
import { useApi } from '@/lib/hooks';
import styles from './SessionRating.module.css';

type State = { can_rate: boolean; feedback: { rating: number; comment: string } | null };

const LABELS = ['Muito ruim', 'Ruim', 'Regular', 'Boa', 'Excelente'];

/**
 * Avaliação no fim da partida. É opcional: os botões da tela continuam disponíveis.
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
        <div>
          {LABELS.map((label, index) => {
            const value = index + 1;
            return (
              <label key={value} data-on={value <= rating} title={label}>
                <input type="radio" className="sr-only" name={name} value={value} checked={rating === value}
                  onChange={() => { setRating(value); setError(''); }} />
                <Star size={32} aria-hidden />
                <span className="sr-only">{value} de 5: {label}</span>
              </label>
            );
          })}
        </div>
        <p aria-live="polite">{rating ? LABELS[rating - 1] : 'Toque em uma estrela'}</p>
      </fieldset>
      {rating > 0 && <>
        <label className={styles.comment}>
          <span>Quer deixar um comentário? (opcional)</span>
          <textarea rows={3} maxLength={1000} value={comment} placeholder="O que podemos melhorar?" onChange={(e) => setComment(e.target.value)} />
          <small aria-hidden>{comment.length}/1000</small>
        </label>
        {error && <p className={styles.error} role="alert">{error}</p>}
        <button type="submit" className="btn primary" disabled={sending}>{sending ? 'Enviando…' : 'Enviar avaliação'}</button>
      </>}
    </form>
  );
}
