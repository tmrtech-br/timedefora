'use client';
import Link from 'next/link';
import RequireAuth from '@/components/RequireAuth';
import RoleTerm from '@/components/RoleTerm';

export default function Page() {
  return (
    <RequireAuth>
      <div className="stack">
        <div><Link className="btn sm" href="/proprietario">Voltar ao portal</Link></div>
        <RoleTerm role="owner" />
      </div>
    </RequireAuth>
  );
}
