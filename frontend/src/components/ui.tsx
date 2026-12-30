'use client';
import { cloneElement, isValidElement, useEffect, useId, useRef, useState } from 'react';
import { Loader2 } from 'lucide-react';
import { safeErrorMessage, type ApiError } from '@/lib/api';
import switchStyles from '@/app/configuracoes/settings.module.css';
import { SystemAlert, InlineNotice, updateNoticeDialog, type NoticeKind } from './Toaster';

export function PageHeader({ title, subtitle, children }: { title: string; subtitle?: string; children?: React.ReactNode }) {
  return (
    <div className="page-header">
      <div><h1>{title}</h1>{subtitle && <p>{subtitle}</p>}</div>
      {children && <div className="row">{children}</div>}
    </div>
  );
}

/** `inline`: informação que não pode sumir (destino de pagamento, bloqueio, erro de tela). Sem ela, é aviso flutuante. */
export function Alert({ kind = 'info', children, dismissible = true, inline = false }: { kind?: NoticeKind; children: React.ReactNode; dismissible?: boolean; inline?: boolean }) {
  const content = kind === 'error' && typeof children === 'string' ? safeErrorMessage(children) : children;
  if (inline) return <InlineNotice kind={kind}>{content}</InlineNotice>;
  return <SystemAlert key={typeof content === 'string' ? `${kind}:${content}` : kind} kind={kind} dismissible={dismissible}>{content}</SystemAlert>;
}

export function ErrorBox({ error, onRetry }: { error: ApiError | Error | null; onRetry?: () => void }) {
  if (!error) return null;
  const message = safeErrorMessage(error);
  return (
    <Alert key={message} kind="error" dismissible={!onRetry}>
      <span>{message} {onRetry && <button className="btn sm" onClick={onRetry} style={{ marginLeft: 8 }}>Tentar novamente</button>}</span>
    </Alert>
  );
}

/** Falha de um bloco da tela: o aviso fica dentro do bloco e diz o que não carregou. */
export function BlockError({ what, error, onRetry }: { what: string; error: ApiError | Error | null; onRetry: () => void }) {
  if (!error) return null;
  return (
    <Alert inline kind="error">
      <span>Não foi possível carregar {what}. {safeErrorMessage(error)} <button type="button" className="btn sm" onClick={onRetry} style={{ marginLeft: 8 }}>Tentar novamente</button></span>
    </Alert>
  );
}

export function Empty({ children }: { children: React.ReactNode }) {
  return <div className="empty">{children}</div>;
}

export function Skeleton({ h = 120, w = '100%' }: { h?: number; w?: number | string }) {
  return <div className="skeleton" style={{ height: h, width: w }} aria-hidden />;
}

export function Loading({ label = 'Carregando…' }: { label?: string }) {
  return <div className="row muted" role="status"><Loader2 className="spin" size={18} aria-hidden />{label}</div>;
}

/** Limite padrão de caracteres dos campos de texto do site (campos mais longos informam `maxLength` explicitamente). */
export const TEXT_MAX = 50;
const TEXTAREA_MAX = 2000;
const COUNTED_TYPES = new Set(['text', 'search', 'tel', 'url']);

type ControlProps = { type?: string; value?: unknown; maxLength?: number; onBlur?: (e: React.FocusEvent) => void; [k: string]: unknown };
type Control = HTMLInputElement | HTMLSelectElement | HTMLTextAreaElement;

/** Mensagem do sistema para cada falha de validação, no lugar do balão do navegador. */
export function validationMessage(el: Control): string {
  const v = el.validity;
  if (v.valid) return '';
  if (v.customError) return el.validationMessage;
  if (v.valueMissing) return el.type === 'checkbox' ? 'Marque este campo.' : el.tagName === 'SELECT' ? 'Selecione uma opção.' : 'Preencha este campo.';
  if (v.typeMismatch) return el.type === 'email' ? 'Informe um e-mail válido.' : el.type === 'url' ? 'Informe um endereço válido, começando com https://.' : 'Confira o formato deste campo.';
  if (v.patternMismatch) return el.title || 'Confira o formato deste campo.';
  if (v.tooShort) return `Use pelo menos ${(el as HTMLInputElement).minLength} caracteres.`;
  if (v.rangeUnderflow) return `O valor mínimo é ${(el as HTMLInputElement).min}.`;
  if (v.rangeOverflow) return `O valor máximo é ${(el as HTMLInputElement).max}.`;
  return 'Informe um valor válido.';
}

/**
 * Campo com rótulo, dica, erro, contador de caracteres e obrigatoriedade.
 * - Inputs de texto recebem `maxLength` padrão de 50 (textarea: 2000) e exibem o contador "n/máx".
 * - `required`: ao sair do campo vazio, mostra "Preencha este campo." (o servidor também valida).
 */
export function Field({ label, error, children, hint, help, required, mark }: { label: string; mark?: React.ReactNode; error?: string; children: React.ReactNode; hint?: string; help?: string; required?: boolean }) {
  const id = useId();
  const rootRef = useRef<HTMLDivElement>(null);
  const [touched, setTouched] = useState(false);
  const [nativeError, setNativeError] = useState('');
  useEffect(() => {
    const form = rootRef.current?.closest('form');
    if (!form) return;
    const onReset = () => { setTouched(false); setNativeError(''); };
    form.addEventListener('reset', onReset);
    return () => form.removeEventListener('reset', onReset);
  }, []);
  const el = isValidElement<ControlProps>(children) ? children : null;
  const tag = el && typeof el.type === 'string' ? el.type : '';
  const props = (el?.props || {}) as ControlProps;
  const isText = tag === 'textarea' || (tag === 'input' && COUNTED_TYPES.has(props.type ?? 'text'));
  const max = isText ? (props.maxLength ?? (tag === 'textarea' ? TEXTAREA_MAX : TEXT_MAX)) : props.maxLength;
  const value = typeof props.value === 'string' ? props.value : null;
  const mandatory = Boolean(required || props.required);
  const emptyErr = mandatory && touched && value !== null && !value.trim() ? 'Preencha este campo.' : undefined;
  const shownError = error || nativeError || emptyErr;
  const describedBy = [hint && !shownError ? `${id}-hint` : '', shownError ? `${id}-err` : '', isText && value !== null ? `${id}-count` : ''].filter(Boolean).join(' ') || undefined;
  const control = el
    ? cloneElement(el, {
      id, 'aria-describedby': describedBy, 'aria-invalid': shownError ? true : undefined,
      ...(max ? { maxLength: max } : {}), ...(required ? { required: true, 'aria-required': true } : {}),
      onBlur: (e: React.FocusEvent) => { setTouched(true); props.onBlur?.(e); },
      onInvalid: (e: React.FormEvent<Control>) => {
        e.preventDefault();                       // sem o balão do navegador: a mensagem aparece abaixo do campo
        const node = e.currentTarget;
        setNativeError(validationMessage(node));
        if (node.form?.querySelector('input:invalid, select:invalid, textarea:invalid') === node) node.focus();
      },
      onInput: (e: React.FormEvent<Control>) => {
        if (nativeError) setNativeError(validationMessage(e.currentTarget));
        (props.onInput as ((event: React.FormEvent) => void) | undefined)?.(e);
      },
    })
    : children;
  const near = max && value !== null && value.length >= max * 0.9;
  return (
    <div ref={rootRef} className={`field ${shownError ? 'invalid' : ''}`}>
      <div className="field-label">
        {mark}
        <label htmlFor={id}>{label}{mandatory && <span className="req" aria-hidden> *</span>}</label>
        {help && <FieldHelp text={help} />}
      </div>
      {control}
      <div className="field-foot">
        <span>
          {hint && !shownError && <span id={`${id}-hint`} className="dim small">{hint}</span>}
          {shownError && <span id={`${id}-err`} className="err" role="alert">{shownError}</span>}
        </span>
        {isText && max && value !== null && <span id={`${id}-count`} className={`counter ${near ? 'near' : ''}`} aria-live="polite">{value.length}/{max}</span>}
      </div>
    </div>
  );
}

export function FieldHelp({ text }: { text: string }) {
  const id = useId();
  const tooltip = useRef<HTMLSpanElement>(null);
  function show(anchor: HTMLButtonElement) {
    const help = tooltip.current;
    if (!help) return;
    if (!help.matches(':popover-open')) help.showPopover();
    const rect = anchor.getBoundingClientRect();
    const left = Math.max(8, Math.min(rect.left, document.documentElement.clientWidth - help.offsetWidth - 8));
    const top = rect.top >= help.offsetHeight + 14 ? rect.top - help.offsetHeight - 6 : rect.bottom + 6;
    help.style.left = `${left}px`;
    help.style.top = `${top}px`;
  }
  function hide() {
    if (tooltip.current?.matches(':popover-open')) tooltip.current.hidePopover();
  }
  return <span className="field-help">
    <button type="button" aria-label="Ajuda sobre o campo" aria-describedby={id}
      onMouseEnter={(e) => show(e.currentTarget)} onMouseLeave={hide}
      onFocus={(e) => show(e.currentTarget)} onBlur={hide}
      onKeyDown={(e) => { if (e.key === 'Escape' && tooltip.current?.matches(':popover-open')) { e.preventDefault(); hide(); } }}>?</button>
    <span id={id} ref={tooltip} popover="manual" role="tooltip">{text}</span>
  </span>;
}

const LABELS: Record<string, string> = {
  online: 'online', offline: 'offline', degraded: 'degradado', maintenance: 'manutenção', unconfigured: 'não configurado', disabled: 'desativado',
  pairing: 'pareando', error: 'erro', passed: 'aprovado', failed: 'falhou', not_available: 'indisponível', draft: 'rascunho',
  published: 'publicado', unpublished: 'despublicado', archived: 'arquivado', open: 'aberto', in_progress: 'em andamento', resolved: 'resolvido', closed: 'fechado',
};

export function StatusPill({ status, map, tone }: { status: string; map?: Record<string, string>; tone?: string }) {
  const t = tone || ({ confirmed: 'green', approved: 'green', active: 'cyan', completed: 'purple', pending_payment: 'amber', pending: 'amber',
    cancelled: 'red', rejected: 'red', expired: 'red', no_show: 'red', needs_resolution: 'amber', refunded: 'purple', online: 'green',
    offline: 'red', maintenance: 'amber', passed: 'green', failed: 'red', not_available: 'amber' } as Record<string, string>)[status] || '';
  return <span className={`pill ${t}`}>{map?.[status] || LABELS[status] || status}</span>;
}

export function ModalShell({ title, onClose, children, allowEscape = false, closeLabel = 'Fechar', closeButtonClassName = 'sm', showCloseButton = true, closeOnBackdrop = false, compact = false, hideTitle = false, className = '', open, describedBy }: {
  title: string; onClose: () => void; children: React.ReactNode; allowEscape?: boolean; closeLabel?: string; closeButtonClassName?: string; showCloseButton?: boolean; closeOnBackdrop?: boolean; compact?: boolean;
  /** O conteúdo desenha o próprio título; `title` continua sendo o nome acessível da janela. */
  hideTitle?: boolean; className?: string;
  /** Controlado: o conteúdo continua montado (e o estado preservado) com a janela fechada. Sem `open`, abre ao montar. */
  open?: boolean;
  /** Id do texto que o leitor de tela anuncia junto com o título. */
  describedBy?: string;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const closeButton = useRef<HTMLButtonElement>(null);
  const opener = useRef<HTMLElement | null>(null);
  const shown = open ?? true;
  useEffect(() => {
    const node = dialog.current;
    if (!node) return;
    if (shown && !node.open) {
      opener.current = document.activeElement instanceof HTMLElement ? document.activeElement : null;
      node.showModal();
      // Sem o botão de fechar, o foco vai para a ação segura marcada com data-autofocus.
      (closeButton.current ?? node.querySelector<HTMLElement>('[data-autofocus]'))?.focus();
      // Título próprio: a janela abre no começo, mesmo que o navegador tenha rolado até um controle.
      if (hideTitle) node.scrollTop = 0;
      updateNoticeDialog();
    } else if (!shown && node.open) {
      node.close();   // o navegador devolve o foco a quem abriu a janela
      updateNoticeDialog();
    }
  }, [shown, hideTitle]);
  useEffect(() => {
    const node = dialog.current;
    return () => {
      if (node?.open) node.close();
      updateNoticeDialog();
      // Desmontada, a janela já saiu do DOM e o navegador não devolve o foco: devolve a quem a abriu.
      const back = opener.current;
      if (back?.isConnected && (!document.activeElement || document.activeElement === document.body)) back.focus();
    };
  }, []);
  return (
    <dialog ref={dialog} className={`card modal modal-shell${compact ? ' modal-compact' : ''}${className ? ` ${className}` : ''}`} aria-modal="true" aria-label={title} aria-describedby={describedBy} onCancel={(event) => {
      // O cancel de uma janela ou campo de dentro não fecha esta.
      if (event.target !== event.currentTarget) return;
      // Esc e clique fora são opt-in, para telas que não guardam alterações.
      event.preventDefault();
      if (allowEscape) onClose();
    }} onClose={(event) => {
      // Recusar o `cancel` não basta: no Esc repetido o navegador fecha o <dialog> assim mesmo, e a tela ficava
      // achando que ele estava aberto (sem reabrir até recarregar). Quem decide é o estado: se ainda está aberto, reabre.
      const node = event.currentTarget;
      if (event.target === node && shown && node.isConnected && !node.open) { node.showModal(); updateNoticeDialog(); }
    }} onClick={closeOnBackdrop ? (event) => {
      // Clique no fundo chega como clique no próprio <dialog>, fora do retângulo dele.
      const box = event.currentTarget.getBoundingClientRect();
      const outside = event.clientX < box.left || event.clientX > box.right || event.clientY < box.top || event.clientY > box.bottom;
      if (event.target === event.currentTarget && outside) onClose();
    } : undefined}>
        {!hideTitle && <div className="spread" style={{ marginBottom: 12 }}>
          <h2 style={{ margin: 0 }}>{title}</h2>
          {showCloseButton && <button ref={closeButton} type="button" className={`btn ${closeButtonClassName}`} onClick={onClose} autoFocus>{closeLabel}</button>}
        </div>}
        {children}
    </dialog>
  );
}

export const Modal = ModalShell;

/** Liga/desliga no padrão do sistema (substitui o checkbox nativo). */
export function Switch({ label, checked, onChange, disabled, help, title, describedBy, className = '' }: {
  label: React.ReactNode; checked: boolean; onChange: (checked: boolean) => void; disabled?: boolean; help?: string; title?: string; describedBy?: string; className?: string;
}) {
  return <span className={`switch-field ${className}`} title={title}>
    <label className={switchStyles.switchRow}>
      <input type="checkbox" role="switch" className={`switch ${switchStyles.toggle}`} checked={checked} disabled={disabled}
        aria-describedby={describedBy} onChange={(e) => onChange(e.target.checked)} />
      <span>{label}</span>
    </label>
    {help && <FieldHelp text={help} />}
  </span>;
}
