'use client';
import Link from 'next/link';
import { useState } from 'react';
import { CalendarCheck2, ChevronDown, CircleCheck, FileText, Printer, ScrollText } from 'lucide-react';
import AuthCard from './AuthCard';
import { policySections, slug } from './PolicyPage';
import { Alert, BlockError, Skeleton } from './ui';
import type { ApiError } from '@/lib/api';
import { useApi } from '@/lib/hooks';
import styles from './RoleTerm.module.css';

// Card 667: termo do streamer e do proprietário, só para a própria pessoa logada que tem o papel.
const ROLES = {
  streamer: {
    name: 'Termo do Streamer', who: 'streamers parceiros', portal: 'o portal do streamer', accept: '/streamer#aceitar',
    lead: 'As regras de cupons, comissões e repasses para quem divulga a timedefora.',
    blocked: 'Cupons, comissões e recebimentos ficam bloqueados.',
    guide: 'A parceria é por convite. Conheça o programa e, se recebeu um código por e-mail, vincule sua conta no portal do streamer.',
    join: ['/parceiro-streamer', 'Seja parceiro streamer'],
  },
  owner: {
    name: 'Termo do Proprietário', who: 'proprietários de console', portal: 'o portal do proprietário', accept: '/proprietario/termos',
    lead: 'As regras para disponibilizar seu console, receber pelas locações e proteger suas contas.',
    blocked: 'Consoles, horários e recebimentos ficam bloqueados.',
    guide: 'Quer colocar seu console para alugar? Conheça o programa e faça o cadastro de proprietário.',
    join: ['/alugue-seu-console', 'Alugue seu console'],
  },
} as const;

type Role = keyof typeof ROLES;
type Period = { version: string; valid_from: string; valid_until: string | null; accepted_at: string | null; changes: string[] };
type Current = Period & { title: string; body: string; history: Period[] };
type Text = Period & { title: string; body: string; is_current: boolean };

const day = (iso: string) => new Date(iso).toLocaleDateString('pt-BR', { timeZone: 'America/Fortaleza' });
const period = (v: Period) => `${day(v.valid_from)}${v.valid_until ? ` a ${day(v.valid_until)}` : ''}`;

function Denied({ role }: { role: Role }) {
  const { name, who, guide, join } = ROLES[role];
  return (
    <AuthCard title="Acesso restrito">
      <Alert inline kind="warn"><span><b>O {name} é só para {who}.</b> Sua conta não tem esse papel.</span></Alert>
      <p className="muted">{guide}</p>
      <Link className="btn primary block" href={join[0]}>{join[1]}</Link>
      <Link className="btn block" href="/suporte">Falar com o suporte</Link>
    </AuthCard>
  );
}

function Failure({ role, error, onRetry }: { role: Role; error: Error; onRetry: () => void }) {
  const { code, status } = error as ApiError;
  if (code === 'role_terms_forbidden') return <Denied role={role} />;
  if (code === 'email_not_verified') return <Alert inline kind="warn"><span>Confirme seu e-mail para ler o termo. <Link className="link-purple" href="/verificar-email">Verificar e-mail</Link></span></Alert>;
  // 404: o servidor ainda não tem a rota (o site é publicado antes do reinício da API).
  if (status === 404) return <Alert inline kind="info">Este termo ainda não está disponível aqui. Tente de novo em alguns minutos.</Alert>;
  return <BlockError what="o termo" error={error} onRetry={onRetry} />;
}

function Document({ role, data, current }: { role: Role; data: { title: string; body: string } & Period; current: boolean }) {
  const [indexOpen, setIndexOpen] = useState(false);
  const { intro, sections } = policySections(data.body);
  const { name, lead } = ROLES[role];
  return (
    <>
      <header className="legal-hero">
        <span className="legal-hero-icon"><ScrollText size={30} aria-hidden /></span>
        <div>
          <span className="legal-eyebrow">{name}</span>
          <h1>{data.title}</h1>
          <p>{lead}</p>
          <div className="legal-meta">
            <span><FileText size={14} aria-hidden />Versão {data.version}</span>
            <span><CalendarCheck2 size={14} aria-hidden />{current ? `Vigente desde ${day(data.valid_from)}` : `Valeu de ${period(data)}`}</span>
            <button type="button" className={`legal-print ${styles.controls}`} onClick={() => window.print()}><Printer size={14} aria-hidden />Imprimir / salvar PDF</button>
          </div>
        </div>
      </header>
      {current && data.changes.length > 0 && <section className={`card ${styles.changes}`}>
        <h2>O que mudou na versão {data.version}</h2>
        <ul>{data.changes.map((c) => <li key={c}>{c}</li>)}</ul>
      </section>}
      <div className="legal-layout">
        <nav className={`legal-toc ${styles.controls}`} aria-label="Índice" data-open={indexOpen}>
          <button type="button" className="legal-toc-toggle" aria-expanded={indexOpen} onClick={() => setIndexOpen(!indexOpen)}>Índice do documento<ChevronDown size={18} aria-hidden /></button>
          <div className="legal-toc-list">
            <b>Neste documento</b>
            {/* Rola até a cláusula sem trocar o #, que escolhe a aba do portal. */}
            <ol>{sections.map((s) => <li key={s.title}><a href={`#${slug(s.title)}`} onClick={(e) => {
              e.preventDefault();
              setIndexOpen(false);
              document.getElementById(slug(s.title))?.scrollIntoView({ block: 'start' });
            }}>{s.title}</a></li>)}</ol>
          </div>
        </nav>
        <article className="legal-body">
          {intro.length > 0 && <section className="legal-intro">{intro.map((p, i) => <p key={i}>{p}</p>)}</section>}
          {sections.map((s) => <section key={s.title} id={slug(s.title)} className="legal-section">
            <h2>{s.title}</h2>
            {s.paragraphs.map((p, j) => <p key={j}>{p}</p>)}
          </section>)}
        </article>
      </div>
    </>
  );
}

function OldVersion({ role, version, onBack }: { role: Role; version: string; onBack: () => void }) {
  const { data, error, reload } = useApi<Text>(`/role-terms/${role}/versions/${encodeURIComponent(version)}`);
  return (
    <div className={styles.term}>
      <div className={styles.controls}><button type="button" className="btn sm" onClick={onBack}>Voltar à versão atual e ao histórico</button></div>
      {error && !data && <Failure role={role} error={error} onRetry={reload} />}
      {!data && !error && <Skeleton h={300} />}
      {data && <>
        {!data.is_current && <Alert inline kind="warn"><span><b>Versão antiga: não vale mais.</b> Valeu de {period(data)}.{data.accepted_at && ` Aceito por você em ${day(data.accepted_at)}.`}</span></Alert>}
        <Document role={role} data={data} current={data.is_current} />
      </>}
    </div>
  );
}

export default function RoleTerm({ role }: { role: Role }) {
  const { data, error, reload } = useApi<Current>(`/role-terms/${role}`);
  const [version, setVersion] = useState<string | null>(null);
  const open = (v: string | null) => { setVersion(v); window.scrollTo(0, 0); };
  if (version) return <OldVersion key={version} role={role} version={version} onBack={() => open(null)} />;
  if (error && !data) return <Failure role={role} error={error} onRetry={reload} />;
  if (!data) return <Skeleton h={300} />;
  const { portal, blocked, accept } = ROLES[role];
  return (
    <div className={styles.term}>
      {!data.accepted_at && <Alert inline kind="warn"><span className={styles.controls}>
        <b>Falta aceitar a versão {data.version}.</b> Sem aceitar, você não consegue usar {portal}. {blocked}{' '}
        <a className="btn primary sm" href={accept}>Ler e aceitar</a>
      </span></Alert>}
      {data.accepted_at && <div><span className="pill green"><CircleCheck size={14} aria-hidden />Aceito por você em {day(data.accepted_at)}</span></div>}
      <Document role={role} data={data} current />
      <section className={styles.history}>
        <h2>Versões anteriores</h2>
        {data.history.length === 0 && <Alert inline kind="info">Você ainda não aceitou versões anteriores deste termo.</Alert>}
        {data.history.map((v) => <article key={v.version} className={`card ${styles.version}`}>
          <h3>Versão {v.version}</h3>
          <span className="small muted">Valeu de {period(v)}{v.accepted_at && ` · aceito por você em ${day(v.accepted_at)}`}</span>
          {v.changes.length > 0 && <ul>{v.changes.map((c) => <li key={c}>{c}</li>)}</ul>}
          <button type="button" className="btn sm" onClick={() => open(v.version)}>Ver o texto desta versão</button>
        </article>)}
      </section>
    </div>
  );
}
