'use client';
import Link from 'next/link';
import { CalendarCheck2, FileText, Printer, ScrollText, ShieldCheck, Undo2 } from 'lucide-react';
import { Alert, ErrorBox, Skeleton } from './ui';
import { useApi } from '@/lib/hooks';
import { dateTime } from '@/lib/format';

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

const slug = (s: string) => s.normalize('NFD').replace(/[̀-ͯ]/g, '').toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-|-$/g, '');

export default function PolicyPage({ kind }: { kind: Kind }) {
  const { data, error } = useApi<Policy>(`/policies/${kind}`);
  if (error) return <ErrorBox error={error} />;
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
            <span><CalendarCheck2 size={14} aria-hidden />Vigente desde {dateTime(data.published_at)}</span>
            <button type="button" className="legal-print" onClick={() => window.print()}><Printer size={14} aria-hidden />Imprimir / salvar PDF</button>
          </div>
        </div>
      </header>
      {data.requires_legal_review && <Alert kind="warn">Documento em rascunho: precisa de revisão jurídica antes da operação comercial.</Alert>}
      <div className="legal-layout">
        <nav className="legal-toc" aria-label="Índice">
          <b>Neste documento</b>
          <ol>{sections.map((s) => <li key={s.title}><a href={`#${slug(s.title)}`}>{s.title}</a></li>)}</ol>
          <b className="legal-toc-other">Outros documentos</b>
          <ul>{OTHERS.filter(([k]) => k !== kind).map(([k, href, label]) => <li key={k}><Link href={href}>{label}</Link></li>)}</ul>
        </nav>
        <article className="legal-body">
          {intro.length > 0 && <section className="legal-intro">{intro.map((p, i) => <p key={i}>{p}</p>)}</section>}
          {sections.map((s, i) => <section key={s.title} id={slug(s.title)} className="legal-section" style={{ '--i': i } as React.CSSProperties}>
            <h2>{s.title}</h2>
            {s.paragraphs.map((p, j) => <p key={j}>{p}</p>)}
          </section>)}
        </article>
      </div>
    </div>
  );
}
