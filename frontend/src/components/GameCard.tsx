'use client';
import { useState } from 'react';
import Link from 'next/link';
import { useRouter } from 'next/navigation';
import { openWithCover } from '@/lib/coverTransition';
import { Gamepad2, Heart, ListOrdered, UserRound } from 'lucide-react';
import Stars from '@/components/Stars';
import TiltSpotlight from '@/components/TiltSpotlight';
import type { GameCard as G } from '@/lib/types';
import { useFeatures } from '@/lib/features';
import { PLATFORM_SHORT } from '@/lib/format';
import { rememberGamePreview } from '@/lib/gamePreview';
import { BusyButton } from '@/components/busy/Busy';

export function platformLabel(g: G) {
  return g.platforms.map((p) => PLATFORM_SHORT[p.code] || p.code).join(' · ') || '—';
}

export default function GameCard({ g, favorite, onFavorite, priceMeta }: { g: G; favorite?: boolean; onFavorite?: (id: string) => void | Promise<unknown>; priceMeta?: string | null }) {
  const [saving, setSaving] = useState(false);
  const router = useRouter();
  const features = useFeatures();
  const ownerLabel = !g.coming_soon && g.owner_label?.trim() ? g.owner_label.trim() : null;
  const showRating = !g.coming_soon && g.rating != null && features?.catalog_ratings_enabled !== false;
  // Sem nenhuma avaliação o servidor manda 5,0 por regra; na tela vira "Novo" (card 500, D1).
  const unrated = g.rating_count === 0;
  const ratingText = g.rating != null ? g.rating.toLocaleString('pt-BR', { minimumFractionDigits: 1, maximumFractionDigits: 1 }) : '';
  return (
    <TiltSpotlight as="article" className={`game-card${g.coming_soon ? ' coming-soon' : ''}`}>
      {g.coming_soon && <span className="soon-ribbon">Em breve</span>}
      <div className="game-art">
        {g.cover_url && <img className="game-art-img" src={g.cover_url} alt="" loading="lazy" decoding="async" />}
        {!g.cover_url && <span className="ph"><Gamepad2 size={34} aria-hidden /></span>}
        {onFavorite && (
          <BusyButton compact className="fav-btn" busy={saving} busyLabel="Salvando favorito…" onClick={async () => { setSaving(true); try { await onFavorite(g.id); } finally { setSaving(false); } }} aria-pressed={!!favorite} aria-label={favorite ? `Remover ${g.title} dos favoritos` : `Favoritar ${g.title}`}>
            <Heart size={15} fill={favorite ? '#c13eff' : 'none'} color={favorite ? '#c13eff' : '#fff'} />
          </BusyButton>
        )}
      </div>
      <div className="game-info">
        <strong title={g.title}>{g.title}</strong>
        <div className="game-meta">
          <span className="game-platform" title={platformLabel(g)}><Gamepad2 aria-hidden /><span>{platformLabel(g)}</span></span>
          {!g.coming_soon && <span title={g.status_label}><ListOrdered aria-hidden />Fila: {g.queue_size}</span>}
        </div>
        {showRating && unrated && <div className="game-rating"><span className="game-new">Novo</span></div>}
        {showRating && !unrated && (
          <div className="game-rating" aria-label={`Avaliação: ${ratingText} de 5 estrelas`} title={`Avaliação: ${ratingText} de 5 estrelas`}>
            <Stars value={g.rating!} size={12} />
            <span className="game-rating-value" aria-hidden>{ratingText}</span>
          </div>
        )}
        {ownerLabel && (
          <div className="game-owner" title={`Proprietário: ${ownerLabel}`}>
            <UserRound aria-hidden />
            <span className="sr-only">Proprietário:</span>{' '}
            <span className="game-owner-name">{ownerLabel}</span>
          </div>
        )}
        {priceMeta && <div className="small muted game-card-price">{priceMeta}</div>}
        <Link className="btn-card" href={`/jogos/${g.slug}`} prefetch={false} onClick={(event) => { rememberGamePreview(g); openWithCover(event, `/jogos/${g.slug}`, (href) => router.push(href)); }} aria-label={`Ver detalhes de ${g.title}`}>Ver detalhes</Link>
      </div>
    </TiltSpotlight>
  );
}
