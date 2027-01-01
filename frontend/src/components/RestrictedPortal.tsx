'use client';
import Link from 'next/link';
import { useEffect, useState } from 'react';
import { LockKeyhole, ScrollText } from 'lucide-react';
import AuthCard from '@/components/AuthCard';
import RestrictedRights from '@/components/RestrictedRights';
import RoleTerm from '@/components/RoleTerm';
import { Alert } from '@/components/ui';
import { useProgramTerms } from '@/components/owner/OwnerEnrollment';
import type { ApiError } from '@/lib/api';
import { isStaff, useAuth } from '@/lib/auth';
import { notifyStreamerAccessChanged, useStreamerAccess } from '@/lib/useStreamerAccess';
import { portalMenuItems, termMenuItems, visibleMenuItems } from '@/lib/streamerPortal.mjs';
import styles from './Restricted.module.css';

const PORTALS = {
  owner: { name: 'o portal do proprietário', blocked: 'Consoles, horários e recebimentos ficam bloqueados.' },
  streamer: { name: 'o portal do streamer', blocked: 'Cupons, comissões e recebimentos ficam bloqueados.' },
};

/** Card 655: portal fechado até o aceite dos termos próprios, que continua cláusula a cláusula e com senha.
 * Card 667: o menu continua e o termo segue legível; só o resto do portal fica bloqueado. */
export default function RestrictedPortal({ portal, href, onAccept, menu = true }: {
  portal: keyof typeof PORTALS; href?: string; onAccept?: () => void; menu?: boolean;
}) {
  const { name, blocked } = PORTALS[portal];
  const { me } = useAuth();
  const staff = isStaff(me);
  const ownerRole = Boolean(me?.roles.includes('owner'));
  // A sessão não informa se a pessoa é streamer: quem responde é /streamer/access.
  const access = useStreamerAccess(menu && Boolean(me && !staff && me.email_verified && me.is_streamer !== false));
  const program = useProgramTerms(menu && ownerRole && !staff);
  const owner = portal === 'owner' || ownerRole;
  const streamer = portal === 'streamer' || Boolean(access.linked);
  const dual = owner && streamer;
  const termItems = termMenuItems({ owner, streamer, pending: {
    owner: portal === 'owner' || Boolean(program.data?.is_owner && !program.data.accepted_at),
    streamer: portal === 'streamer' || Boolean(access.linked && !access.linked.terms?.accepted_at),
  } });
  const items = visibleMenuItems(portalMenuItems(portal === 'streamer' ? 'streamer' : dual ? 'dual' : 'owner'), false);
  const [hash, setHash] = useState('');
  useEffect(() => {
    const fromHash = () => setHash(window.location.hash.slice(1));
    fromHash();
    window.addEventListener('hashchange', fromHash);
    return () => window.removeEventListener('hashchange', fromHash);
  }, []);
  const term = termItems.find((item) => item.id === hash);
  const active = term?.id ?? (items.some((item) => item.id === hash) ? hash : 'dashboard');
  const link = (id: string) => ({ href: `#${id}`, className: active === id ? 'on' : '', 'aria-current': active === id ? ('page' as const) : undefined });
  const locked = (
    <>
      <AuthCard title="Acesso restrito">
        <Alert inline kind="warn"><span><b>Sem aceitar os termos, você não consegue usar {name}.</b> {blocked}</span></Alert>
        <p className={styles.phrase}>Para liberar, leia e aceite cada cláusula e confirme com a sua senha.</p>
        {href
          ? <Link className="btn primary block" href={href}>Aceitar</Link>
          : <button type="button" className="btn primary block" onClick={onAccept}>Aceitar</button>}
      </AuthCard>
      <RestrictedRights />
    </>
  );
  if (!menu) return <div className="stack">{locked}</div>;
  return (
    <section>
      <h1>{dual ? 'Meu portal' : portal === 'owner' ? 'Portal do proprietário' : 'Portal do streamer'}</h1>
      <div className="admin-grid owner-portal">
        <nav className="admin-nav" aria-label="Menu do portal">
          {items.map((item) => <a key={item.id} {...link(item.id)} aria-label={`${item.label} (bloqueado)`}><LockKeyhole size={16} aria-hidden />{item.label}</a>)}
          {termItems.map((item) => <a key={item.id} {...link(item.id)}><ScrollText size={16} aria-hidden />{item.label}{item.pending && <span className="pill amber">aceitar</span>}</a>)}
        </nav>
        <div className="stack">
          {access.error && (access.error as ApiError).code !== 'email_not_verified' && <Alert inline kind="warn">
            <span>Não foi possível verificar seu acesso de streamer agora. <button type="button" className="btn sm" onClick={notifyStreamerAccessChanged}>Tentar novamente</button></span>
          </Alert>}
          {term ? <RoleTerm key={term.role} role={term.role} /> : locked}
        </div>
      </div>
    </section>
  );
}
