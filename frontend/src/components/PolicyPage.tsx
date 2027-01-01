'use client';
import Link from 'next/link';
import { useEffect, useRef, useState } from 'react';
import { ArrowUp, CalendarCheck2, ChevronDown, FileText, Printer, ScrollText, ShieldCheck, Undo2 } from 'lucide-react';
import StatusPanel from './StatusPanel';
import { Skeleton } from './ui';
import { useApi } from '@/lib/hooks';

const onlyDate = (iso: string) => new Date(iso).toLocaleDateString('pt-BR', { timeZone: 'America/Fortaleza' });

type Kind = 'terms' | 'privacy' | 'cancellation';
type Policy = { title: string; body: string; version: string; published_at: string; requires_legal_review: boolean };

const META: Record<Kind, { icon: typeof FileText; eyebrow: string; lead: string }> = {
  terms: { icon: ScrollText, eyebrow: 'Termos de Uso', lead: 'As regras para jogar, pagar e usar a timedefora com segurança.' },
  privacy: { icon: ShieldCheck, eyebrow: 'Privacidade · LGPD', lead: 'Quais dados usamos, por quê, com quem compartilhamos e como exercer seus direitos.' },
  cancellation: { icon: Undo2, eyebrow: 'Cancelamento e reembolso', lead: 'O que acontece com a sua reserva em cada situação — com prazos claros.' },
};
const OTHERS: [Kind, string, string][] = [['terms', '/termos', 'Termos de Uso'], ['privacy', '/privacidade', 'Privacidade'],
  ['cancellation', '/politica-cancelamento', 'Cancelamento e reembolso']];

/** Divide o texto em introdução e cláusulas ("## Título"). */
export function policySections(body: string) {
  const lines = body.split('\n');
  const intro: string[] = [];
  const sections: { title: string; paragraphs: string[] }[] = [];
  for (const raw of lines) {
    const line = raw.trim();
    if (line.startsWith('## ')) sections.push({ title: line.slice(3), paragraphs: [] });
    else if (line) (sections.length ? sections[sections.length - 1].paragraphs : intro).push(line);
  }
  return { intro, sections };
}

export const slug = (s: string) => s.normalize('NFD').replace(/[̀-ͯ]/g, '').toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-|-$/g, '');

export default function PolicyPage({ kind }: { kind: Kind }) {
  const { data, error, reload } = useApi<Policy>(`/policies/${kind}`);
  const [indexOpen, setIndexOpen] = useState(false);
  const [pastIndex, setPastIndex] = useState(false);
  const index = useRef<HTMLElement>(null);
  // No celular o índice sai da tela; um botão leva de volta a ele.
  useEffect(() => {
    const node = index.current;
    if (!node) return;
    const observer = new IntersectionObserver(([entry]) => setPastIndex(!entry.isIntersecting && entry.boundingClientRect.bottom < 0));
    observer.observe(node);
    return () => observer.disconnect();
  }, [data]);
  if (error && !data) return (
    <StatusPanel kind="error" title="Não foi possível abrir o documento"
      actions={<button type="button" className="btn primary" onClick={() => void reload()}>Tentar novamente</button>}>
      <p>{error.message}</p>
    </StatusPanel>
  );
  if (!data) return <Skeleton h={300} />;
  const { intro, sections } = policySections(data.body);
  const meta = META[kind];
  const Icon = meta.icon;
  return (
    <div className="legal">
      <header className="legal-hero">
        <span className="legal-hero-icon"><Icon size={30} aria-hidden /></span>
        <div>
          <span className="legal-eyebrow">{meta.eyebrow}</span>
          <h1>{data.title}</h1>
          <p>{meta.lead}</p>
          <div className="legal-meta">
            <span><FileText size={14} aria-hidden />Versão {data.version}</span>
            <span><CalendarCheck2 size={14} aria-hidden />Vigente desde {onlyDate(data.published_at)}</span>
            <button type="button" className="legal-print" onClick={() => window.print()}><Printer size={14} aria-hidden />Imprimir / salvar PDF</button>
          </div>
        </div>
      </header>
      {data.requires_legal_review && <StatusPanel kind="warn" title="Documento em rascunho: precisa de revisão jurídica antes da operação comercial." />}
      <div className="legal-layout">
        <nav ref={index} id="indice" className="legal-toc" aria-label="Índice" data-open={indexOpen}>
          <button type="button" className="legal-toc-toggle" aria-expanded={indexOpen} onClick={() => setIndexOpen(!indexOpen)}>Índice do documento<ChevronDown size={18} aria-hidden /></button>
          <div className="legal-toc-list">
            <b>Neste documento</b>
            <ol>{sections.map((s) => <li key={s.title}><a href={`#${slug(s.title)}`} onClick={() => setIndexOpen(false)}>{s.title}</a></li>)}</ol>
            <b className="legal-toc-other">Outros documentos</b>
            <ul>{OTHERS.filter(([k]) => k !== kind).map(([k, href, label]) => <li key={k}><Link href={href}>{label}</Link></li>)}</ul>
          </div>
        </nav>
        <article className="legal-body">
          {intro.length > 0 && <section className="legal-intro">{intro.map((p, i) => <p key={i}>{p}</p>)}</section>}
          {sections.map((s, i) => <section key={s.title} id={slug(s.title)} className="legal-section" style={{ '--i': i } as React.CSSProperties}>
            <h2>{s.title}</h2>
            {s.paragraphs.map((p, j) => <p key={j}>{p}</p>)}
          </section>)}
        </article>
      </div>
      {pastIndex && <button type="button" className="btn legal-back" onClick={() => { setIndexOpen(true); index.current?.scrollIntoView({ block: 'start' }); }}><ArrowUp size={16} aria-hidden />Voltar ao índice</button>}
    </div>
  );
}
