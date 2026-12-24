'use client';
import Link from 'next/link';
import { useSearchParams } from 'next/navigation';
import { Suspense } from 'react';
import {
  AlertTriangle,
  CalendarClock,
  CheckCircle2,
  Clock,
  Gamepad2,
  Receipt,
  XCircle,
  type LucideIcon,
} from 'lucide-react';
import RequireAuth from '@/components/RequireAuth';
import { Alert, ErrorBox, Loading } from '@/components/ui';
import { useApi, useServerClock } from '@/lib/hooks';
import {
  dateTime,
  duration,
  minutesLabel,
  moneyWithCents,
  RESERVATION_STATUS,
  shortRange,
} from '@/lib/format';
import type { Reservation } from '@/lib/types';
import styles from './retorno.module.css';

type ReturnTone = 'paid' | 'pending' | 'refused' | 'expired';

type ReturnView = {
  tone: ReturnTone;
  badge: string;
  title: string;
  role: 'status' | 'alert';
  icon: LucideIcon;
  message: React.ReactNode;
  actions: React.ReactNode;
};

function Retorno() {
  const id = useSearchParams().get('reserva');
  const { data: r, error, reload } = useApi<Reservation>(id ? `/reservations/${id}` : null, 3000);   // aguarda confirmação do servidor
  const now = useServerClock(r?.server_time);
  if (!id) return <Alert kind="error">Reserva não informada.</Alert>;
  if (!r) return error ? <ErrorBox error={error} onRetry={reload} /> : <Loading label="Consultando seu pagamento…" />;
  return (
    <div className={styles.wrap}>
      <div className={styles.head}><h1>Seu pagamento</h1><span className={styles.code}>Reserva {r.code}</span></div>
      <Situacao r={r} left={r.hold_expires_at ? (new Date(r.hold_expires_at).getTime() - now()) / 1000 : 0} />
    </div>
  );
}

function resolveView(r: Reservation, left: number): ReturnView {
  const sessions = <Link className={`btn ${styles.secondaryBtn}`} href="/sessoes">Ver minhas sessões</Link>;
  const again = (
    <>
      <Link className={`btn primary ${styles.primaryBtn}`} href={`/jogos/${r.game.slug}`}>Fazer nova reserva</Link>
      {sessions}
    </>
  );

  if (r.status === 'confirmed' || r.status === 'active') {
    return {
      tone: 'paid',
      badge: 'Pago',
      title: 'Pagamento confirmado!',
      role: 'status',
      icon: CheckCircle2,
      message: (
        <>
          {r.mode === 'queue' ? 'Início estimado' : 'Início'}: <b>{dateTime(r.starts_at)}</b>. Avisaremos 5 minutos antes.
        </>
      ),
      actions: (
        <>
          <Link className={`btn primary ${styles.primaryBtn}`} href={`/sessoes/${r.id}`}>Ver minha reserva</Link>
          <Link className={`btn ${styles.secondaryBtn}`} href="/minhas-filas">Minhas filas</Link>
          {sessions}
        </>
      ),
    };
  }

  if (r.status !== 'pending_payment') {
    const label = RESERVATION_STATUS[r.status] || r.status;
    return {
      tone: 'expired',
      badge: label,
      title: `Reserva ${label.toLowerCase()}`,
      role: 'status',
      icon: AlertTriangle,
      message: r.resolution_notes || 'Esta reserva não está mais aguardando pagamento.',
      actions: again,
    };
  }

  if (left <= 0) {
    return {
      tone: 'expired',
      badge: 'Expirado',
      title: 'O prazo para pagar terminou',
      role: 'status',
      icon: AlertTriangle,
      message: 'O horário foi liberado. Se o valor saiu da sua conta, fale com o suporte.',
      actions: (
        <>
          {again}
          <Link className={`btn ${styles.secondaryBtn}`} href="/suporte">Falar com o suporte</Link>
        </>
      ),
    };
  }

  const payment = r.payment?.status ?? '';
  if (['rejected', 'cancelled', 'expired'].includes(payment)) {
    return {
      tone: 'refused',
      badge: payment === 'rejected' ? 'Recusado' : 'Não concluído',
      title: payment === 'rejected' ? 'Pagamento recusado' : 'O pagamento não foi concluído',
      role: 'alert',
      icon: XCircle,
      message: (
        <>
          Sua reserva continua guardada por <b>{duration(left)}</b>.
        </>
      ),
      actions: (
        <>
          <Link className={`btn primary ${styles.primaryBtn}`} href={`/checkout/${r.id}`}>Tentar de novo</Link>
          {sessions}
        </>
      ),
    };
  }

  return {
    tone: 'pending',
    badge: 'Pendente',
    title: 'Estamos confirmando seu pagamento',
    role: 'status',
    icon: Clock,
    message: 'Esta página atualiza sozinha. Fechar a página não cancela o pagamento.',
    actions: (
      <>
        <Link className={`btn primary ${styles.primaryBtn}`} href={`/checkout/${r.id}`}>Voltar ao pagamento</Link>
        {sessions}
      </>
    ),
  };
}

function Situacao({ r, left }: { r: Reservation; left: number }) {
  const view = resolveView(r, left);
  const Icon = view.icon;

  return (
    <section className={`${styles.card} ${styles[view.tone]}`} data-state={view.tone}>
      <div className={styles.hero}>
        <div className={styles.iconHalo} aria-hidden>
          <Icon className={styles.icon} />
        </div>
        <span className={styles.badge}>{view.badge}</span>
        {/* só o título é anunciado: a mensagem pode ter um contador que muda a cada segundo */}
        <h2 className={styles.title} role={view.role}>{view.title}</h2>
        <p className={styles.message}>{view.message}</p>
      </div>

      <dl className={styles.summary} aria-label="Resumo da reserva">
        <div className={styles.summaryItem}>
          <dt className={styles.summaryLabel}>
            <Gamepad2 size={14} aria-hidden />
            Jogo
          </dt>
          <dd className={styles.summaryDd}>
            <span className={styles.summaryValue}>{r.game.title}</span>
            {r.console_name && <span className={styles.summarySub}>{r.console_name}</span>}
          </dd>
        </div>
        <div className={styles.summaryItem}>
          <dt className={styles.summaryLabel}>
            <CalendarClock size={14} aria-hidden />
            Horário
          </dt>
          <dd className={styles.summaryDd}>
            <span className={styles.summaryValue}>{shortRange(r.starts_at, r.ends_at)}</span>
            <span className={styles.summarySub}>
              {minutesLabel(r.minutes)} · {r.mode === 'queue' ? 'Início estimado' : 'Horário reservado'}
            </span>
          </dd>
        </div>
        <div className={styles.summaryItem}>
          <dt className={styles.summaryLabel}>
            <Receipt size={14} aria-hidden />
            Valor
          </dt>
          <dd className={styles.summaryDd}>
            <span className={styles.summaryPrice}>{moneyWithCents(r.total_cents)}</span>
            <span className={styles.summarySub}>
              {r.discount_cents > 0 ? `Desconto de ${moneyWithCents(r.discount_cents)}` : `Reserva ${r.code}`}
            </span>
          </dd>
        </div>
      </dl>

      <div className={styles.actions}>{view.actions}</div>
    </section>
  );
}

export default function Page() { return <RequireAuth><Suspense><Retorno /></Suspense></RequireAuth>; }
