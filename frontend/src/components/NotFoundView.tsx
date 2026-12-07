import Link from 'next/link';
import { Gamepad2, Home, Search } from 'lucide-react';
import styles from './NotFoundView.module.css';

/** Tela de "não encontrado" do site: usada pelo not-found do App Router e pelas páginas dinâmicas quando a API responde 404. */
export default function NotFoundView({ title = 'Fase não encontrada', message = 'O endereço que você abriu não existe ou foi movido. Volte ao catálogo e escolha outro jogo.' }: { title?: string; message?: string }) {
  return (
    <section className={styles.wrap} aria-labelledby="nf-title">
      <div className={styles.code} aria-hidden>
        <span>4</span>
        <span className={styles.pad}><Gamepad2 size={64} strokeWidth={1.6} /></span>
        <span>4</span>
      </div>
      <h1 id="nf-title" className={styles.title}>{title}</h1>
      <p className={styles.text}>{message}</p>
      <div className={styles.actions}>
        <Link href="/jogos" className="btn primary"><Search size={16} aria-hidden /> Ver catálogo</Link>
        <Link href="/" className="btn"><Home size={16} aria-hidden /> Início</Link>
      </div>
    </section>
  );
}
