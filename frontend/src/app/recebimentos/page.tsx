'use client';
import Link from 'next/link';
import { useSearchParams } from 'next/navigation';
import { Suspense } from 'react';
import RequireAuth from '@/components/RequireAuth';
import RestrictedPortal from '@/components/RestrictedPortal';
import { useProgramTerms } from '@/components/owner/OwnerEnrollment';
import { PayoutSetup } from '@/components/StripeOnboarding';
import { PageHeader, Skeleton } from '@/components/ui';
import { isStaff, useAuth } from '@/lib/auth';
import { resolvePortalProfile } from '@/lib/streamerPortal.mjs';
import { useStreamerAccess } from '@/lib/useStreamerAccess';

function Recebimentos() {
  const params = useSearchParams();
  const { me } = useAuth();
  const isOwner = !!me?.roles.includes('owner') && !isStaff(me);
  const shouldProbeStreamer = Boolean(me && !isStaff(me) && me.email_verified && me.is_streamer !== false);
  const streamer = useStreamerAccess(shouldProbeStreamer);
  const isStreamer = typeof me?.is_streamer === 'boolean' ? me.is_streamer : Boolean(streamer.linked);
  const ownerTerms = useProgramTerms(isOwner);
  const ownerTermsPending = Boolean(
    ownerTerms.data?.is_owner && !ownerTerms.data?.accepted_at,
  );
  const resolved = resolvePortalProfile({
    roles: me?.roles,
    isStreamer,
    staff: isStaff(me),
    superadmin: false,
  });
  const profile = resolved === 'owner' || resolved === 'streamer' || resolved === 'dual' ? resolved : undefined;
  const streamerPix = streamer.linked
    ? {
        hasPix: streamer.linked.has_pix ?? null,
        masked: streamer.linked.pix_masked ?? streamer.linked.destination_masked ?? null,
        keyType: streamer.linked.pix_key_type ?? null,
        sameAsOwnerPix: streamer.linked.same_as_owner_pix ?? null,
      }
    : null;
  const streamerTermsPending = Boolean(streamer.linked && !streamer.linked.terms?.accepted_at);
  const streamerArchived = Boolean(streamer.linked && streamer.linked.status === 'archived');
  // Card 655: sem o aceite de nenhum perfil que receba aqui, a tela fica fechada. Perfil duplo com só um
  // pendente segue para o outro (os avisos de cada cadastro continuam na própria tela).
  if (isOwner && ownerTerms.loading && !ownerTerms.data) return <Skeleton h={160} />;
  if (ownerTermsPending && (!streamer.linked || streamerTermsPending)) return <RestrictedPortal portal="owner" href="/proprietario/termos" menu={false} />;
  if (!isOwner && streamerTermsPending && !streamerArchived) return <RestrictedPortal portal="streamer" href="/streamer" menu={false} />;
  return (
    <div className="stack">
      <PageHeader title={isOwner || isStreamer ? 'Configurações de recebimento' : 'Recebimentos'} subtitle="Situação do seu cadastro para receber repasses.">
        {isOwner ? (
          <Link className="btn" href="/proprietario#recebimento">{isStreamer ? 'Meu portal' : 'Portal do proprietário'}</Link>
        ) : isStreamer ? (
          <Link className="btn" href="/streamer#recebimento">Portal do streamer</Link>
        ) : null}
      </PageHeader>
      <PayoutSetup
        showPix={isOwner}
        profile={profile}
        ownerTermsPending={ownerTermsPending}
        streamerPix={streamerPix}
        streamerTermsPending={streamerTermsPending}
        streamerArchived={streamerArchived}
        returned={params.get('retorno') === '1'}
        renew={params.get('renovar') === '1'}
      />
    </div>
  );
}

export default function Page() {
  return <RequireAuth><Suspense fallback={<Skeleton h={160} />}><Recebimentos /></Suspense></RequireAuth>;
}
