'use client';
import { OwnerActionRecovery } from './OwnerActionRecovery';
import styles from './OwnerTermsBanner.module.css';

/** `first`: o proprietário nunca aceitou nenhuma versão (O5). */
export default function OwnerTermsBanner({ first = false }: { first?: boolean }) {
  return <aside className={styles.banner} aria-labelledby="owner-terms-pending" role="status">
    <div><h2 id="owner-terms-pending">{first ? 'Aceite os termos do proprietário' : 'Os termos do proprietário foram atualizados'}</h2>
      <p>{first ? 'Leia e aceite os termos do proprietário para continuar.' : 'Aceite a versão vigente dos termos do proprietário para continuar.'} O aceite é necessário para vincular contas e salvar alterações no portal.</p></div>
    <OwnerActionRecovery code="owner_terms_outdated" />
  </aside>;
}
