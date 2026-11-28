'use client';
import { useEffect } from 'react';
import { useRouter } from 'next/navigation';

/** Menu antigo: o cadastro de console fica em "Consoles e conexão". */
export default function ConsoleRegistration() {
  const router = useRouter();
  useEffect(() => { router.replace('/admin/consoles'); }, [router]);
  return null;
}
