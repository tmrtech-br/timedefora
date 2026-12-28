'use client';
import Link from 'next/link';
import { useEffect, useRef, useState } from 'react';
import { ChevronLeft, ChevronRight, Clock3, Gamepad2, ListOrdered, Pause, Play, Radio } from 'lucide-react';
import { get } from '@/lib/api';
import { minutesLabel, moneyShort, moneyWithCents } from '@/lib/format';
import type { GameCard as G } from '@/lib/types';

type Package = { minutes: number; price_cents: number };
type Detail = { packages: Package[]; public_stream?: { status: string } | null };
export type HeroGame = G & { packages?: Package[] };

const INTERVAL_MS = 7000;
const SWIPE_PX = 50;

/** Jogos que passam no topo: o destaque primeiro, depois os demais que ja podem ser jogados e tem banner. */
export function heroSlides(featured: HeroGame | null | undefined, others: G[]): HeroGame[] {
  const extra = others.filter((g) => g.id !== featured?.id && !g.coming_soon && g.banner_url);
  return featured ? [featured, ...extra] : extra;
}

/** No celular o navegador escolhe a versão 720p do banner do IGDB em vez da 1080p (card 500, P3). */
export function bannerSources(url: string) {
  return url.includes('/t_1080p/') ? { srcSet: `${url.replace('/t_1080p/', '/t_720p/')} 1280w, ${url} 1920w`, sizes: '100vw' } : {};
}

export default function HeroCarousel({ slides, streams, demo, paused = false }: { slides: HeroGame[]; streams: boolean; demo: boolean; paused?: boolean }) {
  const [slug, setSlug] = useState('');
  const [userPaused, setUserPaused] = useState(false);
  const [holding, setHolding] = useState(false);   // mouse ou teclado nos botoes: o destino do clique nao muda
  const [still, setStill] = useState(true);        // movimento reduzido ou aba escondida
  const [seen, setSeen] = useState<string[]>([]);  // banners ja pedidos
  const [broken, setBroken] = useState<string[]>([]);  // banners que falharam ao carregar
  const [details, setDetails] = useState<Record<string, Detail>>({});
  const touch = useRef<number | null>(null);
  const dots = useRef<HTMLDivElement>(null);

  const count = slides.length;
  const index = Math.max(0, slides.findIndex((s) => s.slug === slug));
  const game: HeroGame | undefined = slides[index];
  const many = count > 1;
  const playing = many && !userPaused && !holding && !still;
  const go = (step: number) => setSlug(slides[(index + step + count) % count].slug);

  useEffect(() => {
    const query = window.matchMedia('(prefers-reduced-motion: reduce)');
    const update = () => setStill(query.matches || document.visibilityState === 'hidden');
    update();
    query.addEventListener('change', update);
    document.addEventListener('visibilitychange', update);
    return () => { query.removeEventListener('change', update); document.removeEventListener('visibilitychange', update); };
  }, []);

  const nextSlug = many ? slides[(index + 1) % count].slug : '';
  const prevSlug = many ? slides[(index - 1 + count) % count].slug : '';
  const preloadAdjacent = () => {
    setSeen((old) => {
      const add = [nextSlug, prevSlug].filter((s): s is string => !!s && !old.includes(s));
      return add.length ? [...old, ...add] : old;
    });
  };
  useEffect(() => {
    if (!playing) return;
    const timer = window.setTimeout(() => setSlug(nextSlug), INTERVAL_MS);
    return () => window.clearTimeout(timer);
  }, [playing, nextSlug, game?.slug]);

  // No celular os pontos rolam de lado: o do jogo atual fica sempre a vista (sem mexer na rolagem da pagina).
  useEffect(() => {
    const row = dots.current;
    const dot = row?.children[index];
    if (!row || !dot) return;
    const [a, b] = [row.getBoundingClientRect(), dot.getBoundingClientRect()];
    row.scrollLeft += b.left - a.left - (a.width - b.width) / 2;
  }, [index, count]);

  // Carrega o banner atual imediatamente e adia o pré-carregamento do próximo slide (Card 564)
  // para não disputar banda/CPU com o LCP; após o atraso, pré-carrega mesmo pausado ou com movimento reduzido (B1).
  useEffect(() => {
    if (!game?.slug) return;
    setSeen((old) => (old.includes(game.slug) ? old : [...old, game.slug]));
  }, [game?.slug]);
  useEffect(() => {
    if (!nextSlug) return;
    const timer = window.setTimeout(() => {
      setSeen((old) => (old.includes(nextSlug) ? old : [...old, nextSlug]));
    }, 2500);
    return () => window.clearTimeout(timer);
  }, [nextSlug]);

  // A home so traz os pacotes do destaque; os dos outros jogos, e se ha transmissao, vem da pagina de cada um.
  const needsDetail = !!game && (streams || !game.packages) && !details[game.slug];
  useEffect(() => {
    if (!needsDetail || !game) return;
    let active = true;
    get<Detail>(`/catalog/games/${game.slug}?part=public`)
      .then((d) => { if (active) setDetails((old) => ({ ...old, [game.slug]: d })); })
      .catch(() => { /* sem resposta agora; tenta de novo na proxima passagem */ });
    return () => { active = false; };
  }, [needsDetail, game?.slug]);

  const packages = game ? game.packages ?? details[game.slug]?.packages : undefined;
  const hasPackages = Boolean(packages && packages.length > 0);
  const perMinutePrice = !hasPackages && packages && game?.price_per_minute_cents != null
    ? `${moneyWithCents(game.price_per_minute_cents)}/min`
    : null;
  const showPriceSection = !packages || hasPackages || perMinutePrice !== null;
  // Card 500 (C9): o botao so existe com transmissao no ar.
  const live = streams && !!game && details[game.slug]?.public_stream?.status === 'live';
  const online = !!game && ['available', 'in_use', 'queue_open'].includes(game.status);
  const free = game?.status === 'available' && game.queue_size === 0;
  // Segura a troca com o mouse ou com o foco do teclado sobre os controles do destaque
  // e já adianta os banners adjacentes para troca manual instantânea (B1).
  const hold = {
    onPointerEnter: (e: React.PointerEvent) => { if (e.pointerType === 'mouse') { setHolding(true); preloadAdjacent(); } },
    onPointerLeave: () => setHolding(false),
    onFocus: (e: React.FocusEvent) => { if (e.target.matches(':focus-visible')) { setHolding(true); preloadAdjacent(); } },
    onBlur: () => setHolding(false),
  };

  return (
    <section className="hero hero-carousel" aria-labelledby="hero-title" aria-roledescription={many ? 'carrossel' : undefined}
      onTouchStart={(e) => { touch.current = e.touches[0].clientX; }}
      onTouchEnd={(e) => {
        const moved = touch.current === null ? 0 : e.changedTouches[0].clientX - touch.current;
        touch.current = null;
        if (many && Math.abs(moved) > SWIPE_PX) go(moved < 0 ? 1 : -1);
      }}>
      {slides.length === 0 && <div className="hero-art" aria-hidden="true" />}
      {slides.map((s, i) => {
        const hasBanner = Boolean(s.banner_url && !broken.includes(s.slug));
        const showCustom = hasBanner && (i === index || seen.includes(s.slug));
        return (
          <div key={s.slug} className={`hero-art hero-slide${i === index ? ' on' : ''}${hasBanner ? ' hero-art--custom' : ''}`} aria-hidden="true">
            {showCustom && s.banner_url && (
              <img className="hero-art-bg" {...bannerSources(s.banner_url)} src={s.banner_url} alt="" fetchPriority={i === index ? 'high' : 'low'} referrerPolicy="no-referrer" />
            )}
            {showCustom && s.banner_url && (
              <img
                className="hero-art-img"
                {...bannerSources(s.banner_url)}
                src={s.banner_url}
                fetchPriority={i === index ? 'high' : 'low'}
                alt=""
                referrerPolicy="no-referrer"
                onError={() => setBroken((old) => (old.includes(s.slug) ? old : [...old, s.slug]))}
              />
            )}
          </div>
        );
      })}
      <div className="hero-copy">
        <h1 id="hero-title">timede<span className="hero-title-accent">fora</span></h1>
        <p className="hero-lead">Sua locadora de games na nuvem.</p>
        {game ? <>
          <div className="hero-feature-slot" aria-live={playing ? 'off' : 'polite'}>
            <p className="hero-feature" key={game.slug}><strong>{game.title}</strong>{game.short_description && <span>{game.short_description}</span>}</p>
          </div>
          <div className="hero-actions" {...hold}>
            {paused
              ? <Link className="btn-ghost" href={`/jogos/${game.slug}`} prefetch={false} aria-label={`Ver detalhes: ${game.title}`}>Ver detalhes</Link>
              : <Link className="btn-primary" href={`/jogos/${game.slug}#reservar`} prefetch={false} aria-label={`Jogar agora: ${game.title}`}><Play size={18} aria-hidden />Jogar agora</Link>}
            {live && <Link className="btn-ghost" href={`/jogos/${game.slug}#ao-vivo`} prefetch={false} aria-label={`Assistir ao vivo: ${game.title}`}><Radio size={18} aria-hidden />Assistir ao vivo</Link>}
          </div>
        </> : <p>Nenhum jogo publicado ainda.</p>}
      </div>
      {game && (
        <aside className="hero-panel" aria-label="Pacotes e disponibilidade">
          {hasPackages && packages!.slice(0, 3).map((p) => (
            <div className="price-line" key={p.minutes}><Clock3 aria-hidden /><span>{p.minutes} min — {moneyShort(p.price_cents)}</span></div>
          ))}
          {!packages && <div className="muted-line">Consultando preços…</div>}
          {perMinutePrice && <div className="price-line"><Clock3 aria-hidden /><span>{perMinutePrice}</span></div>}
          {showPriceSection && <hr />}
          {free ? <div className="console-ok"><Gamepad2 size={22} aria-hidden />Livre agora</div>
            : online || game.queue_size > 0 ? <>
              <div className="muted-line"><ListOrdered aria-hidden />Fila: <span className="hl">{game.queue_size} {game.queue_size === 1 ? 'jogador' : 'jogadores'}</span></div>
              {game.estimated_wait_minutes != null && <div className="muted-line"><Clock3 aria-hidden />Tempo estimado: <strong>~ {minutesLabel(game.estimated_wait_minutes)}</strong></div>}
            </> : <div className="console-ok off"><Gamepad2 size={22} aria-hidden />Indisponível no momento</div>}
        </aside>
      )}
      {many && (
        <div className="hero-nav" role="group" aria-label="Trocar o jogo em destaque" {...hold}>
          <button type="button" onClick={() => go(-1)} aria-label="Jogo anterior"><ChevronLeft size={18} aria-hidden /></button>
          {/* Arrastar aqui rola os pontos; nao conta como passar de jogo. */}
          <div className="hero-dots" ref={dots} onTouchStart={(e) => e.stopPropagation()} onTouchEnd={(e) => e.stopPropagation()}>
            {slides.map((s, i) => (
              <button type="button" key={s.slug} onClick={() => setSlug(s.slug)} aria-label={`Mostrar ${s.title}`} aria-current={i === index ? 'true' : undefined}><span /></button>
            ))}
          </div>
          <button type="button" onClick={() => go(1)} aria-label="Próximo jogo"><ChevronRight size={18} aria-hidden /></button>
          <button type="button" onClick={() => setUserPaused((v) => !v)} aria-label={userPaused ? 'Retomar a troca automática' : 'Pausar a troca automática'}>
            {userPaused ? <Play size={15} aria-hidden /> : <Pause size={15} aria-hidden />}
          </button>
        </div>
      )}
      {demo && <span className="demo-tag">Dados de demonstração · consoles e pagamentos simulados</span>}
    </section>
  );
}
