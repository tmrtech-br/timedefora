'use client';

import { KeyRound } from 'lucide-react';
import Link from 'next/link';
import { useRouter } from 'next/navigation';
import { useState } from 'react';
import RequireAuth from '@/components/RequireAuth';
import { PasswordField } from '@/components/PasswordFields';
import { policySections } from '@/components/PolicyPage';
import { BusyButton } from '@/components/busy/Busy';
import StreamerPortal from '@/components/streamer/StreamerPortal';
import { Alert, ErrorBox, Field, PageHeader, Skeleton, Switch } from '@/components/ui';
import { ApiError, post } from '@/lib/api';
import { isStaff, useAuth } from '@/lib/auth';
import { dateTime } from '@/lib/format';
import { notifyStreamerAccessChanged, useStreamerAccess, type LinkedStreamerAccess, type StreamerTerms } from '@/lib/useStreamerAccess';

type Terms = StreamerTerms;

const failure = (error: unknown) => (error instanceof ApiError ? error.message : 'Não foi possível concluir. Tente de novo.');

/** Máscara XXXX-XXXX-XXXX-XXXX; o servidor ignora hífens e espaços. */
const inviteMask = (raw: string) => (raw.toUpperCase().replace(/[^A-Z0-9]/g, '').slice(0, 16).match(/.{1,4}/g) ?? []).join('-');

/** O código chegou por e-mail; só ele liga a conta ao cadastro de streamer. */
function RedeemForm({ onDone }: { onDone: () => void }) {
  const [code, setCode] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  async function submit(e: React.FormEvent) {
    e.preventDefault();
    if (busy || !code.trim()) return;
    setBusy(true); setError('');
    try {
      await post('/streamer/redeem', { code: code.trim() });
      notifyStreamerAccessChanged();
      onDone();
    } catch (cause) { setError(failure(cause)); }
    finally { setBusy(false); }
  }
  return <form className="card stack redeem-card" onSubmit={submit}>
    <div className="redeem-head">
      <span className="redeem-icon" aria-hidden><KeyRound size={20} /></span>
      <div>
        <h2>Inserir o código de convite</h2>
        <p>Digite o código que a equipe Time de Fora enviou para o seu e-mail. Ele vale por 7 dias e só pode ser usado uma vez.</p>
      </div>
    </div>
    <Field label="Código de convite" required>
      <input maxLength={19} autoComplete="off" autoCapitalize="characters" spellCheck={false} placeholder="XXXX-XXXX-XXXX-XXXX"
        value={code}
        // Editando no meio do código não reformata, para o cursor não pular para o fim.
        onChange={(e) => { const v = e.target.value; setCode(e.target.selectionStart === v.length ? inviteMask(v) : v.toUpperCase()); }}
        // Colar do e-mail com espaços: sem isto o maxLength cortaria o fim do código.
        onPaste={(e) => { e.preventDefault(); setCode(inviteMask(e.clipboardData.getData('text'))); }} />
    </Field>
    {error && <Alert inline kind="error">{error}</Alert>}
    <BusyButton type="submit" className="btn primary block" busy={busy} busyLabel="Conferindo…" disabled={busy || !code.trim()}>Vincular minha conta</BusyButton>
  </form>;
}

function TermsForm({ terms, onDone, askRent = false }: { terms: Terms; onDone: () => void; askRent?: boolean }) {
  const { me, refresh } = useAuth();
  const router = useRouter();
  const [wantsRent, setWantsRent] = useState(false);
  const { intro, sections } = policySections(terms.body);
  const [accepted, setAccepted] = useState<boolean[]>(() => sections.map(() => false));
  const [adult, setAdult] = useState(false);
  const [password, setPassword] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const needsAdult = me?.adult_confirmed === false;
  const all = sections.length > 0 && accepted.every(Boolean) && (!needsAdult || adult);
  async function submit(e: React.FormEvent) {
    e.preventDefault();
    if (busy || !all || !password) return;
    setBusy(true); setError('');
    try {
      if (needsAdult) { await post('/me/confirm-adult', { confirm_adult: true }); await refresh(); }
      await post('/streamer/terms/accept', { policy_version_id: terms.id, text_hash: terms.text_hash,
        accepted_sections: accepted.map((_, i) => i), password });
      notifyStreamerAccessChanged();
      onDone();
      if (wantsRent) {
        // Só registra o interesse (não dá permissão). Se falhar, a própria página tem o botão "Tenho interesse".
        await post('/me/owner-interest', { source: 'streamer' }).catch(() => {});
        router.push('/alugue-seu-console');
      }
    } catch (cause) {
      setError(failure(cause));
      if (cause instanceof ApiError && cause.code === 'outdated_terms') onDone();
    } finally { setPassword(''); setBusy(false); }
  }
  return <form className="enroll" onSubmit={submit}>
    <header className="enroll-head"><h2>{terms.title}</h2><p className="small muted">Versão {terms.version}. Leia cada cláusula, marque o aceite e confirme com a senha da sua conta.</p></header>
    {intro.map((p, i) => <p key={i} className="enroll-lead">{p}</p>)}
    <ol className="enroll-list">
      {sections.map((s, i) => <li key={s.title} className={`enroll-item${accepted[i] ? ' ok' : ''}`}>
        <div className="enroll-item-head"><span className="enroll-num">{i + 1}</span><h3>{s.title.replace(/^\d+\.\s*/, '')}</h3></div>
        <div className="enroll-text">{s.paragraphs.map((p, j) => <p key={j}>{p}</p>)}</div>
        <Switch className="enroll-accept" checked={accepted[i]} label="Li e aceito esta cláusula"
          onChange={(v) => setAccepted((current) => current.map((x, k) => (k === i ? v : x)))} />
      </li>)}
    </ol>
    {me?.has_password === false && <Alert inline kind="warn"><span>Sua conta entra com o Google e ainda não tem senha. <Link className="link-purple" href="/perfil">Crie uma senha no perfil</Link> e volte para aceitar.</span></Alert>}
    {needsAdult && <Switch checked={adult} onChange={setAdult} label="Declaro ter 18 anos ou mais." />}
    {askRent && <section className="card stack" aria-labelledby="rent-title">
      <h3 id="rent-title">Você também tem um console?</h3>
      <Switch checked={wantsRent} onChange={setWantsRent} label="Também quero alugar meu console (opcional)" />
      <p className="small muted">Só registra o interesse, avisa a nossa equipe, que pode entrar em contato por e-mail, e leva você a “Alugue seu console”. Não libera acesso de proprietário. Para retirar o interesse, fale com o suporte.</p>
    </section>}
    <PasswordField label="Senha da conta" value={password} onChange={setPassword} autoComplete="current-password" />
    {error && <Alert inline kind="error">{error}</Alert>}
    <div className="row"><BusyButton type="submit" className="btn primary" busy={busy} busyLabel="Confirmando…" disabled={busy || !all || !password}>Aceitar os termos</BusyButton></div>
  </form>;
}

// Card 604: versão agendada, só para leitura; o aceite é pedido a partir da data.
function UpcomingTerms({ terms }: { terms: LinkedStreamerAccess['upcoming_terms'] }) {
  if (!terms) return null;
  const { intro, sections } = policySections(terms.body);
  return (
    <div className="stack terms-upcoming">
      <Alert inline kind="warn"><span>Os Termos do Streamer mudam em {dateTime(terms.effective_at)} (versão {terms.version}). Até lá vale a versão atual; a partir dessa data você precisará aceitar a nova.</span></Alert>
      <details className="card">
        <summary>Ler a nova versão</summary>
        {intro.map((p, i) => <p key={i}>{p}</p>)}
        {sections.map((s) => <section key={s.title}><h3>{s.title}</h3>{s.paragraphs.map((p, j) => <p key={j}>{p}</p>)}</section>)}
      </details>
    </div>
  );
}

function StreamerAccess() {
  const { me } = useAuth();
  const staff = isStaff(me);
  const state = useStreamerAccess(!staff);
  if (staff) {
    return (
      <div className="stack">
        <PageHeader title="Portal do streamer" subtitle="Vínculo da sua conta e acompanhamento dos seus cupons." />
        <Alert inline kind="error">Contas da equipe não usam o portal do streamer. Use uma conta pessoal.</Alert>
      </div>
    );
  }
  if (state.error) {
    return (
      <div className="stack">
        <PageHeader title="Parceria de streamer" subtitle="Vínculo da sua conta e termos da parceria." />
        {(state.error as ApiError).code === 'email_not_verified'
          ? <Alert inline kind="warn"><span>Confirme seu e-mail para inserir o código. <Link className="link-purple" href="/verificar-email">Verificar e-mail</Link></span></Alert>
          : <ErrorBox error={state.error} onRetry={state.reload} />}
      </div>
    );
  }
  if (!state.data) {
    return (
      <div className="stack">
        <PageHeader title="Portal do streamer" subtitle="Carregando seu acesso..." />
        <Skeleton h={220} />
      </div>
    );
  }
  const data = state.data;
  const reload = () => { void state.reload(); };
  if (!data.linked) {
    return (
      <div className="stack redeem-shell">
        <PageHeader title="Parceria de streamer" subtitle="Vínculo da sua conta e termos da parceria." />
        <RedeemForm onDone={reload} />
      </div>
    );
  }
  // Parceria arquivada: a pessoa pode ter recebido um código de um cadastro novo e, se já aceitou os termos, consultar o histórico.
  if (data.status === 'archived') {
    return (
      <div className="stack">
        <div className="stack redeem-shell">
          <PageHeader title="Parceria de streamer" subtitle="Vínculo da sua conta e acompanhamento do histórico." />
          <Alert inline kind="warn">A parceria do cadastro {data.name} foi encerrada. Se você recebeu um código novo, digite abaixo.</Alert>
          <RedeemForm onDone={reload} />
        </div>
        {!data.terms.accepted_at
          ? <div className="stack streamer-terms">
              <UpcomingTerms terms={data.upcoming_terms} />
              <TermsForm key={data.terms.text_hash} terms={data.terms} onDone={reload} askRent={!data.is_owner && !data.owner_authorized} />
            </div>
          : <><UpcomingTerms terms={data.upcoming_terms} /><StreamerPortal access={data} onReloadAccess={reload} /></>}
      </div>
    );
  }
  if (!data.terms.accepted_at) {
    return (
      <div className="stack streamer-terms">
        <PageHeader title="Parceria de streamer" subtitle="Vínculo da sua conta e termos da parceria." />
        <UpcomingTerms terms={data.upcoming_terms} />
        <TermsForm key={data.terms.text_hash} terms={data.terms} onDone={reload} askRent={!data.is_owner && !data.owner_authorized} />
      </div>
    );
  }
  return (
    <section aria-labelledby="streamer-portal-title">
      <h1 id="streamer-portal-title">Portal do streamer</h1>
      <UpcomingTerms terms={data.upcoming_terms} />
      <StreamerPortal access={data} onReloadAccess={reload} />
    </section>
  );
}

export default function Page() {
  return <RequireAuth><StreamerAccess /></RequireAuth>;
}
