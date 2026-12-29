'use client';
import { useSearchParams } from 'next/navigation';
import { Suspense } from 'react';
import RequireAuth from '@/components/RequireAuth';
import { PayoutSetup } from '@/components/StripeOnboarding';
import { PageHeader, Skeleton } from '@/components/ui';
import { isStaff, useAuth } from '@/lib/auth';

function Recebimentos() {
  const params = useSearchParams();
  const { me } = useAuth();
  const isOwner = !!me?.roles.includes('owner') && !isStaff(me);
  return (
    <div className="stack">
      <PageHeader title="Recebimentos" subtitle="Situação do seu cadastro para receber repasses." />
      <PayoutSetup
        showPix={isOwner}
        returned={params.get('retorno') === '1'}
        renew={params.get('renovar') === '1'}
      />
    </div>
  );
}

export default function Page() {
  return <RequireAuth><Suspense fallback={<Skeleton h={160} />}><Recebimentos /></Suspense></RequireAuth>;
}
