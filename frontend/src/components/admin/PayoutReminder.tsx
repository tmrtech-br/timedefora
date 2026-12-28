'use client';
import Link from 'next/link';
import { useEffect, useId, useState } from 'react';
import { AlertTriangle, Clock3 } from 'lucide-react';
import { toast } from '@/components/Toaster';
import { Modal } from '@/components/ui';
import { useAuth } from '@/lib/auth';
import { useApi } from '@/lib/hooks';
import { useSeesMoney } from '@/lib/useSeesMoney';
import { moneyWithCents as money } from '@/lib/format';
import styles from './PayoutReminder.module.css';

type Part = { count: number; cents: number };
// minutes_left: prazo do repasse mais antigo; negativo = atrasado. Ausente enquanto a API antiga estiver no ar.
type Summary = { level: 'due' | 'urgent' | null; minutes_left?: number | null; owners: Part; streamers: Part };

// Só o verde fica dispensado na sessão do navegador. O vermelho fecha só enquanto a pessoa está no painel:
// volta a cada nova entrada ou recarga, enquanto houver repasse vermelho.
export const reminderDismissedKey = (userId: string) => `lp_payout_reminder_dismissed:${userId}`;
const TITLES = { due: 'Há repasse(s) a efetuar', urgent: 'Repasse próximo do limite' };
const stored = (key: string) => { try { return sessionStorage.getItem(key); } catch { return null; } };

// "Não mostrar mais hoje" (só no verde): por usuário, vale até virar o dia em São Paulo.
export const reminderHiddenKey = (userId: string) => `lp_payout_reminder_hidden_day:${userId}`;
const today = () => new Intl.DateTimeFormat('en-CA', { timeZone: 'America/Sao_Paulo' }).format(new Date());
const storedDay = (key: string) => { try { return localStorage.getItem(key); } catch { return null; } };

// Duas partes: a linha só quebra entre elas. Número e unidade são unidos por espaço não separável.
function title(level: 'due' | 'urgent', left?: number | null): [string, string] {
  if (left === undefined || left === null) return [TITLES[level], ''];
  const minutes = Math.max(1, Math.abs(left));
  const amount = minutes < 60 ? minutes : Math.floor(minutes / 60);
  const span = `${amount}\u00a0${minutes < 60 ? 'min' : 'h'}`;
  if (left <= 0) return ['Repasse atrasado', `há ${span}`];
  return [TITLES[level], `- ${amount === 1 ? 'falta' : 'faltam'} ${span}`];
}

/** Card 585: popup ao entrar no painel. Só avisa; não paga nem libera nada. */
export default function PayoutReminder() {
  const seesMoney = useSeesMoney();
  const { me } = useAuth();
  const hiddenKey = reminderHiddenKey(me?.id ?? '');
  const dismissedKey = reminderDismissedKey(me?.id ?? '');
  const summaryId = useId();
  const { data } = useApi<Summary>(seesMoney ? '/admin/payout-reminder' : null, 60000);
  const [dismissed, setDismissed] = useState<string | null>(() => stored(dismissedKey));
  const [hiddenDay, setHiddenDay] = useState(() => storedDay(hiddenKey));
  const [hideToday, setHideToday] = useState(false);
  const [redClosed, setRedClosed] = useState(false);
  const level = data?.level;
  const nothing = data !== null && !data?.level;
  useEffect(() => {
    // Tudo pago: a próxima pendência aparece de novo, mesmo na mesma faixa.
    if (!nothing) return;
    try { sessionStorage.removeItem(dismissedKey); } catch { /* sem armazenamento */ }
    setDismissed(null);
  }, [nothing, dismissedKey]);
  useEffect(() => {
    if (level !== undefined && level !== 'urgent') setRedClosed(false);   // o vermelho saiu: o próximo aparece
    if (level !== 'urgent') return;
    try { sessionStorage.removeItem(dismissedKey); } catch { /* sem armazenamento */ }
    setDismissed(null);
    setHideToday(false);
  }, [level, dismissedKey]);
  const closed = level === 'urgent' ? redClosed : dismissed === level || hiddenDay === today();
  if (!seesMoney || !data || !level || closed) return null;

  const Icon = level === 'urgent' ? AlertTriangle : Clock3;
  const parts = [
    { ...data.owners, href: '/admin/repasses', label: 'Repasses a proprietários' },
    { ...data.streamers, href: '/admin/streamers', label: 'Streamers' },
  ].filter((part) => part.count > 0);
  const count = parts.reduce((sum, part) => sum + part.count, 0);
  const cents = parts.reduce((sum, part) => sum + part.cents, 0);
  function dismiss() {
    if (level === 'urgent') { setRedClosed(true); return; }
    if (hideToday) {
      const day = today();
      // Sem a marca de sessão: amanhã o popup volta nesta mesma aba.
      try { localStorage.setItem(hiddenKey, day); sessionStorage.removeItem(dismissedKey); } catch { /* vale só para esta tela */ }
      setHiddenDay(day);
      setDismissed(null);
      setHideToday(false);
      toast('info', 'Aviso verde de repasse silenciado até amanhã. O vermelho continua aparecendo.');
      return;
    }
    try { sessionStorage.setItem(dismissedKey, level!); } catch { /* vale só para esta tela */ }
    setDismissed(level!);
  }

  const [head, deadline] = title(level, data.minutes_left);
  return (
    <Modal title={deadline ? `${head} ${deadline}` : head} onClose={dismiss} allowEscape compact hideTitle describedBy={summaryId} className={`${styles.popup} ${styles[level]}`}>
      <div className={styles.head}>
        <Icon className={styles.icon} size={26} aria-hidden />
        <div className={styles.text}>
          <h2>{head}{deadline && <> <span className={styles.deadline} data-deadline>{deadline}</span></>}</h2>
          <p id={summaryId}>{count} {count === 1 ? 'repasse' : 'repasses'}, {money(cents)} no total.</p>
        </div>
      </div>
      {level === 'due' && <label className={styles.today}>
        <input type="checkbox" checked={hideToday} onChange={(e) => setHideToday(e.target.checked)} />
        Não mostrar mais hoje
      </label>}
      <div className={styles.actions}>
        {parts.map((part) => <Link key={part.href} className="btn primary" href={part.href} onClick={dismiss}>{part.label} ({part.count} · {money(part.cents)})</Link>)}
        <button type="button" className="btn" data-autofocus onClick={dismiss}>Fechar</button>
      </div>
    </Modal>
  );
}
