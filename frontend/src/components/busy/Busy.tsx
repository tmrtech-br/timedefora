'use client';
import Link from 'next/link';
import { useEffect, useId, useState } from 'react';
import { createPortal } from 'react-dom';
import LogoIcon from '@/components/LogoIcon';
import { ModalShell } from '@/components/ui';
import { useBusy } from './useBusy';
import styles from './Busy.module.css';

// Último botão `shared` clicado: numa tela em que várias ações dividem o mesmo "ocupado", só ele gira.
let pressed = '';

/**
 * Nível 1: giro no próprio botão. Aparece após 300 ms, fica ao menos 500 ms e trava o botão enquanto isso.
 * A largura não muda: o rótulo de espera já é reservado pelo CSS, sem entrar no texto da página.
 * `compact` é para botão só com ícone: o giro troca o ícone e o texto fica para leitor de tela.
 */
export function BusyButton({ busy, busyLabel, compact = false, shared = false, children, disabled, type = 'button', onClick, ...props }:
  React.ComponentPropsWithRef<'button'> & { busy: boolean; busyLabel: string; compact?: boolean; shared?: boolean }) {
  const id = useId();
  const mine = busy && (!shared || pressed === id);
  const { visible, slow } = useBusy(mine);
  // Terminada a ação, esquece o clique: uma ação seguinte de outro controle não gira este botão.
  useEffect(() => {
    if (!busy) return;
    return () => { if (pressed === id) pressed = ''; };
  }, [busy, id]);
  const working = mine || visible;
  // Quem usa `aria-disabled` mantém o foco no botão de propósito: sem `disabled`, a trava do giro é o
  // próprio `aria-disabled` e o clique barrado aqui.
  const keepsFocus = props['aria-disabled'] !== undefined;
  return <button {...props} type={type} aria-busy={working || undefined} title={slow ? 'Está demorando mais que o normal.' : props.title}
    aria-disabled={keepsFocus ? working || props['aria-disabled'] : undefined}
    onClick={(event) => {
      // `preventDefault` também segura o envio do formulário.
      if (keepsFocus && working) { event.preventDefault(); return; }
      if (shared) pressed = id;
      onClick?.(event);
    }}
    disabled={disabled || (working && !keepsFocus)}>
    <span className={styles.stack} data-reserve={compact ? undefined : busyLabel}>
      <span className={styles.idle} data-off={visible || undefined}>{children}</span>
      {visible && <span className={styles.doing} data-slow={(slow && !compact) || undefined}><span className={styles.spinner} data-spinner aria-hidden="true" />
        <span className={compact ? 'sr-only' : undefined}>{busyLabel}</span></span>}
      {/* Passados ~8 s avisa a demora, sem Cancelar (o pedido já saiu) e sem mudar o tamanho do botão. */}
      {slow && <span className={compact ? 'sr-only' : styles.late}>Demorando…</span>}
    </span>
  </button>;
}

/**
 * Nível 1 para controle que não é botão (chave ou lista): giro ao lado, com os mesmos tempos.
 * O filho recebe `working` e se desabilita com ele. O lugar do giro fica reservado para a tela não pular.
 */
export function BusyControl({ busy, label, before = false, children }:
  { busy: boolean; label: string; before?: boolean; children: (working: boolean) => React.ReactNode }) {
  const { visible, slow } = useBusy(busy);
  const working = busy || visible;
  const slot = <span className={styles.slot} role="status">{visible && <><span className={styles.spinner} data-spinner aria-hidden="true" />
    <span className="sr-only">{label}</span></>}</span>;
  return <span className={styles.control} aria-busy={working || undefined} title={slow ? 'Está demorando mais que o normal.' : undefined}>
    {before && slot}{children(working)}{!before && slot}
    {slow && <span className={styles.late}>Demorando…</span>}
  </span>;
}

type OverlayProps = {
  active: boolean;
  /** 2: cartão central que não bloqueia a tela. 3: bloqueio total, só para ação crítica. */
  level: 2 | 3;
  title: string;
  /** Estado real da ação; sem rodízio de frases. */
  message: string;
  /** Só quando interromper for seguro. Aparece junto do aviso de demora. */
  onCancel?: () => void;
  /** Só em consulta: o Cancelar do aviso volta à tela anterior, e sair da tela aborta a busca. */
  backOnCancel?: boolean;
  /** Nível 3: texto exibido quando a tela é liberada sem resposta. */
  stalledMessage?: string;
  /** Onde conferir o resultado depois da liberação; `null` quando não há página para isso. */
  stalledHref?: string | null;
  /** Nível 3: avisa quando a tela é liberada, para fechar a janela que cobriria o aviso. */
  onStalled?: () => void;
};

// Aberta direto no endereço não há tela anterior: vai para a inicial.
function goBack() {
  if (window.history.length > 1) window.history.back();
  else window.location.assign('/');
}

export function BusyOverlay({ active, level, title, message, onCancel: cancel, backOnCancel = false, onStalled, stalledHref = '/sessoes',
  stalledMessage = 'O pedido continua em andamento. Confira em Minhas sessões antes de tentar de novo.' }: OverlayProps) {
  const { visible, slow, stalled } = useBusy(active);
  const onCancel = cancel ?? (backOnCancel ? goBack : undefined);
  const blocking = level === 3 && visible && !stalled;
  // O navegador fecha um <dialog> no Esc repetido mesmo com o `cancel` recusado; barrar a tecla evita isso.
  useEffect(() => {
    if (!blocking) return;
    const block = (event: KeyboardEvent) => { if (event.key === 'Escape') event.preventDefault(); };
    window.addEventListener('keydown', block, true);
    return () => window.removeEventListener('keydown', block, true);
  }, [blocking]);
  const released = level === 3 && stalled;
  useEffect(() => { if (released) onStalled?.(); }, [released, onStalled]);
  // Em tela cheia só o elemento em tela cheia é desenhado, e uma janela aberta cobre o que está no `body`:
  // o aviso de liberação vai para dentro de quem está por cima.
  const [host, setHost] = useState<Element | null>(null);
  useEffect(() => {
    if (!released) return;
    const follow = () => {
      const open = document.querySelectorAll('dialog[open]');
      const full = document.fullscreenElement;
      setHost(open[open.length - 1] ?? (full && full !== document.documentElement ? full : document.body));
    };
    follow();
    // A janela pode fechar ou abrir depois da liberação.
    const windows = new MutationObserver(follow);
    windows.observe(document.body, { subtree: true, childList: true, attributes: true, attributeFilter: ['open'] });
    document.addEventListener('fullscreenchange', follow);
    return () => { windows.disconnect(); document.removeEventListener('fullscreenchange', follow); };
  }, [released]);

  if (!visible && level === 3) return null;

  // No nível 2 quem anuncia é o invólucro; no 3, o próprio texto dentro da janela.
  const announce = level === 3 ? 'status' : undefined;
  const body = <div className={styles.body}>
    <span className={styles.ring}><LogoIcon className={styles.logo} /></span>
    <p className={styles.message} role={announce}>{message}</p>
    <span className={styles.bar} aria-hidden="true"><i /></span>
    {slow && <p className={styles.slow} role={announce}>Está demorando mais que o normal.
      {level === 3 && !onCancel && ' Aguarde e não feche esta página.'}</p>}
    {slow && onCancel && <button type="button" className={`btn ${styles.cancel}`} onClick={onCancel}>Cancelar</button>}
  </div>;

  // Sem resposta por tempo demais: sai o bloqueio, sem cancelar o que já foi enviado. Os botões seguem travados.
  if (level === 3 && stalled) return host && createPortal(<div className={`card ${styles.released}`} role="status">
    <b>Ainda sem resposta</b>
    <p className={styles.message}>{stalledMessage}</p>
    {stalledHref && <Link className={`btn primary ${styles.cancel}`} href={stalledHref}>Ver minhas sessões</Link>}
  </div>, host);

  // A região viva fica sempre montada e só ganha conteúdo depois: criada já com texto, o leitor de tela pode não anunciar.
  if (level === 2) return <div className={styles.live} aria-live="polite">
    {visible && <div className={`card ${styles.floating}`}><b>{title}</b>{body}</div>}
  </div>;
  // Sem botão de fechar e sem Esc: a ação crítica não pode ser abandonada pela metade.
  return <ModalShell title={title} onClose={() => {}} showCloseButton={false} compact>{body}</ModalShell>;
}
