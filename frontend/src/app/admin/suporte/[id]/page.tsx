'use client';
import { useParams, useSearchParams } from 'next/navigation';
import { Suspense } from 'react';
import AdminTicket from '@/components/admin/AdminTicket';
import { Skeleton } from '@/components/ui';

function TicketPage() {
  const { id } = useParams<{ id: string }>();
  const hidden = useSearchParams().get('auditoria') === '1';
  return <AdminTicket id={id} hidden={hidden} />;
}

export default function Page() {
  return <Suspense fallback={<Skeleton h={200} />}><TicketPage /></Suspense>;
}
