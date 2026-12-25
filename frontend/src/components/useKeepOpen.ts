'use client';
import { useEffect, useRef } from 'react';

/**
 * Com `locked`, a janela que contém o elemento devolvido (e as que estão por baixo) não fecha:
 * nem por Esc, nem pelo "Voltar" do Android, que pede o fechamento sem gerar tecla. Se o navegador
 * fechar mesmo assim, a janela reabre; o conteúdo continua montado, com códigos, erro e o que foi digitado.
 */
export function useKeepOpen(locked: boolean) {
  const anchor = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const own = anchor.current?.closest('dialog');
    if (!locked || !own) return;
    const windows = new Set<EventTarget | null>(document.querySelectorAll('dialog[open]'));
    // O navegador fecha um <dialog> no Esc repetido mesmo com o `cancel` recusado; barrar a tecla evita isso.
    const block = (event: KeyboardEvent) => { if (event.key === 'Escape') event.preventDefault(); };
    // Na captura do `window` o pedido é recusado antes de chegar à janela, inclusive à de baixo.
    const refuse = (event: Event) => {
      if (!windows.has(event.target)) return;
      event.preventDefault();
      event.stopPropagation();
    };
    const reopen = (event: Event) => {
      const node = event.target as HTMLDialogElement;
      if (!windows.has(node) || node.open || !node.isConnected) return;
      node.showModal();
      // A de baixo reaberta passaria por cima: esta volta para o topo.
      if (node !== own) { own.close(); own.showModal(); }
    };
    window.addEventListener('keydown', block, true);
    window.addEventListener('cancel', refuse, true);
    window.addEventListener('close', reopen, true);
    return () => {
      window.removeEventListener('keydown', block, true);
      window.removeEventListener('cancel', refuse, true);
      window.removeEventListener('close', reopen, true);
    };
  }, [locked]);
  return anchor;
}
