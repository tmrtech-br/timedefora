'use client';

import Link from 'next/link';
import { useEffect, useRef, useState } from 'react';
import { Headphones, Hourglass, Landmark, LifeBuoy, ScrollText, Tag } from 'lucide-react';
import StreamerDashboard from '@/components/streamer/StreamerDashboard';
import RetainedScreen, { RetainedBanner, useRetained } from '@/components/RetainedValue';
import { PayoutSetup } from '@/components/StripeOnboarding';
import SupportPanel from '@/components/SupportPanel';
import { Alert } from '@/components/ui';
import RoleTerm from '@/components/RoleTerm';
import { useProgramTerms } from '@/components/owner/OwnerEnrollment';
import { portalMenuItems, shownTab, termMenuItems, visibleMenuItems } from '@/lib/streamerPortal.mjs';
import type { PortalTabId } from '@/lib/streamerPortalTypes';
import type { LinkedStreamerAccess } from '@/lib/useStreamerAccess';
import styles from './StreamerDashboard.module.css';

const STREAMER_ICONS = {
  dashboard: Tag,
  retido: Hourglass,
  recebimento: Landmark,
  suporte: Headphones,
} as const;

type StreamerTab = keyof typeof STREAMER_ICONS;

const STREAMER_MENU = portalMenuItems('streamer').map((item) => ({
  id: item.id as StreamerTab,
  label: item.label,
  icon: STREAMER_ICONS[item.id as StreamerTab],
}));

type Tab = StreamerTab | ReturnType<typeof termMenuItems>[number]['id'];
const TERM_TABS = ['termo-streamer', 'termo-proprietario'];

/**
 * Card 597 (S3): Portal exclusivo do streamer puro.
 * Nunca exibe Cadastro ou Ajuda e não consulta endpoints exclusivos de proprietário.
 */
export default function StreamerPortal({
  access,
  onReloadAccess,
}: {
  access: LinkedStreamerAccess;
  onReloadAccess: () => void;
}) {
  // Card 667: perfil duplo sem o aceite de proprietário: só a parte de streamer funciona, e a tela avisa.
  const program = useProgramTerms(Boolean(access.is_owner));
  const ownerPending = Boolean(program.data?.is_owner && !program.data.accepted_at);
  const [tab, setTab] = useState<Tab>('dashboard');
  const [supportOpen, setSupportOpen] = useState(false);
  const menu = useRef<HTMLElement>(null);

  const retained = useRetained('streamer');
  const items = visibleMenuItems(STREAMER_MENU, Boolean(retained));
  const termItems = termMenuItems({ streamer: true, owner: access.is_owner,
    pending: { streamer: !access.terms?.accepted_at, owner: ownerPending } });
  const term = termItems.find((item) => item.id === tab);
  // O link do e-mail (#retido) espera a resposta; sem o recurso, fica no Resumo.
  const shown: Tab = shownTab(tab, termItems, Boolean(retained));

  useEffect(() => {
    const fromHash = () => {
      const h = window.location.hash.slice(1) as PortalTabId;
      const found = STREAMER_MENU.find((item) => item.id === h);
      setTab(found ? found.id : TERM_TABS.includes(h) ? (h as string as Tab) : 'dashboard');
    };
    fromHash();
    window.addEventListener('hashchange', fromHash);
    return () => window.removeEventListener('hashchange', fromHash);
  }, []);

  const go = (id: Tab) => {
    setTab(id);
    try {
      window.history.replaceState(null, '', `#${id}`);
    } catch {
      /* ambiente sem history */
    }
  };

  useEffect(() => {
    const box = menu.current;
    const on = box?.querySelector('[aria-current]');
    if (box && on) {
      box.scrollLeft += on.getBoundingClientRect().left - box.getBoundingClientRect().left - (box.clientWidth - on.clientWidth) / 2;
    }
  }, [shown, items.length]);

  const title = STREAMER_MENU.find((item) => item.id === shown)?.label;
  const streamerPix = {
    hasPix: access.has_pix ?? null,
    masked: access.pix_masked ?? access.destination_masked ?? null,
    keyType: access.pix_key_type ?? null,
  };

  return (
    <div className="admin-grid owner-portal">
      <nav ref={menu} className="admin-nav" aria-label="Menu do portal do streamer">
        {items.map((m) => (
          <a
            key={m.id}
            href={`#${m.id}`}
            className={shown === m.id ? 'on' : ''}
            aria-current={shown === m.id ? 'page' : undefined}
            onClick={(e) => {
              e.preventDefault();
              go(m.id);
            }}
          >
            <m.icon size={16} aria-hidden />
            {m.label}
          </a>
        ))}
        {termItems.map((m) => (
          <a
            key={m.id}
            href={`#${m.id}`}
            className={shown === m.id ? 'on' : ''}
            aria-current={shown === m.id ? 'page' : undefined}
            onClick={(e) => {
              e.preventDefault();
              go(m.id);
            }}
          >
            <ScrollText size={16} aria-hidden />
            {m.label}
            {m.pending && <span className="pill amber">aceitar</span>}
          </a>
        ))}
      </nav>

      <div className="stack">
        {ownerPending && (
          <Alert inline kind="warn">
            <span>
              <b>Falta aceitar o Termo do Proprietário.</b> Consoles, horários e recebimentos de aluguel ficam bloqueados.{' '}
              <Link className="link-purple" href="/proprietario/termos">Ler e aceitar</Link>
            </span>
          </Alert>
        )}
        {!ownerPending && access.owner_authorized && (
          <div className={`card ${styles.ownerLinkBar}`}>
            <span className="small muted">
              {access.is_owner
                ? 'Você também é proprietário: acesse o resumo completo de consoles e cupons no seu portal unificado.'
                : 'Sua conta está liberada para se cadastrar também como proprietário.'}
            </span>
            <Link className="btn sm" href="/proprietario">
              {access.is_owner ? 'Portal do proprietário' : 'Cadastro de proprietário'}
            </Link>
          </div>
        )}

        {shown !== 'dashboard' && !term && <h2 className="owner-title">{title}</h2>}
        {term && <RoleTerm key={term.role} role={term.role} />}

        {shown === 'dashboard' && retained && <RetainedBanner data={retained} onOpen={() => go('retido')} />}
        {shown === 'retido' && (
          <RetainedScreen roles={['streamer']} onGoBanking={() => go('recebimento')} onSupport={() => setSupportOpen(true)} />
        )}

        {shown === 'dashboard' && (
          <StreamerDashboard
            streamerName={access.name}
            isDual={false}
            onGoBanking={() => go('recebimento')}
            onTermsRequired={onReloadAccess}
          />
        )}

        {shown === 'recebimento' && (
          <section id="recebimento">
            <PayoutSetup
              showPix={false}
              profile="streamer"
              streamerPix={streamerPix}
              streamerTermsPending={!access.terms?.accepted_at}
              streamerArchived={access.status === 'archived'}
              onGoSupport={() => go('suporte')}
            />
          </section>
        )}

        {shown === 'suporte' && (
          <StreamerSupport
            onSupport={() => setSupportOpen(true)}
            onGoBanking={() => go('recebimento')}
          />
        )}
      </div>

      <SupportPanel
        open={supportOpen}
        onClose={() => setSupportOpen(false)}
        defaultSubject="Portal do streamer"
        dialogLabel="Suporte do streamer"
      />
    </div>
  );
}

function StreamerSupport({ onSupport, onGoBanking }: { onSupport: () => void; onGoBanking: () => void }) {
  return (
    <section className="stack" id="suporte">
      <div className="card stack">
        <h2 style={{ margin: 0 }}>Falar com a equipe</h2>
        <p className="muted" style={{ margin: 0 }}>
          Abra um chamado para dúvidas sobre seu cupom, comissões, repasses ou troca de chave Pix. Acompanhe as respostas pelo site e por e-mail.
        </p>
        <div className="row">
          <button type="button" className="btn primary" onClick={onSupport}>
            <LifeBuoy size={16} aria-hidden />
            Falar com o suporte
          </button>
          <Link className="btn" href="/suporte">Meus chamados</Link>
        </div>
      </div>

      <div className="card how-rules">
        <h2>Antes de abrir um chamado</h2>
        <ul>
          <li>
            <Tag size={18} aria-hidden />
            <span>Dúvida sobre uma venda retida ou cancelada? Veja o motivo na tabela <b>Vendas com cupom</b> do seu Resumo.</span>
          </li>
          <li>
            <Landmark size={18} aria-hidden />
            <span>
              Repasse retido ou quer alterar sua chave Pix? Confira o estado da sua conta em{' '}
              <button type="button" className={styles.inlineLinkBtn} onClick={onGoBanking}>
                Configurações de recebimento
              </button>{' '}
              ou peça a troca pelo suporte.
            </span>
          </li>
        </ul>
      </div>
    </section>
  );
}
