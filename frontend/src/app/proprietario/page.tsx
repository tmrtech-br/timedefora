'use client';

import { useEffect, useState } from 'react';
import Link from 'next/link';
import RequireAuth from '@/components/RequireAuth';
import OwnerInventory from '@/components/OwnerInventory';
import { Alert, Skeleton } from '@/components/ui';
import { get, setViewOwner } from '@/lib/api';
import OwnerEnrollment, { ProgramTermsState, useProgramTerms } from '@/components/owner/OwnerEnrollment';
import RestrictedPortal from '@/components/RestrictedPortal';
import StreamerPortal from '@/components/streamer/StreamerPortal';
import { Field } from '@/components/ui';
import { isStaff, useAuth } from '@/lib/auth';
import { useStreamerAccess } from '@/lib/useStreamerAccess';


type OwnerRow = { id: string; username: string; full_name: string; email: string };

/** Superadministrador: escolhe um proprietário e vê o portal dele (somente leitura). */
function SuperadminOwnerView() {
  const [owners, setOwners] = useState<OwnerRow[] | null>(null);
  const [selected, setSelected] = useState('');
  const [ready, setReady] = useState('');
  const [error, setError] = useState('');
  useEffect(() => {
    get<OwnerRow[]>('/admin/users?role=owner').then(setOwners).catch((cause: Error) => setError(cause.message));
    return () => setViewOwner(null);
  }, []);
  useEffect(() => {
    setViewOwner(selected || null);
    setReady(selected);
  }, [selected]);
  return <section aria-labelledby="owner-title">
    <h1 id="owner-title">Portal do proprietário</h1>
    <div className="owner-view-bar">
      <Field label="Visualizar como proprietário"><select value={selected} onChange={(e) => { setReady(''); setSelected(e.target.value); }}>
        <option value="">Selecione o proprietário</option>
        {owners?.map((o) => <option key={o.id} value={o.id}>{o.full_name || o.username} · {o.email}</option>)}
      </select></Field>
      <p>Visualização da equipe (superadministrador): você vê as telas como o proprietário escolhido. Alterações ficam bloqueadas — apenas o proprietário edita.</p>
    </div>
    {error && <Alert inline kind="error">{error}</Alert>}
    {owners && !owners.length && <Alert inline kind="info">Nenhum proprietário cadastrado.</Alert>}
    {ready && <OwnerInventory key={ready} readOnly />}
  </section>;
}

function OwnerPortal() {
  const { me } = useAuth();
  const superadmin = me?.roles.includes('superadmin') === true;
  const staff = isStaff(me);
  const terms = useProgramTerms(!staff);
  const shouldProbeStreamer = Boolean(me && !staff && me.email_verified && me.is_streamer !== false);
  const streamer = useStreamerAccess(shouldProbeStreamer);
  const isStreamer = typeof me?.is_streamer === 'boolean' ? me.is_streamer : Boolean(streamer.linked);
  if (superadmin && (!me.mfa_enabled || !me.mfa_verified)) return <Alert inline kind="warn"><span>
    {me.mfa_enabled ? 'Confirme o segundo fator para visualizar o portal do proprietário. ' : 'Ative a autenticação em dois fatores para visualizar o portal do proprietário. '}
    <Link href="/mfa?proximo=/proprietario">{me.mfa_enabled ? 'Confirmar segundo fator' : 'Ativar autenticação em dois fatores'}</Link>
  </span></Alert>;
  if (superadmin) return <SuperadminOwnerView />;
  if (staff) return <Alert inline kind="error">Contas da equipe não participam do programa de aluguel. Use uma conta pessoal.</Alert>;
  const isDual = Boolean(terms.data?.is_owner && isStreamer);
  // Card 667: a pendência de um papel bloqueia só a parte dele; quem é também streamer segue com os cupons.
  const ownerPending = Boolean(terms.data?.is_owner && !terms.data.accepted_at);
  if (ownerPending && shouldProbeStreamer && streamer.loading && !streamer.data) return <Skeleton h={320} />;
  if (ownerPending && streamer.linked?.terms.accepted_at) return (
    <section aria-labelledby="owner-title">
      <h1 id="owner-title">Meu portal</h1>
      <StreamerPortal access={streamer.linked} onReloadAccess={() => { void streamer.reload(); }} />
    </section>
  );
  // Card 655: proprietário sem o aceite vigente não usa o portal (vendas feitas e repasses seguem no servidor).
  if (terms.data?.is_owner && !terms.data.accepted_at) return <RestrictedPortal portal="owner" href="/proprietario/termos" />;
  const enrolling = Boolean(terms.data && !terms.data.is_owner && !terms.data.accepted_at);
  return (
    <section className={enrolling ? 'stack terms-shell' : undefined} aria-labelledby="owner-title">
      {enrolling
        ? <div className="page-header"><div><h1 id="owner-title">Portal do proprietário</h1></div></div>
        : <h1 id="owner-title">{isDual ? 'Meu portal' : 'Portal do proprietário'}</h1>}
      <ProgramTermsState state={terms}>{(t) => <>
        {!t.accepted_at && !t.is_owner && <OwnerEnrollment terms={t} onDone={() => { void terms.reload(); }} />}
        {t.is_owner && t.accepted_at && (
          <OwnerInventory
            isStreamer={isStreamer}
            streamerAccess={streamer.linked}
            streamerError={shouldProbeStreamer ? streamer.error : null}
            onRetryStreamer={() => { void streamer.reload(); }}
          />
        )}
      </>}</ProgramTermsState>
    </section>
  );
}

export default function OwnerPage() {
  return <RequireAuth><OwnerPortal /></RequireAuth>;
}
