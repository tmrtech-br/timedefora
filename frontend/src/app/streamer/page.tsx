'use client';

import Link from 'next/link';
import { useState } from 'react';
import RequireAuth from '@/components/RequireAuth';
import { PasswordField } from '@/components/PasswordFields';
import { policySections } from '@/components/PolicyPage';
import { BusyButton } from '@/components/busy/Busy';
import { Alert, ErrorBox, Field, PageHeader, Skeleton, Switch } from '@/components/ui';
import { ApiError, post } from '@/lib/api';
import { useApi } from '@/lib/hooks';
import { isStaff, useAuth } from '@/lib/auth';

type Terms = { id: string; version: string; title: string; body: string; text_hash: string; accepted_at: string | null };
type Access = { linked: false } | { linked: true; status: string; name: string; owner_authorized: boolean; is_owner: boolean; terms: Terms };

const failure = (error: unknown) => (error instanceof ApiError ? error.message : 'Não foi possível concluir. Tente de novo.');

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
      onDone();
    } catch (cause) { setError(failure(cause)); }
    finally { setBusy(false); }
  }
  return <form className="card stack" onSubmit={submit}>
    <h2>Inserir o código de convite</h2>
    <p>Digite o código que a equipe Time de Fora enviou para o seu e-mail. Ele vale por 7 dias e só pode ser usado uma vez.</p>
    <Field label="Código de convite" required>
      <input maxLength={40} autoComplete="off" autoCapitalize="characters" spellCheck={false} placeholder="XXXX-XXXX-XXXX-XXXX"
        value={code} onChange={(e) => setCode(e.target.value.toUpperCase())} />
    </Field>
    {error && <Alert inline kind="error">{error}</Alert>}
    <div className="row"><BusyButton type="submit" className="btn primary" busy={busy} busyLabel="Conferindo…" disabled={busy || !code.trim()}>Vincular minha conta</BusyButton></div>
  </form>;
}

function TermsForm({ terms, onDone }: { terms: Terms; onDone: () => void }) {
  const { me, refresh } = useAuth();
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
      onDone();
    } catch (cause) {
      setError(failure(cause));
      if (cause instanceof ApiError && cause.code === 'outdated_terms') onDone();
    } finally { setPassword(''); setBusy(false); }
  }
  return <form className="enroll" onSubmit={submit}>
    <header><h2>{terms.title}</h2><p className="small muted">Versão {terms.version}. Leia cada cláusula, marque o aceite e confirme com a senha da sua conta.</p></header>
    {intro.map((p, i) => <p key={i}>{p}</p>)}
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
    <PasswordField label="Senha da conta" value={password} onChange={setPassword} autoComplete="current-password" />
    {error && <Alert inline kind="error">{error}</Alert>}
    <div className="row"><BusyButton type="submit" className="btn primary" busy={busy} busyLabel="Confirmando…" disabled={busy || !all || !password}>Aceitar os termos</BusyButton></div>
  </form>;
}

function StreamerAccess() {
  const { me } = useAuth();
  const staff = isStaff(me);
  const state = useApi<Access>(staff ? null : '/streamer/access');
  if (staff) return <Alert inline kind="error">Contas da equipe não usam o portal do streamer. Use uma conta pessoal.</Alert>;
  if (state.error) {
    return (state.error as ApiError).code === 'email_not_verified'
      ? <Alert inline kind="warn"><span>Confirme seu e-mail para inserir o código. <Link className="link-purple" href="/verificar-email">Verificar e-mail</Link></span></Alert>
      : <ErrorBox error={state.error} onRetry={state.reload} />;
  }
  if (!state.data) return <Skeleton h={220} />;
  const data = state.data;
  const reload = () => { void state.reload(); };
  if (!data.linked) return <RedeemForm onDone={reload} />;
  // Parceria arquivada: a pessoa pode ter recebido um código de um cadastro novo.
  if (data.status === 'archived') {
    return <>
      <Alert inline kind="warn">A parceria do cadastro {data.name} foi encerrada. Se você recebeu um código novo, digite abaixo.</Alert>
      <RedeemForm onDone={reload} />
      {!data.terms.accepted_at && <TermsForm key={data.terms.text_hash} terms={data.terms} onDone={reload} />}
    </>;
  }
  if (!data.terms.accepted_at) return <TermsForm key={data.terms.text_hash} terms={data.terms} onDone={reload} />;
  return <section className="card stack">
    <h2>Conta vinculada</h2>
    <p>Sua conta está vinculada ao cadastro de streamer <strong>{data.name}</strong> e os termos foram aceitos.</p>
    <p className="small muted">Para receber por Pix, informe a sua chave ao suporte: ela é registrada no seu cadastro.</p>
    <div className="row">
      <Link className="btn primary" href="/recebimentos">Configurações de recebimento</Link>
      {data.owner_authorized && <Link className="btn" href="/proprietario">{data.is_owner ? 'Portal do proprietário' : 'Cadastro de proprietário'}</Link>}
      <Link className="btn" href="/suporte">Suporte</Link>
    </div>
  </section>;
}

export default function Page() {
  return <RequireAuth>
    <div className="stack">
      <PageHeader title="Parceria de streamer" subtitle="Vínculo da sua conta e termos da parceria." />
      <StreamerAccess />
    </div>
  </RequireAuth>;
}
