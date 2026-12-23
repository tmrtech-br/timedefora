import { preconnect } from 'react-dom';
import { Skeleton } from '@/components/ui';

/**
 * Primeira pintura da home (card 500, P1): título e texto fixos saem antes dos dados; o resto entra em blocos.
 * Usa as mesmas classes do destaque (HeroCarousel) para o título não mudar de lugar quando os dados chegam.
 */
export default function HomeLoading({ label = 'Carregando a página inicial' }: { label?: string }) {
  // O endereço do banner só chega com os dados; abrir a conexão com o servidor das imagens já adianta o download.
  preconnect('https://images.igdb.com');
  return (
    <section className="hero hero-carousel home-loading" aria-labelledby="hero-title">
      <div className="hero-art hero-art--loading" aria-hidden="true" />
      <div className="hero-copy">
        <h1 id="hero-title">timede<span className="hero-title-accent">fora</span></h1>
        <p className="hero-lead">Sua locadora de games na nuvem.</p>
        <span className="sr-only" role="status">{label}</span>
        <div className="hero-feature-slot"><Skeleton h={60} w="80%" /></div>
        <div className="hero-actions"><Skeleton h={44} w={170} /></div>
      </div>
      <div className="hero-panel" aria-hidden="true"><Skeleton h={110} /></div>
    </section>
  );
}
