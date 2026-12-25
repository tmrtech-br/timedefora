'use client';
import { useAuth } from '@/lib/auth';

/** Card 503 (A2): dinheiro para superadmin (sempre) e para admin com o menu Financeiro liberado (mesma regra da API). */
export function useSeesMoney() {
  const { me } = useAuth();
  if (me?.roles.includes('superadmin')) return true;
  const overrides = me?.permission_overrides ?? {};
  return Boolean(me?.roles.includes('admin'))
    && overrides['level:admin'] !== false && overrides['menu:financeiro'] !== false;
}
