'use client';
import { OwnerActionRecovery } from './OwnerActionRecovery';
import styles from './OwnerTermsBanner.module.css';

export default function OwnerTermsBanner() {
  return <aside className={styles.banner} aria-labelledby="owner-terms-pending" role="status">
    <div><h2 id="owner-terms-pending">Os termos do proprietário foram atualizados</h2>
      <p>Aceite a versão vigente dos termos do proprietário para continuar. O aceite é necessário para vincular contas e salvar alterações no portal.</p></div>
    <OwnerActionRecovery code="owner_terms_outdated" />
  </aside>;
}
