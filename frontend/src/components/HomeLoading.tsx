import { Skeleton } from '@/components/ui';

/** Primeira pintura da home (card 500, P1): título e texto fixos saem antes dos dados; o resto entra em blocos. */
export default function HomeLoading({ label = 'Carregando a página inicial' }: { label?: string }) {
  return (
    <div className="home-loading">
      <h1>timede<span className="hero-title-accent">fora</span></h1>
      <p>Sua locadora de games na nuvem.</p>
      <span className="sr-only" role="status">{label}</span>
      <Skeleton h={44} w={260} />
      <Skeleton h={270} />
    </div>
  );
}
