'use client';

import Link from 'next/link';
import { useEffect, useState } from 'react';
import { usePathname } from 'next/navigation';
import { get } from '@/lib/api';
import { useAuth } from '@/lib/auth';
import { Alert } from './ui';

export type MaintenanceState = {
  state: 'off' | 'scheduled' | 'active';
  starts_at?: string;
  ends_at?: string;
  message?: string;
  overdue?: boolean;
};

export function maintenanceDate(value?: string) {
  return value ? new Intl.DateTimeFormat('pt-BR', {
    dateStyle: 'short', timeStyle: 'short', timeZone: 'America/Sao_Paulo',
  }).format(new Date(value)) : '';
}

export default function MaintenanceGate({ children }: { children: React.ReactNode }) {
  const [status, setStatus] = useState<MaintenanceState>();
  const [unavailable, setUnavailable] = useState(false);
  const { me, refresh: refreshAuth } = useAuth();
  const pathname = usePathname();
  const superadmin = me?.maintenance_access;
  const authPage = pathname === '/entrar' || pathname === '/mfa';

  useEffect(() => {
    let cancelled = false;
    let wasActive = false;
    let timer: ReturnType<typeof setTimeout>;
    async function refresh() {
      try {
        const state = await get<MaintenanceState>('/maintenance');
        if (cancelled) return;
        if (wasActive && state.state !== 'active') await refreshAuth();
        if (!cancelled) {
          wasActive = state.state === 'active';
          setStatus(state);
          setUnavailable(false);
        }
      } catch {
        if (!cancelled) setUnavailable(true);
      } finally {
        if (!cancelled) timer = setTimeout(refresh, 5000);
      }
    }
    void refresh();
    return () => {
      cancelled = true;
      clearTimeout(timer);
    };
  }, [refreshAuth]);

  const active = status?.state === 'active';
  if ((!authPage && active && !superadmin) || (!authPage && unavailable && !status)) {
    return <main className="container" style={{ paddingBlock: 'clamp(2rem, 12vh, 8rem)' }}>
      <section className="card stack" style={{ maxWidth: 560, marginInline: 'auto' }} aria-live="polite">
        <strong>timedefora</strong>
        <h1>{active ? 'Sistema em manutenção' : 'Serviço temporariamente indisponível'}</h1>
        <p>{status?.message ?? 'Estamos tentando restabelecer a conexão. Esta página se atualiza automaticamente.'}</p>
        {status?.ends_at && <p>{status.overdue ? 'A previsão de término passou. A manutenção continua em andamento.'
          : `Previsão de término: ${maintenanceDate(status.ends_at)} (Brasília).`}</p>}
        {active && (me?.roles.includes('superadmin')
          ? <Link href="/mfa">{me.mfa_enabled ? 'Verificar código' : 'Ativar autenticação em dois fatores'}</Link>
          : <Link href="/entrar">Entrar</Link>)}
      </section>
    </main>;
  }

  return <>
    {(status?.state === 'scheduled' || (active && superadmin)) && <div style={{ position: 'sticky', top: 0, zIndex: 40 }}>
      <Alert inline kind="warn">
        {active ? 'Sistema em manutenção.' : `Manutenção programada de ${maintenanceDate(status.starts_at)} a ${maintenanceDate(status.ends_at)} (Brasília).`}
      </Alert>
    </div>}
    {children}
  </>;
}
