'use client';
import { useState } from 'react';
import Link from 'next/link';
import GameCard from '@/components/GameCard';
import RequireAuth from '@/components/RequireAuth';
import { toast } from '@/components/Toaster';
import { Empty, ErrorBox, PageHeader, Skeleton } from '@/components/ui';
import { ApiError, del } from '@/lib/api';
import { useApi } from '@/lib/hooks';
import type { GameCard as G } from '@/lib/types';

function Favoritos() {
  const games = useApi<G[]>('/catalog/games');
  const favs = useApi<string[]>('/me/favorites');
  const [busyIds, setBusyIds] = useState<string[]>([]);
  const error = games.error || favs.error;
  const reload = () => {
    if (games.error || !games.data) void games.reload();
    if (favs.error || !favs.data) void favs.reload();
  };
  async function removeFavorite(id: string) {
    if (busyIds.includes(id)) return;
    setBusyIds((current) => [...current, id]);
    try {
      await del(`/me/favorites/${id}`);
      favs.setData((current) => (current || []).filter((x) => x !== id));
      toast('ok', 'Jogo removido dos favoritos.');
    } catch (e) {
      toast('error', e instanceof ApiError ? e.message : 'Não foi possível atualizar os favoritos. Tente novamente.');
    } finally {
      setBusyIds((current) => current.filter((x) => x !== id));
    }
  }
  const list = games.data && favs.data ? games.data.filter((g) => favs.data!.includes(g.id)) : [];
  return (
    <>
      <PageHeader title="Favoritos" subtitle="Jogos marcados para acesso rápido." />
      <ErrorBox error={error} onRetry={reload} />
      {(!games.data || !favs.data) ? (
        !error && <div role="status" aria-label="Carregando favoritos"><Skeleton h={200} /></div>
      ) : !list.length ? (
        <Empty>Nenhum favorito. Toque no coração de um jogo no <Link className="link-purple" href="/jogos">catálogo</Link>.</Empty>
      ) : (
        <div className="games-grid">
          {list.map((g) => <GameCard key={g.id} g={g} favorite onFavorite={removeFavorite} />)}
        </div>
      )}
    </>
  );
}
export default function Page() { return <RequireAuth><Favoritos /></RequireAuth>; }
