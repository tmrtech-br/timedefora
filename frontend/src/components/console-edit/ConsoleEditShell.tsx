'use client';
import { Fragment, useId, type CSSProperties, type ReactNode } from 'react';
import { Check, CircleCheck, Gamepad2, Info, LockKeyhole, Save, Tag, type LucideIcon } from 'lucide-react';
import { Field } from '@/components/ui';
import './console-edit.css';

/**
 * Apresentação compartilhada da tela "Editar/Cadastrar console" (MEL-0130).
 * Somente visual: nenhuma regra de negócio, permissão ou chamada de API vive aqui.
 */

export type ConsoleMenuItem = {
  key: string; title: string; /** Texto visível, se mais curto que o título (o título vira nome acessível). */ label?: string; icon: LucideIcon; group: string;
  done?: boolean; danger?: boolean; disabled?: boolean; hint?: string;
};

/** Ilustração do console (sem depender de arquivo de imagem). */
function ConsoleArt({ platform }: { platform: string }) {
  const ps = platform.startsWith('PS');
  return <svg className="ce-art" viewBox="0 0 150 130" aria-hidden focusable="false">
    <defs>
      <linearGradient id="ce-body" x1="0" x2="1"><stop offset="0" stopColor="#f4f1fb" /><stop offset="1" stopColor="#c9c2dd" /></linearGradient>
      <linearGradient id="ce-glow" x1="0" x2="1"><stop offset="0" stopColor="#8d5bff" stopOpacity=".0" /><stop offset=".5" stopColor="#a66bff" stopOpacity=".7" /><stop offset="1" stopColor="#8d5bff" stopOpacity="0" /></linearGradient>
    </defs>
    <ellipse cx="75" cy="122" rx="62" ry="6" fill="#000" opacity=".4" />
    {ps ? <>
      <path d="M44 8c8 0 12 6 12 14v82c0 8-6 14-14 14s-14-6-14-14V24c0-9 7-16 16-16z" fill="url(#ce-body)" />
      <path d="M62 14c6 0 10 5 10 12v76c0 7-4 12-10 12" fill="#ebe7f6" />
      <rect x="44" y="18" width="4" height="92" rx="2" fill="url(#ce-glow)" />
    </> : <rect x="26" y="22" width="60" height="90" rx="10" fill="url(#ce-body)" />}
    <path d="M92 86c0-10 8-16 18-16s14 8 18 8 6-4 10-4c8 0 10 12 6 22-3 8-8 12-14 12s-8-6-14-6-8 6-14 6c-8 0-14-8-14-22z" fill="#f6f4fc" />
    <circle cx="106" cy="86" r="4" fill="#2a2342" /><circle cx="128" cy="86" r="4" fill="#2a2342" />
  </svg>;
}

export function ConsoleHero({ name, subtitle, platform, badges }: { name: string; subtitle: string; platform: string; badges?: ReactNode }) {
  return <section className="ce-hero" aria-label="Resumo do console">
    <ConsoleArt platform={platform} />
    <div className="ce-hero-text">
      <h3>{name}</h3>
      <p>{subtitle}</p>
      {badges && <div className="ce-badges">{badges}</div>}
    </div>
  </section>;
}

export function ConsoleBadge({ tone, icon: Icon, children }: { tone: 'green' | 'purple' | 'amber' | 'red' | 'gray'; icon?: LucideIcon; children: ReactNode }) {
  return <span className={`ce-badge ${tone}`}>{Icon ? <Icon size={15} aria-hidden /> : <i aria-hidden />}{children}</span>;
}

/**
 * Menu em grupos. `vertical` = trilho lateral (desktop); sem `vertical` = abas roláveis (celular/tablet).
 * Os nomes acessíveis dos <nav> seguem os usados pelo cadastro do proprietário.
 */
export function ConsoleSideMenu({ items, active, onSelect, vertical, navRef, lockedLabel = 'Bloqueado' }: {
  items: ConsoleMenuItem[]; active: string; vertical: boolean; onSelect: (key: string) => void;
  navRef?: React.Ref<HTMLElement>; lockedLabel?: string;
}) {
  const groups: string[] = [];
  items.forEach((item) => { if (!groups.includes(item.group)) groups.push(item.group); });
  return <nav ref={navRef} className={`ce-menu ${vertical ? 'ce-menu-rail' : 'ce-menu-tabs'}`}
    aria-label={vertical ? 'Etapas do cadastro' : 'Progresso do cadastro'}>
    {groups.map((group) => <Fragment key={group}>
      <span className="ce-menu-group" role="presentation">{group}</span>
      {items.filter((item) => item.group === group).map(({ key, title, label, icon: Icon, done, danger, disabled }) => {
        const current = key === active;
        return <button key={key} type="button" disabled={disabled} aria-label={label && label !== title ? title : undefined} aria-current={current ? 'step' : undefined}
          className={['ce-item', danger ? 'danger' : '', done && !current ? 'done' : ''].filter(Boolean).join(' ')} onClick={() => onSelect(key)}>
          <Icon size={19} aria-hidden />
          <span className="ce-item-title">{label ?? title}</span>
          {disabled ? <LockKeyhole size={15} aria-label={lockedLabel} className="ce-lock" />
            : done && !danger ? <span className="ce-check" aria-label="Etapa concluída"><Check size={13} aria-hidden /></span> : null}
        </button>;
      })}
    </Fragment>)}
  </nav>;
}

export function ConsoleStepHeading({ icon: Icon, title, subtitle }: { icon: LucideIcon; title: string; subtitle?: string }) {
  return <header className="ce-step-heading">
    <span><Icon size={26} aria-hidden /></span>
    <div><h3>{title}</h3>{subtitle && <p>{subtitle}</p>}</div>
  </header>;
}

/** Layout em duas colunas: menu à esquerda, conteúdo à direita; no celular o menu vira abas. */
export function ConsoleEditLayout({ menu, tabs, children }: { menu: ReactNode; tabs: ReactNode; children: ReactNode }) {
  return <div className="ce-layout">
    {tabs}
    <div className="ce-surface">
      {menu}
      <div className="ce-content owner-wizard-content">{children}</div>
    </div>
  </div>;
}

export type ConsoleDataValue = { platform_code: string; name: string; model: string; serial_number: string; location: string; description: string };

/** Quadros "Identificação" e "Informações operacionais". Os campos e limites são os que já existiam. */
export function ConsoleDataFields({ value, onChange, platforms, platformLabel, platformFieldLabel = 'Tipo de console', locked = false, extra }: {
  value: ConsoleDataValue; onChange: (next: ConsoleDataValue) => void;
  /** Sem lista, o tipo aparece somente leitura (proprietário). */
  platforms?: string[]; platformLabel?: string; platformFieldLabel?: string; locked?: boolean; extra?: ReactNode;
}) {
  const set = (key: keyof ConsoleDataValue, text: string) => onChange({ ...value, [key]: text });
  return <fieldset className="ce-fields" disabled={locked}>
    <section className="ce-box" style={{ '--i': 0 } as CSSProperties}>
      <h4><Info size={18} aria-hidden /> Identificação</h4>
      <div className="ce-grid ce-grid-ident">
        {extra}
        <Field label="Nome" required><input maxLength={60} minLength={2} value={value.name} placeholder="Ex.: PS5 da sala 1" onChange={(e) => set('name', e.target.value)} /></Field>
        <Field label={platformFieldLabel} required>
          {platforms
            ? <select value={value.platform_code} onChange={(e) => set('platform_code', e.target.value)}>{platforms.map((code) => <option key={code}>{code}</option>)}</select>
            : <input readOnly value={platformLabel ?? value.platform_code} aria-readonly="true" />}
        </Field>
        <Field label="Modelo"><input maxLength={120} value={value.model} placeholder="Ex.: CFI-1214A" onChange={(e) => set('model', e.target.value)} /></Field>
        <Field label="Série / identificador"><input maxLength={120} value={value.serial_number} placeholder="Ex.: S01-123456" onChange={(e) => set('serial_number', e.target.value)} /></Field>
      </div>
    </section>
    <section className="ce-box" style={{ '--i': 1 } as CSSProperties}>
      <h4><Tag size={18} aria-hidden /> Informações operacionais</h4>
      <div className="ce-grid ce-grid-ops">
        <Field label="Localização operacional"><input maxLength={120} value={value.location} placeholder="Ex.: Sala de jogos" onChange={(e) => set('location', e.target.value)} /></Field>
        <Field label="Descrição / observações"><textarea rows={3} maxLength={500} value={value.description} placeholder="Ex.: PS5 da sala, uso exclusivo da locadora…" onChange={(e) => set('description', e.target.value)} /></Field>
      </div>
    </section>
  </fieldset>;
}

/** Rodapé fixo: estado das alterações + Cancelar / Salvar. */
export function ConsoleFormFooter({ dirty, busy, canSave, onCancel, onSave, saveLabel = 'Salvar alterações', saveType = 'button' }: {
  dirty: boolean; busy?: boolean; canSave?: boolean; onCancel: () => void; onSave?: () => void; saveLabel?: string; saveType?: 'button' | 'submit';
}) {
  const id = useId();
  return <footer className="ce-footer">
    <p id={id} className={`ce-pending${dirty ? ' dirty' : ''}`} role="status">
      {dirty ? <Info size={18} aria-hidden /> : <CircleCheck size={18} aria-hidden />}{dirty ? 'Há alterações não salvas' : 'Nenhuma alteração pendente'}
    </p>
    <div className="ce-footer-actions">
      <button type="button" className="btn" disabled={busy || !dirty} onClick={onCancel}>Cancelar</button>
      <button type={saveType} className="btn primary" aria-describedby={id} disabled={busy || !dirty || canSave === false} onClick={saveType === 'button' ? onSave : undefined}>
        <Save size={17} aria-hidden />{saveLabel}</button>
    </div>
  </footer>;
}

export { Gamepad2 as ConsoleIcon };
