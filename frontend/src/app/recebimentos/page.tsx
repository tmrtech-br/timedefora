'use client';
import Link from 'next/link';
import { useSearchParams } from 'next/navigation';
import { Suspense } from 'react';
import RequireAuth from '@/components/RequireAuth';
import { PayoutSetup } from '@/components/StripeOnboarding';
import { PageHeader, Skeleton } from '@/components/ui';
import { isStaff, useAuth } from '@/lib/auth';
import { useStreamerAccess } from '@/lib/useStreamerAccess';

function Recebimentos() {
  const params = useSearchParams();
  const { me } = useAuth();
  const isOwner = !!me?.roles.includes('owner') && !isStaff(me);
  const shouldProbeStreamer = Boolean(me && !isStaff(me) && me.email_verified && me.is_streamer !== false);
  const streamer = useStreamerAccess(shouldProbeStreamer);
  const isStreamer = typeof me?.is_streamer === 'boolean' ? me.is_streamer : Boolean(streamer.linked);
  const profile = isOwner ? (isStreamer ? 'dual' : 'owner') : isStreamer ? 'streamer' : undefined;
  const streamerPix = streamer.linked
    ? {
        masked: streamer.linked.pix_masked ?? streamer.linked.destination_masked ?? null,
        keyType: streamer.linked.pix_key_type ?? null,
      }
    : null;
  return (
    <div className="stack">
      <PageHeader title={isOwner || isStreamer ? 'Configurações bancárias' : 'Recebimentos'} subtitle="Situação do seu cadastro para receber repasses.">
        {isOwner ? (
          <Link className="btn" href="/proprietario#recebimento">{isStreamer ? 'Meu portal' : 'Portal do proprietário'}</Link>
        ) : isStreamer ? (
          <Link className="btn" href="/streamer#recebimento">Portal do streamer</Link>
        ) : null}
      </PageHeader>
      <PayoutSetup
        showPix={isOwner}
        profile={profile}
        streamerPix={streamerPix}
        returned={params.get('retorno') === '1'}
        renew={params.get('renovar') === '1'}
      />
    </div>
  );
}

export default function Page() {
  return <RequireAuth><Suspense fallback={<Skeleton h={160} />}><Recebimentos /></Suspense></RequireAuth>;
}
