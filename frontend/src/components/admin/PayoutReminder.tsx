'use client';
import Link from 'next/link';
import { useEffect, useState } from 'react';
import { AlertTriangle, Clock3, X } from 'lucide-react';
import { useApi } from '@/lib/hooks';
import { useSeesMoney } from '@/lib/useSeesMoney';
import { moneyWithCents as money } from '@/lib/format';
import styles from './PayoutReminder.module.css';

type Part = { count: number; cents: number };
type Summary = { level: 'due' | 'urgent' | null; owners: Part; streamers: Part };

// Guarda a faixa dispensada nesta sessão do navegador; mudou de faixa, o aviso volta.
export const REMINDER_DISMISSED_KEY = 'lp_payout_reminder_dismissed';
const TITLES = { due: 'Há repasse(s) a efetuar', urgent: 'Repasse próximo do limite' };
const stored = () => { try { return sessionStorage.getItem(REMINDER_DISMISSED_KEY); } catch { return null; } };

/** Card 585: só avisa. Não paga nem libera nada. */
export default function PayoutReminder() {
  const seesMoney = useSeesMoney();
  const { data } = useApi<Summary>(seesMoney ? '/admin/payout-reminder' : null, 60000);
  const [dismissed, setDismissed] = useState<string | null>(stored);
  const level = data?.level;
  const nothing = data !== null && !data?.level;
  useEffect(() => {
    // Tudo pago: a próxima pendência aparece de novo, mesmo na mesma faixa.
    if (!nothing) return;
    try { sessionStorage.removeItem(REMINDER_DISMISSED_KEY); } catch { /* sem armazenamento */ }
    setDismissed(null);
  }, [nothing]);
  if (!seesMoney || !data || !level || dismissed === level) return null;

  const Icon = level === 'urgent' ? AlertTriangle : Clock3;
  const parts = [
    { ...data.owners, href: '/admin/repasses', label: 'Repasses a proprietários' },
    { ...data.streamers, href: '/admin/streamers', label: 'Streamers' },
  ].filter((part) => part.count > 0);
  const count = parts.reduce((sum, part) => sum + part.count, 0);
  const cents = parts.reduce((sum, part) => sum + part.cents, 0);
  function dismiss() {
    try { sessionStorage.setItem(REMINDER_DISMISSED_KEY, level!); } catch { /* vale só para esta tela */ }
    setDismissed(level!);
  }

  return (
    <aside className={`${styles.reminder} ${styles[level]}`} role={level === 'urgent' ? 'alert' : 'status'} aria-label="Lembrete de repasse">
      <Icon className={styles.icon} size={22} aria-hidden />
      <div className={styles.text}>
        <strong>{TITLES[level]}</strong>
        <span>{count} {count === 1 ? 'repasse' : 'repasses'}, {money(cents)} no total.</span>
        <div className={styles.links}>
          {parts.map((part) => <Link key={part.href} href={part.href}>{part.label} ({part.count} · {money(part.cents)})</Link>)}
        </div>
      </div>
      <button type="button" className={styles.close} onClick={dismiss} aria-label="Dispensar aviso de repasse"><X size={18} aria-hidden /></button>
    </aside>
  );
}
