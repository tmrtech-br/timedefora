'use client';

import Link from 'next/link';
import { useEffect, useState } from 'react';
import dynamic from 'next/dynamic';
import { usePathname } from 'next/navigation';
import { abortPrefetch, get, prefetchOnce } from '@/lib/api';
import { startPolling } from '@/lib/polling';
import { useAuth } from '@/lib/auth';
import LogoIcon from './LogoIcon';
import HomeLoading from './HomeLoading';
import { BusyOverlay } from './busy/Busy';
import { TestModeSpace } from './TestModeNotice';
import { Alert } from './ui';
import styles from './MaintenanceGate.module.css';

// O jogo só é baixado quando a pessoa pede para jogar.
const MaintenanceGame = dynamic(() => import('./MaintenanceGame'), {
  ssr: false,
  loading: () => <p role="status">Carregando o jogo…</p>,
});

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
  const [playing, setPlaying] = useState(false);
  const pathname = usePathname();
  const superadmin = me?.maintenance_access;
  const authPage = pathname === '/entrar' || pathname === '/mfa';

  useEffect(() => {
    // Card 564: na entrada fria da home, inicia a busca pública em paralelo com /maintenance
    // (uso único em voo, sem cache e sem montar a tela). Se houver manutenção, aborta abaixo.
    if (pathname === '/') prefetchOnce('/catalog/home?part=public');
    return () => {
      abortPrefetch('/catalog/home?part=public');
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    let cancelled = false;
    let wasActive = false;
    // Card 539: 30 s no dia a dia; 8 s enquanto a tela está bloqueada; acompanha o início programado.
    let interval = 8_000;
    async function refresh() {
      try {
        const state = await get<MaintenanceState>('/maintenance');
        if (cancelled) return;
        if (state.state === 'active') abortPrefetch('/catalog/home?part=public');
        if (wasActive && state.state !== 'active') await refreshAuth();
        if (!cancelled) {
          wasActive = state.state === 'active';
          setStatus(state);
          setUnavailable(false);
          const start = state.state === 'scheduled' && state.starts_at ? Date.parse(state.starts_at) - Date.now() : Infinity;
          interval = wasActive ? 8_000 : Math.min(30_000, Math.max(5_000, start));
        }
      } catch {
        abortPrefetch('/catalog/home?part=public');
        if (!cancelled) setUnavailable(true);
      }
    }
    const stop = startPolling(refresh, () => interval, { immediate: true });
    return () => {
      cancelled = true;
      stop();
    };
  }, [refreshAuth]);

  const active = status?.state === 'active';
  const waiting = !authPage && !superadmin && !status && !unavailable;
  // Card 522: fora dos ramos e sempre na primeira posição, para não desmontar antes do mínimo de 500 ms.
  // Vale também na home, por cima do HomeLoading (que mantém título e medidas da primeira pintura).
  const loading = <BusyOverlay active={waiting} level={2} title="Carregando" message="Verificando disponibilidade…" />;
  // Não monte o AppShell nem as páginas antes da primeira resposta: isso expunha
  // navegação e disparava os efeitos das telas durante a manutenção.
  if (waiting) {
    // Na home o título e o texto fixos já aparecem, dentro de uma casca vazia do tamanho da real
    // (cabeçalho e lateral), para nada pular. Continua sem navegação e sem efeitos das telas.
    if (pathname === '/') return <>
      {loading}
      <header className="topbar">
        <span className="icon-btn mobile-toggle" aria-hidden="true" />
        <span className="logo" aria-hidden="true"><LogoIcon /><span className="logo-text">timedefora</span></span>
      </header>
      <TestModeSpace />
      <div className="shell">
        <aside className="sidebar" aria-hidden="true" />
        <div className="main"><main className="content"><HomeLoading label="Verificando disponibilidade…" /></main></div>
      </div>
    </>;
    return <>{loading}<main className={styles.viewport} /></>;
  }
  if (!authPage && !superadmin && (active || (unavailable && !status))) {
    const title = active ? 'Sistema em manutenção' : 'Serviço temporariamente indisponível';
    const message = status?.message
      ?? (active
        ? 'Estamos realizando melhorias no sistema para oferecer uma experiência ainda melhor.'
        : 'Não foi possível conectar aos nossos servidores no momento. Nossa equipe já está atuando para restabelecer o acesso.');
    const formattedEnd = status?.ends_at ? maintenanceDate(status.ends_at) : '';

    // Sem o `loading` aqui: o mínimo de 500 ms dele não pode cobrir a manutenção.
    return (
      <><main className={styles.viewport}>
        <section className={styles.card} aria-labelledby="maintenance-title">
          <header className={styles.header}>
            <div className={styles.brand}>
              <LogoIcon className={styles.brandIcon} />
              <span className={styles.brandName}>timedefora</span>
            </div>
            <span className={styles.statusBadge} data-kind={active ? 'maintenance' : 'unavailable'}>
              <span className={styles.statusDot} aria-hidden="true" />
              {active ? 'Manutenção em andamento' : 'Indisponível no momento'}
            </span>
          </header>

          <div className={styles.body} aria-live="polite">
            <h1 id="maintenance-title" className={styles.title}>{title}</h1>
            <p className={styles.message}>{message}</p>
          </div>

          {status?.ends_at && (
            <div className={styles.etaCard} data-overdue={status.overdue ? 'true' : 'false'}>
              <span className={styles.etaLabel}>
                {status.overdue ? 'Manutenção em andamento' : 'Previsão de retorno'}
              </span>
              {status.overdue ? (
                <>
                  <p className={styles.etaValue}>Previsão de retorno em atualização</p>
                  <p className={styles.etaNote}>
                    O horário previsto anterior ({formattedEnd}, horário de Brasília) já passou. Seguimos trabalhando na conclusão.
                  </p>
                </>
              ) : (
                <>
                  <p className={styles.etaValue}>
                    <time dateTime={status.ends_at}>{formattedEnd}</time> (horário de Brasília)
                  </p>
                  <p className={styles.etaNote}>
                    O horário é uma estimativa e pode variar conforme a conclusão dos ajustes.
                  </p>
                </>
              )}
            </div>
          )}

          {playing ? <MaintenanceGame /> : (
            <button type="button" className={styles.playButton} onClick={() => setPlaying(true)}>▶ Jogar enquanto espera</button>
          )}

          <div className={styles.footer}>
            <p className={styles.hint}>Agradecemos pela paciência. Volte em alguns instantes.</p>
            {/* O público não recebe link para nenhuma tela. A equipe entra pelo endereço /entrar;
                quem já está logado como superadmin ainda precisa concluir o MFA. */}
            {active && me?.roles.includes('superadmin') && (
              <Link className={styles.authLink} href="/mfa">{me.mfa_enabled ? 'Verificar código' : 'Ativar autenticação em dois fatores'}</Link>
            )}
          </div>
        </section>
      </main></>
    );
  }

  return <>
    {loading}
    {(status?.state === 'scheduled' || (active && superadmin)) && <div style={{ position: 'sticky', top: 0, zIndex: 40 }}>
      <Alert inline kind="warn">
        {active ? 'Sistema em manutenção.' : `Manutenção programada de ${maintenanceDate(status.starts_at)} a ${maintenanceDate(status.ends_at)} (Brasília).`}
      </Alert>
    </div>}
    {children}
  </>;
}
