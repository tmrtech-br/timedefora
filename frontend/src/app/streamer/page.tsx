'use client';

import { Check, KeyRound, LockKeyhole, ScrollText, Sparkles } from 'lucide-react';
import Link from 'next/link';
import { useRouter } from 'next/navigation';
import { useEffect, useState } from 'react';
import RequireAuth from '@/components/RequireAuth';
import RestrictedPortal from '@/components/RestrictedPortal';
import RestrictedRights from '@/components/RestrictedRights';
import { PasswordField } from '@/components/PasswordFields';
import { policySections } from '@/components/PolicyPage';
import { BusyButton } from '@/components/busy/Busy';
import { PartnershipStandalone } from '@/components/streamer/Partnership';
import StreamerPortal from '@/components/streamer/StreamerPortal';
import { Alert, ErrorBox, Field, PageHeader, Skeleton, Switch } from '@/components/ui';
import { ApiError, post } from '@/lib/api';
import { isStaff, useAuth } from '@/lib/auth';
import { notifyStreamerAccessChanged, useStreamerAccess, type StreamerTerms } from '@/lib/useStreamerAccess';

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
  const total = sections.length;
  const done = accepted.filter(Boolean).length;
  const allClauses = done === total && total > 0;
  const all = allClauses && (!needsAdult || adult);
  const remaining = total - done;
  const confirmHint = all
    ? 'Digite a senha da sua conta para registrar o aceite eletrônico (data, hora e IP ficam guardados).'
    : !allClauses
      ? `Aceite as ${remaining} cláusula(s) restante(s) para continuar.`
      : 'Confirme ter 18 anos ou mais para continuar.';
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
    <header className="enroll-hero">
      <span><ScrollText size={30} aria-hidden /></span>
      <div>
        <span className="legal-eyebrow">Parceria de streamer</span>
        <h2>{terms.title}</h2>
        <p>Versão {terms.version}. Leia cada cláusula e marque o aceite. No fim, confirme com a senha da sua conta.</p>
      </div>
    </header>
    <div className="enroll-bar" role="status" aria-label={`${done} de ${total} cláusulas aceitas`}>
      <b>{done}/{total}</b><span>cláusulas aceitas</span>
      <meter min={0} max={Math.max(1, total)} value={done} aria-hidden />
    </div>
    {intro.length > 0 && <div className="enroll-intro">{intro.map((p, i) => <p key={i}>{p}</p>)}</div>}
    <ol className="enroll-list">
      {sections.map((s, i) => <li key={s.title} className={`enroll-item${accepted[i] ? ' ok' : ''}`} style={{ '--i': i } as React.CSSProperties}>
        <div className="enroll-item-head">
          <span className="enroll-num">{accepted[i] ? <Check size={16} aria-hidden /> : i + 1}</span>
          <h3>{s.title.replace(/^\d+\.\s*/, '')}</h3>
        </div>
        <div className="enroll-text">{s.paragraphs.map((p, j) => <p key={j}>{p}</p>)}</div>
        <Switch className="enroll-accept" checked={accepted[i]} label="Li e aceito esta cláusula"
          onChange={(v) => setAccepted((current) => current.map((x, k) => (k === i ? v : x)))} />
      </li>)}
    </ol>
    {needsAdult && (
      <div className={`enroll-item${adult ? ' ok' : ''}`}>
        <Switch className="enroll-accept" checked={adult} onChange={setAdult} label="Declaro ter 18 anos ou mais." />
      </div>
    )}
    {askRent && <section className="card stack" aria-labelledby="rent-title">
      <h3 id="rent-title">Você também tem um console?</h3>
      <Switch checked={wantsRent} onChange={setWantsRent} label="Também quero alugar meu console (opcional)" />
      <p className="small muted">Só registra o interesse, avisa a nossa equipe, que pode entrar em contato por e-mail, e leva você a “Alugue seu console”. Não libera acesso de proprietário. Para retirar o interesse, fale com o suporte.</p>
    </section>}
    <section className={`enroll-confirm${all ? ' ready' : ''}`}>
      <div className="enroll-confirm-head">
        <span>{all ? <KeyRound size={20} aria-hidden /> : <LockKeyhole size={20} aria-hidden />}</span>
        <div>
          <h3>Confirme que é você</h3>
          <p>{confirmHint}</p>
        </div>
      </div>
      {me?.has_password === false && <Alert inline kind="warn"><span>Sua conta entra com o Google e ainda não tem senha. <Link className="link-purple" href="/perfil">Crie uma senha no perfil</Link> e volte para aceitar.</span></Alert>}
      <fieldset disabled={!all || busy} className="enroll-confirm-fields">
        <PasswordField label="Senha da conta" value={password} onChange={setPassword} autoComplete="current-password" />
      </fieldset>
      {error && <Alert inline kind="error">{error}</Alert>}
      <div className="row"><BusyButton type="submit" className="btn primary" busy={busy} busyLabel="Confirmando…" disabled={busy || !all || !password}><Sparkles size={16} aria-hidden />Aceitar os termos</BusyButton></div>
    </section>
  </form>;
}

function StreamerAccess() {
  const { me } = useAuth();
  const staff = isStaff(me);
  const state = useStreamerAccess(!staff);
  // Card 655: portal fechado até o aceite; quem acabou de inserir o código vai direto aos termos.
  const [accepting, setAccepting] = useState(false);
  // Card 667: "Ler e aceitar" da página do termo chega por #aceitar.
  useEffect(() => {
    const fromHash = () => { if (window.location.hash === '#aceitar') setAccepting(true); };
    fromHash();
    window.addEventListener('hashchange', fromHash);
    return () => window.removeEventListener('hashchange', fromHash);
  }, []);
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
        <RedeemForm onDone={() => { setAccepting(true); reload(); }} />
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
          ? <div className="stack terms-shell streamer-terms">
              <PartnershipStandalone />
              <TermsForm key={data.terms.text_hash} terms={data.terms} onDone={reload} askRent={!data.is_owner && !data.owner_authorized} />
            </div>
          : <StreamerPortal access={data} onReloadAccess={reload} />}
      </div>
    );
  }
  if (!data.terms.accepted_at) {
    if (!accepting) return <><PartnershipStandalone /><RestrictedPortal portal="streamer" onAccept={() => setAccepting(true)} /></>;
    return (
      <div className="stack terms-shell streamer-terms">
        <PageHeader title="Parceria de streamer" subtitle="Vínculo da sua conta e termos da parceria." />
        <PartnershipStandalone />
        <Alert inline kind="warn"><b>Sem aceitar, o portal do streamer fica bloqueado.</b></Alert>
        <TermsForm key={data.terms.text_hash} terms={data.terms} onDone={reload} askRent={!data.is_owner && !data.owner_authorized} />
        <RestrictedRights />
      </div>
    );
  }
  return (
    <section aria-labelledby="streamer-portal-title">
      <h1 id="streamer-portal-title">Portal do streamer</h1>
      <StreamerPortal access={data} onReloadAccess={reload} />
    </section>
  );
}

export default function Page() {
  return <RequireAuth><StreamerAccess /></RequireAuth>;
}
