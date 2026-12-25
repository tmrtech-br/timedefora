'use client';
import { useRouter, useSearchParams } from 'next/navigation';
import { Suspense, useEffect, useMemo, useRef, useState } from 'react';
import { Search, SlidersHorizontal, X } from 'lucide-react';
import GameCard from '@/components/GameCard';
import { Alert, Empty, PageHeader, Skeleton } from '@/components/ui';
import { toast } from '@/components/Toaster';
import { del, put, safeErrorMessage } from '@/lib/api';
import { useAuth } from '@/lib/auth';
import { useApi } from '@/lib/hooks';
import type { GameCard as G } from '@/lib/types';

type Filters = { platforms: { code: string; name: string; family: string }[]; genres: string[]; statuses: Record<string, string>; owners: string[] };

const perMinute = (cents: number) => (cents / 100).toLocaleString('pt-BR', { style: 'currency', currency: 'BRL' });

// Só entram no filtro as famílias de plataformas ativas (o servidor já tira as desligadas).
const FAMILY: Record<string, string> = { playstation: 'PlayStation', xbox: 'Xbox', nintendo: 'Nintendo' };

// Última lista recebida por filtro: ao voltar para a tela ela aparece na hora e é atualizada em seguida.
// O catálogo é público (igual para todos), então não há dado de uma pessoa aparecendo para outra.
const lastLists = new Map<string, G[]>();
// Card 340: antes 20 s; o servidor guarda a parte editorial por 60 s.
const LIST_POLL_MS = 45_000;

function Catalog() {
  const sp = useSearchParams();
  const router = useRouter();
  const { me } = useAuth();
  const [q, setQ] = useState(sp.get('q') || '');
  const [platform, setPlatform] = useState(sp.get('plataforma') || '');
  const [genre, setGenre] = useState(sp.get('genero') || '');
  const [availability, setAvailability] = useState(sp.get('disponibilidade') || '');
  const [owner, setOwner] = useState(sp.get('proprietario') || '');
  const [sort, setSort] = useState(sp.get('ordem') || 'popularity');
  const [debounced, setDebounced] = useState(q);
  const [panel, setPanel] = useState(false);
  useEffect(() => { const t = setTimeout(() => setDebounced(q), 300); return () => clearTimeout(t); }, [q]);
  // O endereço também manda no filtro: a barra lateral muda a URL sem remontar a tela. O que a própria
  // tela acabou de escrever é ignorado, para não apagar o que ainda está sendo digitado.
  const address = sp.toString();
  const written = useRef(address);
  useEffect(() => {
    if (address === written.current) return;
    written.current = address;
    const p = new URLSearchParams(address);
    setQ(p.get('q') || ''); setDebounced(p.get('q') || '');
    setPlatform(p.get('plataforma') || ''); setGenre(p.get('genero') || '');
    setAvailability(p.get('disponibilidade') || ''); setOwner(p.get('proprietario') || '');
    setSort(p.get('ordem') || 'popularity');
  }, [address]);
  const qs = useMemo(() => {
    const p = new URLSearchParams();
    if (debounced) p.set('q', debounced); if (platform) p.set('platform', platform); if (genre) p.set('genre', genre);
    if (availability) p.set('availability', availability); if (owner) p.set('owner', owner);
    p.set('sort', sort);
    return p.toString();
  }, [debounced, platform, genre, availability, owner, sort]);
  useEffect(() => {
    const p = new URLSearchParams();
    if (debounced) p.set('q', debounced); if (platform) p.set('plataforma', platform); if (genre) p.set('genero', genre);
    if (availability) p.set('disponibilidade', availability); if (owner) p.set('proprietario', owner);
    if (sort !== 'popularity') p.set('ordem', sort);
    const nextQuery = p.toString();
    if (window.location.pathname === '/jogos' && window.location.search.slice(1) !== nextQuery) {
      written.current = nextQuery;
      window.history.replaceState(null, '', nextQuery ? `?${nextQuery}` : '/jogos');
    }
  }, [debounced, platform, genre, availability, owner, sort]);
  const games = useApi<G[]>(`/catalog/games?${qs}`, LIST_POLL_MS);
  const { error, loading, reload } = games;
  if (games.data) lastLists.set(qs, games.data);
  const data = games.data ?? lastLists.get(qs) ?? null;
  const filters = useApi<Filters>('/catalog/filters').data;
  const favs = useApi<string[]>(me ? '/me/favorites' : null);
  const active = [platform, genre, availability, owner].filter(Boolean).length + (sort !== 'popularity' ? 1 : 0);
  function clearFilters() { setQ(''); setDebounced(''); setPlatform(''); setGenre(''); setAvailability(''); setOwner(''); setSort('popularity'); }
  // Filtros ligados, cada um removível com um clique.
  const chips = [
    q && { key: 'q', label: `Busca: ${q}`, remove: () => { setQ(''); setDebounced(''); } },
    platform && { key: 'platform', label: FAMILY[platform] || platform, remove: () => setPlatform('') },
    genre && { key: 'genre', label: genre, remove: () => setGenre('') },
    availability && { key: 'availability', label: filters?.statuses[availability] || 'Disponibilidade', remove: () => setAvailability('') },
    owner && { key: 'owner', label: owner, remove: () => setOwner('') },
  ].filter((chip) => !!chip);
  async function toggleFav(id: string) {
    if (!me) return router.push('/entrar?proximo=/jogos');
    const on = favs.data?.includes(id);
    try {
      await (on ? del(`/me/favorites/${id}`) : put(`/me/favorites/${id}`));
      favs.setData(on ? (favs.data || []).filter((x) => x !== id) : [...(favs.data || []), id]);
      toast('ok', on ? 'Jogo removido dos favoritos.' : 'Jogo adicionado aos favoritos.');
    } catch {
      toast('error', 'Não foi possível atualizar os favoritos. Tente novamente.');
    }
  }
  return (
    <>
      <PageHeader title="Catálogo de jogos" subtitle="Veja o que está disponível agora, as filas e a previsão de espera." />
      <div className={`row catalog-filters${panel ? ' open' : ''}`}>
        <label className="field catalog-search"><span className="sr-only">Buscar</span>
          <div style={{ position: 'relative' }}><Search size={17} style={{ position: 'absolute', left: 12, top: 12 }} aria-hidden />
            <input style={{ paddingLeft: 38, width: '100%' }} placeholder="Buscar jogos ou gêneros…" value={q} onChange={(e) => setQ(e.target.value)} /></div></label>
        <button type="button" className="btn filters-toggle" aria-expanded={panel} onClick={() => setPanel((v) => !v)}>
          <SlidersHorizontal size={17} aria-hidden />Filtros{active > 0 && ` (${active})`}</button>
        <label className="field"><span className="sr-only">Console</span><select value={platform} onChange={(e) => setPlatform(e.target.value)}>
          <option value="">Consoles</option>{[...new Set(filters?.platforms.map((p) => p.family))].map((f) => <option key={f} value={f}>{FAMILY[f] || f}</option>)}</select></label>
        <label className="field"><span className="sr-only">Gênero</span><select value={genre} onChange={(e) => setGenre(e.target.value)}>
          <option value="">Gêneros</option>{[...new Set(filters?.genres)].map((g) => <option key={g}>{g}</option>)}</select></label>
        <label className="field"><span className="sr-only">Disponibilidade</span><select value={availability} onChange={(e) => setAvailability(e.target.value)}>
          <option value="">Disponibilidade</option>{filters && Object.entries(filters.statuses).map(([k, v]) => <option key={k} value={k}>{v}</option>)}</select></label>
        <label className="field"><span className="sr-only">Proprietário</span><select aria-label="Proprietário" value={owner} onChange={(e) => setOwner(e.target.value)}>
          <option value="">Proprietários</option>{[...new Set(filters?.owners)].map((o) => <option key={o} value={o}>{o}</option>)}</select></label>
        <label className="field"><span className="sr-only">Ordenar</span><select value={sort} onChange={(e) => setSort(e.target.value)}>
          <option value="popularity">Mais populares</option><option value="price">Menor preço</option><option value="title">Nome</option><option value="release">Lançamentos</option></select></label>
        {(active > 0 || q) && <button type="button" className="btn filters-clear" onClick={clearFilters}>Limpar</button>}
      </div>
      {error && <div className="stack catalog-error">
        <Alert kind={data ? 'warn' : 'error'} inline>{data ? 'Reconectando… a lista pode estar desatualizada.' : safeErrorMessage(error)}</Alert>
        {!data && <button type="button" className="btn" onClick={reload}>Tentar novamente</button>}
      </div>}
      {chips.length > 0 && <div className="filter-summary">
        {data && <span role="status">{data.length === 1 ? '1 jogo' : `${data.length} jogos`}</span>}
        {chips.map((chip) => <button key={chip.key} type="button" className="filter-chip" aria-label={`Remover filtro ${chip.label}`} onClick={chip.remove}>
          {chip.label}<X size={14} aria-hidden /></button>)}
      </div>}
      {loading && !data && !error ? <div className="games-grid" style={{ marginLeft: 0 }}>{Array.from({ length: 6 }).map((_, i) => <Skeleton key={i} h={182} />)}</div>
        : data && data.length ? (
          <div className="games-grid" style={{ marginLeft: 0 }}>
            {data.map((g) => {
              const priceMeta = g.coming_soon ? null
                : [availability !== 'available' && g.status_label, g.price_per_minute_cents != null && `${perMinute(g.price_per_minute_cents)}/min`].filter(Boolean).join(' · ') || null;
              return <GameCard key={g.id} g={g} favorite={favs.data?.includes(g.id)} onFavorite={toggleFav} priceMeta={priceMeta} />;
            })}
          </div>
        ) : !error && <Empty>
          <p>{availability === 'available' && chips.length === 1 ? 'Nenhum jogo livre agora.' : 'Nenhum jogo encontrado para estes filtros.'}</p>
          {chips.length > 0 && <button type="button" className="btn" onClick={clearFilters}>Ver todos os jogos</button>}
        </Empty>}
    </>
  );
}
export default function Page() { return <Suspense><Catalog /></Suspense>; }
