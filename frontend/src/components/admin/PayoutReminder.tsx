'use client';
import Link from 'next/link';
import { useEffect, useState } from 'react';
import { AlertTriangle, Clock3 } from 'lucide-react';
import { Modal } from '@/components/ui';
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

/** Card 585: popup ao entrar no painel. Só avisa; não paga nem libera nada. */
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
    <Modal title={TITLES[level]} onClose={dismiss} allowEscape compact hideTitle className={`${styles.popup} ${styles[level]}`}>
      <div className={styles.head}>
        <Icon className={styles.icon} size={26} aria-hidden />
        <div className={styles.text}>
          <h2>{TITLES[level]}</h2>
          <p>{count} {count === 1 ? 'repasse' : 'repasses'}, {money(cents)} no total.</p>
        </div>
      </div>
      <div className={styles.actions}>
        {parts.map((part) => <Link key={part.href} className="btn primary" href={part.href} onClick={dismiss}>{part.label} ({part.count} · {money(part.cents)})</Link>)}
        <button type="button" className="btn" data-autofocus onClick={dismiss}>Fechar</button>
      </div>
    </Modal>
  );
}
