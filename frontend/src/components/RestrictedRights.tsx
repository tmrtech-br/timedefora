'use client';
import Link from 'next/link';
import { useRouter } from 'next/navigation';
import AccountDeletion from '@/components/AccountDeletion';
import { useAuth } from '@/lib/auth';
import styles from './Restricted.module.css';

/** Card 655: o que continua disponível para quem ainda não aceitou os termos. */
export default function RestrictedRights() {
  const router = useRouter();
  const { logout } = useAuth();
  return (
    <div className={styles.rights}>
      <span>Mesmo sem aceitar:</span>
      <div className={styles.links}>
        <Link className="link-purple" href="/suporte">Falar com o suporte</Link>
        <Link className="link-purple" href="/suporte?assunto=reembolso">Pedir reembolso de valor pago</Link>
        <AccountDeletion restricted closeLabel="Voltar ao aceite" onDefinePassword={() => router.push('/perfil')} />
        <button type="button" className="link-purple" onClick={async () => { await logout(); router.push('/entrar'); }}>Sair da conta</button>
      </div>
    </div>
  );
}
