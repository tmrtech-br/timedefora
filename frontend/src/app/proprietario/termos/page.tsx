'use client';
import Link from 'next/link';
import { useRouter } from 'next/navigation';
import RequireAuth from '@/components/RequireAuth';
import RestrictedRights from '@/components/RestrictedRights';
import { Alert } from '@/components/ui';
import OwnerEnrollment, { ProgramTermsState, useProgramTerms } from '@/components/owner/OwnerEnrollment';
import { isStaff, useAuth } from '@/lib/auth';

function OwnerTerms() {
  const { me } = useAuth();
  const router = useRouter();
  const allowed = !!me?.roles.includes('owner') && !isStaff(me);
  const state = useProgramTerms(allowed);
  if (!allowed) return <Alert inline kind="error">O reaceite é exclusivo para proprietários. <Link href="/proprietario">Ir ao portal</Link></Alert>;
  return <section className="stack terms-shell" aria-labelledby="owner-renewal-title">
    <div className="page-header">
      <div>
        <h1 id="owner-renewal-title">Termos do proprietário</h1>
        <p>Seu cadastro continua o mesmo. Leia a versão vigente e confirme seu aceite para continuar usando as ações do portal.</p>
      </div>
    </div>
    <ProgramTermsState state={state}>{(terms) => terms.accepted_at
      ? <Alert inline kind="ok">Você já aceitou a versão vigente. <Link className="btn primary" href="/proprietario">Voltar ao portal</Link></Alert>
      : <>
          <Alert inline kind="warn"><b>Sem aceitar, o portal do proprietário fica bloqueado.</b></Alert>
          <OwnerEnrollment terms={terms} reaccept onDone={() => { void state.reload(); }} onAccepted={() => router.push('/proprietario')} />
          <RestrictedRights />
        </>}
    </ProgramTermsState>
  </section>;
}

export default function Page() { return <RequireAuth><OwnerTerms /></RequireAuth>; }
