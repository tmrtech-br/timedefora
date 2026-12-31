import type { Metadata } from 'next';
import { Suspense } from 'react';
import PolicyHistory from '@/components/PolicyHistory';
import { Skeleton } from '@/components/ui';

export const metadata: Metadata = { title: 'Histórico dos termos' };

export default function Page() {
  return <Suspense fallback={<Skeleton h={300} />}><PolicyHistory /></Suspense>;
}
