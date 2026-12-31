import type { LucideIcon } from 'lucide-react';
import styles from './DataRows.module.css';

export type Tone = 'back' | 'kept' | 'now' | 'done' | 'mine' | 'title';
export type Row = { icon: LucideIcon; label: string; value?: React.ReactNode; tone?: Tone; hint?: string };

/** Card 657: um dado por linha, ícone na frente e divisória fina entre as linhas. */
export default function DataRows({ rows, label }: { rows: (Row | false | '' | null | undefined)[]; label?: string }) {
  return <ul className={styles.rows} aria-label={label}>
    {rows.filter((row): row is Row => Boolean(row)).map(({ icon: Icon, label: name, value, tone, hint }) => (
      <li key={name} className={tone ? styles[tone] : undefined}>
        <Icon size={20} aria-hidden />
        <span className={styles.label}>{name}{hint && <small>{hint}</small>}</span>
        {value !== undefined && <b>{value}</b>}
      </li>
    ))}
  </ul>;
}
