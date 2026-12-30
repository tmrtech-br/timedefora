'use client';

import { useEffect, useState } from 'react';
import Link from 'next/link';
import RequireAuth from '@/components/RequireAuth';
import OwnerInventory from '@/components/OwnerInventory';
import { Alert } from '@/components/ui';
import { get, setViewOwner } from '@/lib/api';
import OwnerEnrollment, { ProgramTermsState, useProgramTerms } from '@/components/owner/OwnerEnrollment';
import OwnerTermsBanner from '@/components/owner/OwnerTermsBanner';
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

function payoutTerms(version: string): boolean {
  const match = /^(\d+)\.(\d+)(?:\.\d+)*$/.exec(version);
  return !!match && (Number(match[1]) > 2 || (Number(match[1]) === 2 && Number(match[2]) >= 4));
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
  return (
    <section aria-labelledby="owner-title">
      <h1 id="owner-title">{isDual ? 'Meu portal' : 'Portal do proprietário'}</h1>
      <ProgramTermsState state={terms}>{(t) => <>
        {t.is_owner && !t.accepted_at && <OwnerTermsBanner first={t.previously_accepted === false} />}
        {!t.accepted_at && !t.is_owner && <OwnerEnrollment terms={t} onDone={() => { void terms.reload(); }} />}
        {t.is_owner && (t.accepted_at || t.notice?.active || payoutTerms(t.version)) && (
          <OwnerInventory
            ownerTermsPending={!t.accepted_at}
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
