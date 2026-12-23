'use client';
import { useAuth } from '@/lib/auth';

/** Card 503 (A2): dinheiro só para quem abre o Financeiro (a mesma regra do menu do painel e da API). */
export function useSeesMoney() {
  const { me } = useAuth();
  const overrides = me?.permission_overrides ?? {};
  return Boolean(me?.roles.some((r) => r === 'admin' || r === 'superadmin'))
    && overrides['level:admin'] !== false && overrides['menu:financeiro'] !== false;
}
