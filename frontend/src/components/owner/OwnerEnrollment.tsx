'use client';
import Link from 'next/link';
import { useState } from 'react';
import { Check, KeyRound, LockKeyhole, ScrollText, ShieldAlert, Sparkles } from 'lucide-react';
import { Alert, ErrorBox, Skeleton, Switch } from '@/components/ui';
import { PasswordField } from '@/components/PasswordFields';
import { policySections } from '@/components/PolicyPage';
import { ApiError, post } from '@/lib/api';
import { useApi } from '@/lib/hooks';
import { useAuth } from '@/lib/auth';
import { OWNER_RENTAL_ONLY_NOTICE } from './shared';
import { BusyButton } from '@/components/busy/Busy';
import { useActing } from '@/components/busy/useActing';

export type ProgramTerms = { id: string; version: string; title: string; body: string; published_at: string; sections: string[];
  text_hash?: string; notice?: { version: string; starts_at: string; active: boolean; title: string; body: string } | null;
  accepted_at: string | null; is_owner: boolean; is_staff: boolean; previously_accepted?: boolean };

/** Adesão ao programa de aluguel: lê e aceita cada cláusula, confirma com a senha e libera o portal do proprietário. */
type EnrollmentProps = { terms: ProgramTerms; onDone: () => void; onDecline?: () => void; reaccept?: boolean; onAccepted?: () => void };

export default function OwnerEnrollment(props: EnrollmentProps) {
  return <OwnerEnrollmentForm key={`${props.terms.id}:${props.terms.text_hash || props.terms.body}`} {...props} />;
}

function OwnerEnrollmentForm({ terms, onDone, onDecline, reaccept = false, onAccepted }: EnrollmentProps) {
  const { me, refresh } = useAuth();
  const { intro, sections } = policySections(terms.body);
  const [accepted, setAccepted] = useState<boolean[]>(() => sections.map(() => false));
  const [rentalOnlyAck, setRentalOnlyAck] = useState(false);
  const [adultAck, setAdultAck] = useState(false);
  const [password, setPassword] = useState('');
  const [error, setError] = useState('');
  const { isActing, act } = useActing();
  const busy = isActing('enroll');
  const needsAdult = me?.adult_confirmed === false;
  const total = sections.length;
  const done = accepted.filter(Boolean).length;
  const allClauses = done === total && total > 0;
  const all = allClauses && rentalOnlyAck && (!needsAdult || adultAck);
  const remaining = total - done;
  const confirmHint = all
    ? 'Digite a senha da sua conta para registrar o aceite eletrônico (data, hora e IP ficam guardados).'
    : !allClauses && !rentalOnlyAck
      ? `Aceite as ${remaining} cláusula(s) restante(s) e confirme o aviso de uso exclusivo para aluguel para continuar.`
      : !allClauses
        ? `Aceite as ${remaining} cláusula(s) restante(s) para continuar.`
        : !rentalOnlyAck
          ? 'Confirme o aviso de uso exclusivo para aluguel para continuar.'
          : 'Confirme ter 18 anos ou mais para continuar.';
  function submit(e: React.FormEvent) {
    e.preventDefault();
    if (!all || !password) return;
    void act('enroll', async () => {
      setError('');
      try {
        if (needsAdult) {
          await post('/me/confirm-adult', { confirm_adult: true });
        }
        await post(reaccept ? '/owner/terms/accept' : '/owner/self-enroll', { policy_version_id: terms.id, text_hash: terms.text_hash,
          accepted_sections: accepted.map((_, i) => i), password, ...(reaccept ? { accepted: true } : {}) });
        setPassword('');
        await refresh();
        if (onAccepted) onAccepted(); else onDone();
      } catch (err) {
        setError(err instanceof ApiError ? err.message : 'Não foi possível concluir a adesão.');
        if (err instanceof ApiError && err.code === 'outdated_terms') onDone();
      } finally { setPassword(''); }
    });
  }
  return <form className="enroll" onSubmit={submit}>
    <header className="enroll-hero">
      <span><ScrollText size={30} aria-hidden /></span>
      <div>
        <span className="legal-eyebrow">{!terms.is_owner ? 'Adesão ao programa de aluguel' : terms.previously_accepted === false ? 'Primeiro aceite dos termos' : 'Nova versão dos termos'}</span>
        <h2>{terms.title}</h2>
        <p>Versão {terms.version} · vigente desde {new Date(terms.published_at).toLocaleDateString('pt-BR', { timeZone: 'America/Fortaleza' })}. Leia cada cláusula e marque o aceite. No fim, confirme com a senha da sua conta.</p>
      </div>
    </header>
    {/* fica presa no alto durante a leitura */}
    <div className="enroll-bar" role="status" aria-label={`${done} de ${total} cláusulas aceitas`}>
      <b>{done}/{total}</b><span>cláusulas aceitas</span>
      <meter min={0} max={Math.max(1, total)} value={done} aria-hidden />
    </div>
    {intro.length > 0 && <div className="enroll-intro">{intro.map((p, i) => <p key={i}>{p}</p>)}</div>}
    <ol className="enroll-list">
      {sections.map((s, i) => {
        const risk = /psn/i.test(s.title);
        return <li key={s.title} className={`enroll-item${accepted[i] ? ' ok' : ''}${risk ? ' risk' : ''}`} style={{ '--i': i } as React.CSSProperties}>
          <div className="enroll-item-head">
            <span className="enroll-num">{accepted[i] ? <Check size={16} aria-hidden /> : i + 1}</span>
            <h3>{s.title.replace(/^\d+\.\s*/, '')}</h3>
            {risk && <span className="pill red"><ShieldAlert size={13} aria-hidden />Risco importante</span>}
          </div>
          <div className="enroll-text">{s.paragraphs.map((p, j) => <p key={j}>{p}</p>)}</div>
          <Switch className="enroll-accept" checked={accepted[i]} onChange={(v) => setAccepted((cur) => cur.map((x, k) => k === i ? v : x))}
            label={risk ? 'Li, entendi o risco de perder a conta PSN e aceito esta cláusula' : 'Li e aceito esta cláusula'} />
        </li>;
      })}
    </ol>
    <div className={`enroll-item${rentalOnlyAck ? ' ok' : ''}`}>
      <Switch className="enroll-accept" checked={rentalOnlyAck} onChange={setRentalOnlyAck}
        label={OWNER_RENTAL_ONLY_NOTICE} />
    </div>
    {needsAdult && (
      <div className={`enroll-item${adultAck ? ' ok' : ''}`}>
        <Switch className="enroll-accept" checked={adultAck} onChange={setAdultAck}
          label="Declaro ter 18 anos ou mais (a participação no programa de proprietários é exclusiva para maiores de 18 anos)." />
      </div>
    )}
    <section className={`enroll-confirm${all ? ' ready' : ''}`}>
      <div className="enroll-confirm-head"><span>{all ? <KeyRound size={20} aria-hidden /> : <LockKeyhole size={20} aria-hidden />}</span>
        <div><h3>Confirme que é você</h3>
          <p>{confirmHint}</p></div></div>
      <fieldset disabled={!all || busy} className="enroll-confirm-fields">
        <PasswordField label="Senha da conta" value={password} onChange={setPassword} autoComplete="current-password" />
      </fieldset>
      {error && <Alert inline kind="error">{error}</Alert>}
      <div className="row">
        <BusyButton shared busy={busy} busyLabel="Confirmando…" type="submit" className="btn primary" disabled={!all || !password || busy}><Sparkles size={16} aria-hidden />{reaccept ? 'Aceitar versão vigente e continuar' : 'Aceitar e liberar o portal'}</BusyButton>
        <Link className="btn" href="/alugue-seu-console">Ver como funciona</Link>
        {onDecline && <button className="btn" type="button" disabled={busy} onClick={onDecline}>Não aceitar agora</button>}
      </div>
    </section>
  </form>;
}

/** Carrega os termos vigentes e decide entre adesão e portal. */
export function useProgramTerms(enabled: boolean) {
  return useApi<ProgramTerms>(enabled ? '/owner/program-terms' : null);
}

export function ProgramTermsState({ state, children }: { state: ReturnType<typeof useProgramTerms>; children: (t: ProgramTerms) => React.ReactNode }) {
  if (state.error) {
    const code = (state.error as ApiError).code;
    return code === 'email_not_verified'
      ? <Alert inline kind="warn"><span>Confirme seu e-mail para aderir ao programa. <Link className="link-purple" href="/verificar-email">Verificar e-mail</Link></span></Alert>
      : <ErrorBox error={state.error} onRetry={state.reload} />;
  }
  if (!state.data) return <Skeleton h={320} />;
  return <>{children(state.data)}</>;
}
