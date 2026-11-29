import { Star } from 'lucide-react';
import styles from './SessionRating.module.css';

/** Nota já registrada, só para leitura. */
export default function Stars({ value, size = 18 }: { value: number; size?: number }) {
  return (
    <span className={styles.readonly} role="img" aria-label={`${value} de 5 estrelas`}>
      {[1, 2, 3, 4, 5].map((n) => <Star key={n} size={size} aria-hidden data-on={n <= value} />)}
    </span>
  );
}
