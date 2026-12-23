import { dateTime, RESERVATION_STATUS, SESSION_STATUS } from '@/lib/format';

export type Impediment = { code: string; message: string;
  items?: { console: string; code: string; starts_at: string; status: string }[] };

/** Pendências que impedem a exclusão de uma conta: console, código, data e situação. */
export default function ImpedimentList({ impediments }: { impediments: Impediment[] }) {
  return <ul>{impediments.map((block) => <li key={block.code}>{block.message}
    {block.items && block.items.length > 0 && <ul>{block.items.map((item) => <li key={item.code}>
      {item.console} · {item.code} · {dateTime(item.starts_at)} · {(block.code === 'sessions' ? SESSION_STATUS : RESERVATION_STATUS)[item.status] ?? item.status}
    </li>)}</ul>}
  </li>)}</ul>;
}
