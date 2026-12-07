import { Star } from 'lucide-react';
import styles from './SessionRating.module.css';

/** Nota já registrada, só para leitura (suporta meia estrela). */
export default function Stars({ value, size = 18 }: { value: number; size?: number }) {
  const clamped = Math.max(0, Math.min(5, value));
  const rounded = Math.round(clamped * 2) / 2;
  const text = Number.isInteger(clamped)
    ? String(clamped)
    : clamped.toLocaleString('pt-BR', { minimumFractionDigits: 1, maximumFractionDigits: 1 });
  return (
    <span className={styles.readonly} role="img" aria-label={`${text} de 5 estrelas`}>
      {[1, 2, 3, 4, 5].map((n) => {
        if (rounded >= n) return <Star key={n} size={size} aria-hidden data-on="true" />;
        if (rounded >= n - 0.5) {
          return (
            <span key={n} className={styles.halfStar} style={{ width: size, height: size }} aria-hidden>
              <Star size={size} data-on="false" />
              <span className={styles.halfFill}><Star size={size} data-on="true" /></span>
            </span>
          );
        }
        return <Star key={n} size={size} aria-hidden data-on="false" />;
      })}
    </span>
  );
}
