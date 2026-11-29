'use client';
import Link from 'next/link';
import { useState } from 'react';
import { FileText } from 'lucide-react';
import { policySections } from '@/components/PolicyPage';
import { ErrorBox, Loading, Modal, Switch } from '@/components/ui';
import { useApi } from '@/lib/hooks';
import styles from './support.module.css';

/** Categoria "Aluguel de console": o usuário abre os termos e marca, ele mesmo, que leu. */
export default function OwnerTermsCheck({ checked, onChange }: { checked: boolean; onChange: (checked: boolean) => void }) {
  const [open, setOpen] = useState(false);
  const { data, error, reload } = useApi<{ title: string; body: string }>(open ? '/owner/program-terms' : null);
  const { intro, sections } = data ? policySections(data.body) : { intro: [], sections: [] };
  return (
    <div className={styles.terms}>
      <button type="button" className={`btn ${styles.termsOpen}`} onClick={() => setOpen(true)}><FileText size={16} aria-hidden />Ler os termos para alugar o console</button>
      <Switch checked={checked} onChange={onChange} label="Li os termos para alugar o console." />
      <p className="small muted">Isso não é a adesão ao programa. Ela é feita no portal do proprietário, cláusula por cláusula.</p>
      {open && <Modal title={data?.title ?? 'Termos para alugar o console'} allowEscape onClose={() => setOpen(false)}>
        {error?.status === 403 ? <p>Para ler os termos, <Link className="link-purple" href="/verificar-email">confirme seu e-mail</Link>.</p>
          : error ? <ErrorBox error={error} onRetry={reload} /> : !data ? <Loading label="Carregando os termos…" /> : (
          <div className={styles.termsText} tabIndex={0} role="region" aria-label="Texto dos termos">
            {intro.map((p, i) => <p key={i}>{p}</p>)}
            {sections.map((s) => <section key={s.title}><h3>{s.title}</h3>{s.paragraphs.map((p, i) => <p key={i}>{p}</p>)}</section>)}
          </div>
        )}
      </Modal>}
    </div>
  );
}
