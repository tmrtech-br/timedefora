import type { MouseEvent } from 'react';

type Transition = { skipTransition: () => void };
type Doc = Document & { startViewTransition?: (update: () => Promise<void>) => Transition };

/** Espera a capa da página de destino aparecer; devolve false se demorar demais. */
function whenCoverShows(pathname: string, limit: number) {
  return new Promise<boolean>((resolve) => {
    const started = performance.now();
    const check = () => {
      if (window.location.pathname === pathname && document.querySelector('.game-hero img')) return resolve(true);
      if (performance.now() - started > limit) return resolve(false);
      window.setTimeout(check, 30);       // não usar requestAnimationFrame: a tela fica parada durante a captura
    };
    check();
  });
}

/**
 * Ao abrir um jogo pelo cartão, a capa "cresce" até a posição dela na página do jogo (View Transitions).
 * Navegador sem suporte, "reduzir movimento", clique com Ctrl/Shift ou capa ausente: navegação normal.
 */
export function openWithCover(event: MouseEvent<HTMLElement>, href: string, navigate: (href: string) => void) {
  const doc = document as Doc;
  if (!doc.startViewTransition || event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
  if (window.matchMedia('(prefers-reduced-motion: reduce)').matches) return;
  const art = event.currentTarget.closest('.game-card')?.querySelector<HTMLElement>('.game-art');
  if (!art?.style.backgroundImage) return;
  event.preventDefault();
  art.style.viewTransitionName = 'game-cover';
  const transition = doc.startViewTransition(async () => {
    art.style.viewTransitionName = '';
    navigate(href);
    if (!await whenCoverShows(href, 900)) transition.skipTransition();
  });
}
