'use client';
import Link from 'next/link';
import { useSearchParams } from 'next/navigation';
import { Printer } from 'lucide-react';
import { policySections } from './PolicyPage';
import { Alert, BlockError, Skeleton } from './ui';
import type { ApiError } from '@/lib/api';
import { useApi } from '@/lib/hooks';
import styles from './PolicyHistory.module.css';

// Card 655: histórico público dos documentos gerais, com o período em que cada versão valeu.
// Card 667: os termos de papel ficam só no portal de quem tem o papel (RoleTerm).
const DOCS = [
  ['terms', 'Termos de Uso'],
  ['privacy', 'Privacidade'],
  ['cancellation', 'Cancelamento e reembolso'],
] as const;

type Period = { version: string; valid_from: string; valid_until: string | null; is_current: boolean };
type Version = Period & { title: string; changes: string[] };
type Text = Period & { title: string; body: string };

const day = (iso: string) => new Date(iso).toLocaleDateString('pt-BR', { timeZone: 'America/Fortaleza' });
const period = (v: Period) => `${day(v.valid_from)} ${v.valid_until ? `a ${day(v.valid_until)}` : 'até hoje'}`;
const address = (doc: string, version?: string) =>
  `/historico-termos?doc=${doc}${version ? `&versao=${encodeURIComponent(version)}` : ''}`;

function VersionText({ doc, version }: { doc: string; version: string }) {
  const { data, error, reload } = useApi<Text>(`/policies/${doc}/versions/${encodeURIComponent(version)}`);
  if (error && !data) return <BlockError what="o texto desta versão" error={error} onRetry={reload} />;
  if (!data) return <Skeleton h={300} />;
  const { intro, sections } = policySections(data.body);
  return (
    <>
      <div className={styles.actions}>
        <Link className="btn sm" href={address(doc)}>Voltar ao histórico</Link>
        <button type="button" className="btn sm" onClick={() => window.print()}><Printer size={14} aria-hidden />Imprimir / salvar PDF</button>
      </div>
      {!data.is_current && <Alert inline kind="warn"><span><b>Versão antiga: não vale mais.</b> Valeu de {period(data)}.{' '}
        <Link className="link-purple" href={address(doc)}>Ver a versão atual</Link></span></Alert>}
      <header>
        <h1>{data.title}</h1>
        <p className="small muted">Versão {data.version} · {data.is_current ? `vale desde ${day(data.valid_from)}` : 'texto guardado como foi publicado'}</p>
      </header>
      <article className="card">
        {intro.map((p, i) => <p key={i}>{p}</p>)}
        {sections.map((s) => <section key={s.title} className={styles.clause}>
          <h2>{s.title}</h2>
          {s.paragraphs.map((p, i) => <p key={i}>{p}</p>)}
        </section>)}
      </article>
    </>
  );
}

function VersionList({ doc }: { doc: string }) {
  const { data, error, reload } = useApi<Version[]>(`/policies/${doc}/versions`);
  // 404: o servidor ainda não tem o histórico (o site é publicado antes do reinício da API).
  if (error && !data) return (error as ApiError).status === 404
    ? <Alert inline kind="info">O histórico ainda não está disponível. Os documentos vigentes estão nos links do rodapé.</Alert>
    : <BlockError what="o histórico" error={error} onRetry={reload} />;
  if (!data) return <Skeleton h={200} />;
  if (!data.length) return <Alert inline kind="info">Ainda não há versão publicada deste documento.</Alert>;
  return (
    <>
      {data.map((v) => <article key={v.version} className={`card ${styles.version}${v.is_current ? ` ${styles.current}` : ''}`}>
        <div className={styles.head}>
          <h2>Versão {v.version}{v.is_current && <span className="pill green">Vale hoje</span>}</h2>
          <span className="small muted">{period(v)}</span>
        </div>
        {v.changes.length > 0 && <ul>{v.changes.map((c) => <li key={c}>{c}</li>)}</ul>}
        <div><Link className="btn sm" href={address(doc, v.version)}>Ver o texto desta versão</Link></div>
      </article>)}
    </>
  );
}

export default function PolicyHistory() {
  const params = useSearchParams();
  const asked = params.get('doc');
  const doc = DOCS.find(([kind]) => kind === asked)?.[0] ?? 'terms';
  // Card 667: link antigo de um termo de papel cai na lista, sem abrir a versão de outro documento.
  const version = asked && asked !== doc ? null : params.get('versao');
  return (
    <div className={styles.page}>
      {version
        ? <VersionText key={`${doc}:${version}`} doc={doc} version={version} />
        : <>
          <header className={styles.intro}>
            <h1>Histórico dos termos</h1>
            <p className="muted">Todas as versões oficiais, com o período em que cada uma valeu. Não precisa entrar na conta.</p>
          </header>
          <nav className={styles.tabs} aria-label="Documentos">
            {DOCS.map(([kind, label]) => <Link key={kind} className={`btn sm${kind === doc ? ' primary' : ''}`}
              aria-current={kind === doc ? 'page' : undefined} href={address(kind)} scroll={false}>{label}</Link>)}
          </nav>
          <VersionList key={doc} doc={doc} />
        </>}
    </div>
  );
}
