'use client';
import Link from 'next/link';
import AuthCard from '@/components/AuthCard';
import RestrictedRights from '@/components/RestrictedRights';
import { Alert } from '@/components/ui';
import styles from './Restricted.module.css';

const PORTALS = {
  owner: { name: 'o portal do proprietário', blocked: 'Consoles, horários e recebimentos ficam bloqueados.' },
  streamer: { name: 'o portal do streamer', blocked: 'Cupons, comissões e recebimentos ficam bloqueados.' },
};

/** Card 655: portal fechado até o aceite dos termos próprios, que continua cláusula a cláusula e com senha. */
export default function RestrictedPortal({ portal, href, onAccept }: { portal: keyof typeof PORTALS; href?: string; onAccept?: () => void }) {
  const { name, blocked } = PORTALS[portal];
  return (
    <div className="stack">
      <AuthCard title="Acesso restrito">
        <Alert inline kind="warn"><span><b>Sem aceitar os termos, você não consegue usar {name}.</b> {blocked}</span></Alert>
        <p className={styles.phrase}>Para liberar, leia e aceite cada cláusula e confirme com a sua senha.</p>
        {href
          ? <Link className="btn primary block" href={href}>Aceitar</Link>
          : <button type="button" className="btn primary block" onClick={onAccept}>Aceitar</button>}
      </AuthCard>
      <RestrictedRights />
    </div>
  );
}
