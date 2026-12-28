'use client';
import Link from 'next/link';
import { ArrowRight, BadgeDollarSign, Clock3, Gamepad2, Laptop, Monitor, Smartphone, Ticket, Radio, UserRound, ChevronsRight } from 'lucide-react';
import GameCard from '@/components/GameCard';
import HeroCarousel, { heroSlides } from '@/components/HeroCarousel';
import HomeLoading from '@/components/HomeLoading';
import { GamepadArt, PcArt, PhoneArt } from '@/components/DeviceArt';
import { Alert, Empty, Skeleton } from '@/components/ui';
import { safeErrorMessage } from '@/lib/api';
import { useApi } from '@/lib/hooks';
import { minutesLabel, moneyShort } from '@/lib/format';
import type { GameCard as G } from '@/lib/types';
import { useFeaturesState } from '@/lib/features';

// Card 340: a home era atualizada a cada 15 s (~35 KB de consulta ao banco por requisição). A disponibilidade
// continua viva no servidor; a aba também recarrega ao voltar a ficar visível.
const HOME_POLL_MS = 45_000;

type Home = {
  demo_mode: boolean; sales_paused: boolean;
  featured: (G & { packages: { minutes: number; price_cents: number }[];
    console: { name: string; available: boolean; status_label: string } | null }) | null;
  featured_games: G[]; sections?: { available_now?: G[] };
  live_queue: { game_title: string; game_slug: string; cover_url: string | null; console_name: string; playing: string | null;
    next: string | null; my_position: number | null; estimated_wait_minutes: number | null; size: number } | null;
};

export default function HomePage() {
  // Duas buscas: a parte igual para todos vem do cache da CDN; a fila ao vivo é sempre pedida ao servidor.
  const base = useApi<Omit<Home, 'live_queue'>>('/catalog/home?part=public', HOME_POLL_MS);
  const live = useApi<Pick<Home, 'live_queue'>>('/catalog/home?part=live', HOME_POLL_MS);
  const data: Home | null = base.data && { ...base.data, live_queue: live.data?.live_queue ?? null };
  const error = base.error ?? (data ? live.error : null);  // sem a parte pública não há página
  const reload = () => { base.reload(); live.reload(); };
  const liveWaiting = !data || (!live.data && !live.error);
  const featuresState = useFeaturesState();
  const features = featuresState.data;
  // Evita disparar busca de stream antes de /features responder, mas preserva fallback se /features falhar (B2).
  const streamsEnabled = !featuresState.loading && features?.public_streams_enabled !== false;
  const idle = !!data?.live_queue && !data.live_queue.playing && !data.live_queue.next && !data.live_queue.my_position;
  const homeJsonLd = {
    '@context': 'https://schema.org',
    '@graph': [
      {
        '@type': 'WebSite',
        name: 'timedefora',
        url: 'https://timedefora.com.br',
      },
      {
        '@type': 'Organization',
        name: 'timedefora',
        url: 'https://timedefora.com.br',
        logo: 'https://timedefora.com.br/logo.png',
      },
    ],
  };
  return (
    <>
      <script
        type="application/ld+json"
        dangerouslySetInnerHTML={{ __html: JSON.stringify(homeJsonLd) }}
      />
      {/* Card 500 (E3, E4, E5): o erro e a pausa ficam fixos na página, sem balão que some ou cobre botões. */}
      {error && !data && (
        <section className="home-error" aria-labelledby="home-error-title">
          <h1 id="home-error-title">timede<span className="hero-title-accent">fora</span></h1>
          <p>Sua locadora de games na nuvem.</p>
          <Alert kind="error" inline>{safeErrorMessage(error)}</Alert>
          <div className="row">
            <button type="button" className="btn primary" onClick={reload}>Tentar novamente</button>
            <Link className="btn" href="/jogos" prefetch={false}>Ver catálogo</Link>
          </div>
        </section>
      )}
      {error && data && <div className="home-notice"><Alert kind="warn" inline>Reconectando… os dados abaixo podem estar desatualizados.</Alert></div>}
      {data?.sales_paused && <div className="home-notice"><Alert kind="warn" inline>Vendas temporariamente pausadas pela operação.</Alert></div>}
      {!data && !error && <HomeLoading />}
      {data && <HeroCarousel slides={heroSlides(data.featured, [...(data.sections?.available_now ?? []), ...data.featured_games]
        .filter((g, i, all) => all.findIndex((x) => x.id === g.id) === i))}
        streams={streamsEnabled} demo={data.demo_mode} paused={data.sales_paused} />}

      {(data || !error) && <>
        <div className="section-title">
          <h2>Jogos em destaque</h2>
          <Link className="link-purple" href="/jogos" prefetch={false}>Ver catálogo completo <ArrowRight size={16} aria-hidden /></Link>
        </div>
        <div className="games-grid">
          {!data ? Array.from({ length: 6 }).map((_, i) => <Skeleton key={i} h={182} />) : data.featured_games.map((g) => <GameCard key={g.id} g={g} />)}
        </div>
      </>}

      {data && !data.featured_games.length && <div className="home-empty"><Empty>Nenhum jogo em destaque no momento.</Empty></div>}
      <section className="rent-cta" aria-labelledby="rent-cta-title">
        <div className="rent-cta-glow" aria-hidden />
        <span className="rent-cta-badge"><BadgeDollarSign size={16} aria-hidden />Renda extra</span>
        <div className="rent-cta-copy">
          <h2 id="rent-cta-title">Tem um console parado? <span>Alugue e ganhe dinheiro.</span></h2>
          <p>Você define os horários e recebe por Pix a cada sessão.</p>
        </div>
        <Link className="rent-cta-btn" href="/alugue-seu-console" prefetch={false}>Quero alugar meu console <ArrowRight size={18} aria-hidden /></Link>
      </section>
      <section className="devices" aria-labelledby="devices-title">
        <div className="devices-head">
          <span className="legal-eyebrow">Jogue em qualquer tela</span>
          <h2 id="devices-title">No PC, no controle ou no celular</h2>
          <p>Nada para instalar: abra o navegador, escolha o jogo e jogue em um console de verdade, transmitido em tempo real.</p>
        </div>
        <div className="devices-grid">
          <article className="device-card" style={{ '--i': 0 } as React.CSSProperties}><PcArt />
            <h3><Laptop size={18} aria-hidden />PC e notebook</h3><p>Jogue com teclado e mouse, com teclas personalizáveis, direto do navegador.</p></article>
          <article className="device-card" style={{ '--i': 1 } as React.CSSProperties}><GamepadArt />
            <h3><Gamepad2 size={18} aria-hidden />Controle</h3><p>Conecte seu controle por USB ou Bluetooth e sinta como se o console estivesse aí.</p></article>
          <article className="device-card" style={{ '--i': 2 } as React.CSSProperties}><PhoneArt />
            <h3><Smartphone size={18} aria-hidden />Celular</h3><p>Gire o telefone e use os controles na tela, ou pareie um controle Bluetooth.</p></article>
        </div>
      </section>
      <div className="lower-grid">
        <section className="panel live-panel" aria-labelledby="fila-ao-vivo">
          <div className="panel-title">
            <h2 id="fila-ao-vivo"><Radio aria-hidden />Fila ao vivo</h2>
            {data?.live_queue && <span className="game-tag">{data.live_queue.game_title}</span>}
          </div>
          {data?.live_queue && !idle ? (
            <div className="live-body">
              {data.live_queue.cover_url ? <img src={data.live_queue.cover_url} alt="" /> : <span className="live-thumb" />}
              <div className="live-users">
                <div><Gamepad2 aria-hidden />Jogando agora: <b>{data.live_queue.playing || 'ninguém'}</b></div>
                {data.live_queue.next && <div><ChevronsRight aria-hidden />Próximo: <b>{data.live_queue.next}</b></div>}
                {data.live_queue.my_position && <div><UserRound aria-hidden />Sua posição: <b>{data.live_queue.my_position}º</b></div>}
              </div>
              {data.live_queue.estimated_wait_minutes != null && <div className="live-eta">
                <span><Clock3 size={17} aria-hidden />Tempo estimado:</span>
                <strong>~ {minutesLabel(data.live_queue.estimated_wait_minutes)}</strong>
              </div>}
            </div>
          ) : <p className="muted" style={{ marginTop: 14 }}>{idle ? 'Ninguém na fila agora.' : (live.error && !live.data) || (base.error && !data) ? 'Não foi possível consultar a fila.'
            : liveWaiting ? 'Carregando…' : 'Nenhuma fila ativa no momento.'}</p>}
        </section>
        <section className="panel how-panel" aria-labelledby="como-funciona-home" id="como-funciona">
          <div className="panel-title"><h2 id="como-funciona-home">Como funciona</h2></div>
          <div className="steps">
            <div className="step"><Gamepad2 aria-hidden /><b>1. Escolha o jogo</b><small>Navegue pelo catálogo e selecione o seu favorito.</small></div>
            <div className="step"><Ticket aria-hidden /><b>2. Compre o tempo</b><small>Alugue por minutos, de forma rápida e segura.</small></div>
            <div className="step"><Monitor aria-hidden /><b>3. Jogue no navegador</b><small>Conecte-se na nuvem e jogue na hora, sem console.</small></div>
          </div>
        </section>
      </div>
    </>
  );
}
