'use client';

import Link from 'next/link';
import { useEffect, useState, useRef } from 'react';
import { BarChart3, CircleHelp, Headphones, Hourglass, Landmark, LifeBuoy, MonitorSmartphone, ScrollText } from 'lucide-react';
import { Alert } from '@/components/ui';
import { useApi } from '@/lib/hooks';
import { useAuth } from '@/lib/auth';
import OwnerDashboard from '@/components/owner/OwnerDashboard';
import OwnerConsoles from '@/components/owner/OwnerConsoles';
import OwnerHelp from '@/components/owner/OwnerHelp';
import RetainedScreen, { RetainedBanner, useRetained, type RetainedRole } from '@/components/RetainedValue';
import { PayoutNotice } from '@/components/owner/PayoutGate';
import { PartnershipStandalone } from '@/components/streamer/Partnership';
import StreamerDashboard from '@/components/streamer/StreamerDashboard';
import streamerStyles from '@/components/streamer/StreamerDashboard.module.css';
import { PayoutSetup } from '@/components/StripeOnboarding';
import SupportPanel from '@/components/SupportPanel';
import type { OwnerConsole, PsnAccount } from '@/components/owner/shared';
import { portalMenuItems, visibleMenuItems } from '@/lib/streamerPortal.mjs';
import RoleTerm from '@/components/RoleTerm';
import { shownTab, termMenuItems } from '@/lib/streamerPortal.mjs';
import type { PortalTabId } from '@/lib/streamerPortalTypes';
import { type LinkedStreamerAccess } from '@/lib/useStreamerAccess';

const MENU_ICONS: Record<PortalTabId, typeof BarChart3> = {
  dashboard: BarChart3,
  cadastro: MonitorSmartphone,
  retido: Hourglass,
  recebimento: Landmark,
  suporte: Headphones,
  ajuda: CircleHelp,
};
type Tab = PortalTabId | ReturnType<typeof termMenuItems>[number]['id'];
type SummaryView = 'console' | 'cupons';

/** Visão da equipe sobre o portal de outra pessoa: consultar pode, alterar ou enviar não. */
const ReadOnlyNotice = () => <Alert inline kind="info">Visualização: somente o proprietário altera.</Alert>;

/** Portal do proprietário (e perfil duplo proprietário + streamer): um menu por assunto. */
export default function OwnerInventory({
  readOnly = false,
  ownerTermsPending = false,
  isStreamer = false,
  streamerAccess = null,
  streamerError = null,
  onRetryStreamer,
}: {
  readOnly?: boolean;
  ownerTermsPending?: boolean;
  isStreamer?: boolean;
  streamerAccess?: LinkedStreamerAccess | null;
  streamerError?: { message: string; code?: string } | null;
  onRetryStreamer?: () => void;
}) {
  const consoles = useApi<OwnerConsole[]>('/owner/consoles');
  const accounts = useApi<PsnAccount[]>('/owner/psn-accounts', 8000);   // a equipe pode desativar a conta
  const [tab, setTab] = useState<Tab>('dashboard');
  const [summaryView, setSummaryView] = useState<SummaryView>('console');
  const [supportOpen, setSupportOpen] = useState(false);
  const { me } = useAuth();
  const isDual = !readOnly && isStreamer;
  // Cupons só entram com o aceite em dia: sem ele o servidor recusa a consulta.
  const ownerRetained = useRetained('owner');
  const couponRetained = useRetained(isDual && streamerAccess?.terms?.accepted_at ? 'streamer' : null);
  const retained = [{ role: 'owner' as RetainedRole, data: ownerRetained }, { role: 'streamer' as RetainedRole, data: couponRetained }]
    .flatMap(({ role, data }) => data ? [{ role, data }] : []);
  const menuItems = visibleMenuItems(portalMenuItems(isDual ? 'dual' : 'owner'), retained.length > 0).map((item) => ({
    ...item,
    icon: MENU_ICONS[item.id],
  }));
  // Card 667: a visão da equipe não abre termos de outra pessoa.
  const termItems = readOnly ? [] : termMenuItems({ owner: true, streamer: isDual,
    pending: { owner: ownerTermsPending, streamer: Boolean(streamerAccess && !streamerAccess.terms?.accepted_at) } });
  const openSupport = () => setSupportOpen(true);
  const hasSubmitted = !!consoles.data?.some((c) => c.review_status === 'submitted');
  const reloadConsoles = consoles.reload;
  useEffect(() => {
    if (!hasSubmitted) return;
    const refresh = () => {
      if (document.visibilityState === 'visible') void reloadConsoles();
    };
    const timer = setInterval(refresh, 15000);
    document.addEventListener('visibilitychange', refresh);
    return () => {
      clearInterval(timer);
      document.removeEventListener('visibilitychange', refresh);
    };
  }, [hasSubmitted, reloadConsoles]);
  useEffect(() => {
    const fromHash = () => {
      const h = window.location.hash.slice(1);
      if (['psn', 'jogos', 'disponibilidade', 'roteiros'].includes(h)) {
        window.history.replaceState(null, '', '#cadastro');
        setTab('cadastro');
      } else if (h === 'cupons' && isDual) {
        setTab('dashboard');
        setSummaryView('cupons');
      } else {
        const valid = ['dashboard', 'cadastro', 'retido', 'recebimento', 'suporte', 'ajuda', 'termo-proprietario',
          ...(isDual ? ['termo-streamer'] : [])];
        setTab(valid.includes(h) ? (h as Tab) : 'dashboard');
      }
    };
    fromHash();
    window.addEventListener('hashchange', fromHash);
    return () => window.removeEventListener('hashchange', fromHash);
  }, [isDual]);
  const go = (id: Tab) => { setTab(id); try { window.history.replaceState(null, '', `#${id}`); } catch { /* */ } };
  // O link do e-mail (#retido) espera a resposta; sem o recurso, fica no Resumo.
  const shown: Tab = shownTab(tab, termItems, retained.length > 0);
  const title = menuItems.find((m) => m.id === shown)?.label;
  const term = termItems.find((item) => item.id === shown);
  // Card 503 (O11): no celular as abas ficam numa linha só; a aberta aparece sem precisar rolar.
  const menu = useRef<HTMLElement>(null);
  useEffect(() => {
    const box = menu.current, on = box?.querySelector('[aria-current]');
    if (box && on) box.scrollLeft += on.getBoundingClientRect().left - box.getBoundingClientRect().left - (box.clientWidth - on.clientWidth) / 2;
  }, [shown, menuItems.length]);

  const streamerPix = streamerAccess
    ? {
        hasPix: streamerAccess.has_pix ?? null,
        masked: streamerAccess.pix_masked ?? streamerAccess.destination_masked ?? null,
        keyType: streamerAccess.pix_key_type ?? null,
        sameAsOwnerPix: streamerAccess.same_as_owner_pix ?? null,
      }
    : null;
  const streamerTermsPending = Boolean(streamerAccess && !streamerAccess.terms?.accepted_at);
  const streamerArchived = Boolean(streamerAccess && streamerAccess.status === 'archived');
  const showStreamerCheckError = Boolean(!readOnly && streamerError && streamerError.code !== 'email_not_verified');
  const supportSubject = isDual ? (summaryView === 'cupons' ? 'Portal do streamer' : 'Meu portal') : 'Portal do proprietário';
  const supportLabel = isDual ? (summaryView === 'cupons' ? 'Suporte do streamer' : 'Suporte do portal') : 'Suporte do proprietário';

  return <div className="admin-grid owner-portal">
    <nav ref={menu} className="admin-nav" aria-label={isDual ? 'Menu do portal' : 'Menu do proprietário'}>
      {menuItems.map((m) => <a key={m.id} href={`#${m.id}`} className={shown === m.id ? 'on' : ''} aria-current={shown === m.id ? 'page' : undefined}
        onClick={(e) => { e.preventDefault(); go(m.id); }}><m.icon size={16} aria-hidden />{m.label}</a>)}
      {termItems.map((m) => <a key={m.id} href={`#${m.id}`} className={shown === m.id ? 'on' : ''} aria-current={shown === m.id ? 'page' : undefined}
        onClick={(e) => { e.preventDefault(); go(m.id); }}><ScrollText size={16} aria-hidden />{m.label}{m.pending && <span className="pill amber">aceitar</span>}</a>)}
    </nav>
    <div className="stack">
      {shown !== 'dashboard' && !term && <h2 className="owner-title">{title}</h2>}
      {term && <RoleTerm key={term.role} role={term.role} />}
      {consoles.error && <Alert inline kind="error">{consoles.error.message}</Alert>}
      {showStreamerCheckError && (
        <Alert inline kind="warn">
          <span>
            Não foi possível verificar seu acesso de streamer agora.{' '}
            {onRetryStreamer && <button type="button" className="btn sm" onClick={onRetryStreamer}>Tentar novamente</button>}
          </span>
        </Alert>
      )}
      {readOnly && ['cadastro', 'recebimento', 'suporte'].includes(shown) && <ReadOnlyNotice />}
      {shown === 'dashboard' && !readOnly && (!isDual || summaryView === 'console') && <PayoutNotice />}
      {shown === 'dashboard' && retained.map(({ role, data }) => (!isDual || (summaryView === 'cupons') === (role === 'streamer'))
        && <RetainedBanner key={role} data={data} onOpen={() => go('retido')} />)}
      {shown === 'retido' && <RetainedScreen roles={retained.map((r) => r.role)} onGoBanking={readOnly ? undefined : () => go('recebimento')}
        onSupport={readOnly ? undefined : openSupport} />}
      {shown === 'dashboard' && (
        isDual ? (
          <div className="stack">
            <div className={streamerStyles.dualSwitchBar}>
              <div className="viz-segment" role="group" aria-label="O que mostrar no Resumo">
                <button
                  type="button"
                  aria-pressed={summaryView === 'console'}
                  onClick={() => setSummaryView('console')}
                >
                  Console
                </button>
                <button
                  type="button"
                  aria-pressed={summaryView === 'cupons'}
                  onClick={() => setSummaryView('cupons')}
                >
                  Cupons
                </button>
              </div>
            </div>
            {summaryView === 'console' ? (
              <OwnerDashboard />
            ) : streamerTermsPending ? (
              <>
                {!readOnly && <PartnershipStandalone />}
                <section className="card stack" aria-labelledby="dual-streamer-terms-title">
                  <h2 id="dual-streamer-terms-title" style={{ margin: 0 }}>Aceite os termos do streamer para ver seus cupons</h2>
                  <Alert inline kind="warn">
                    Sua conta já está vinculada como streamer, mas os termos vigentes da parceria ainda precisam ser aceitos.
                  </Alert>
                  <div className="row">
                    <Link className="btn primary" href="/streamer">Ler e aceitar os termos</Link>
                  </div>
                </section>
              </>
            ) : (
              <StreamerDashboard
                streamerName={streamerAccess?.name}
                isDual
                onGoBanking={() => go('recebimento')}
              />
            )}
          </div>
        ) : (
          <OwnerDashboard />
        )
      )}
      {shown === 'cadastro' && me && <OwnerConsoles key={me.id} ownerId={me.id} consoles={consoles.data} accounts={accounts.data}
        reload={consoles.reload} reloadAccounts={accounts.reload} onSupport={openSupport} readOnly={readOnly} />}
      {shown === 'recebimento' && (
        <Payments
          readOnly={readOnly}
          profile={isDual ? 'dual' : 'owner'}
          ownerTermsPending={ownerTermsPending}
          streamerPix={streamerPix}
          streamerTermsPending={streamerTermsPending}
          streamerArchived={streamerArchived}
          onGoSupport={() => go('suporte')}
          onGoSummary={() => go('dashboard')}
        />
      )}
      {shown === 'suporte' && <Support onSupport={openSupport} readOnly={readOnly} isDual={isDual} />}
      {shown === 'ajuda' && <OwnerHelp onSupport={readOnly ? undefined : openSupport} />}
    </div>
    {!readOnly && (
      <SupportPanel
        open={supportOpen}
        onClose={() => setSupportOpen(false)}
        defaultSubject={supportSubject}
        dialogLabel={supportLabel}
        matchSubjects={isDual ? ['Portal do proprietário', 'Meu portal', 'Portal do streamer'] : undefined}
      />
    )}
  </div>;
}

function Payments({
  readOnly = false,
  profile = 'owner',
  ownerTermsPending = false,
  streamerPix = null,
  streamerTermsPending = false,
  streamerArchived = false,
  onGoSupport,
  onGoSummary,
}: {
  readOnly?: boolean;
  profile?: 'owner' | 'dual';
  ownerTermsPending?: boolean;
  streamerPix?: { hasPix?: boolean | null; masked?: string | null; keyType?: string | null; sameAsOwnerPix?: boolean | null } | null;
  streamerTermsPending?: boolean;
  streamerArchived?: boolean;
  onGoSupport?: () => void;
  onGoSummary?: () => void;
} = {}) {
  return (
    <section id="recebimento">
      <PayoutSetup showPix readOnly={readOnly} profile={profile} ownerTermsPending={ownerTermsPending} streamerPix={streamerPix} streamerTermsPending={streamerTermsPending} streamerArchived={streamerArchived} onGoSupport={onGoSupport} onGoSummary={onGoSummary} />
    </section>
  );
}

function Support({ onSupport, readOnly, isDual = false }: { onSupport: () => void; readOnly: boolean; isDual?: boolean }) {
  return <section className="stack" id="suporte">
    <div className="card stack">
      <h2 style={{ margin: 0 }}>Falar com a equipe</h2>
      <p className="muted" style={{ margin: 0 }}>
        {isDual
          ? 'Abra um chamado sobre seus consoles, cupons, comissões ou repasses e acompanhe as respostas pelo site e por e-mail.'
          : 'Abra um chamado e acompanhe as respostas pelo site e por e-mail. Informe o nome do console no assunto para agilizar.'}
      </p>
      <div className="row">
        <button className="btn primary" onClick={onSupport} disabled={readOnly}><LifeBuoy size={16} aria-hidden />Falar com o suporte</button>
        {/* "Meus chamados" é de quem está logado, não do proprietário visualizado. */}
        {!readOnly && <Link className="btn" href="/suporte">Meus chamados</Link>}
      </div>
    </div>
    <div className="card how-rules"><h2>Antes de abrir um chamado</h2>
      <ul>
        <li><CircleHelp size={18} aria-hidden /><span>Veja o passo a passo em <a className="link-purple" href="#ajuda">Ajuda</a>.</span></li>
        <li><MonitorSmartphone size={18} aria-hidden /><span>Cadastro recusado? Leia as observações da equipe em Cadastro de console, ajuste e envie de novo.</span></li>
        <li><Landmark size={18} aria-hidden /><span>Repasse atrasado? Confira se sua chave Pix está cadastrada em Configurações de recebimento.</span></li>
      </ul></div>
  </section>;
}
