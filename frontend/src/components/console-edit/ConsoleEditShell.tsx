'use client';
import { BusyButton } from '@/components/busy/Busy';
import { Fragment, useId, type CSSProperties, type ReactNode } from 'react';
import { Check, CircleCheck, Gamepad2, Info, LockKeyhole, Save, Tag, type LucideIcon } from 'lucide-react';
import { Field } from '@/components/ui';
import { PLATFORM_SHORT } from '@/lib/format';
import './console-edit.css';

/**
 * Apresentação compartilhada da tela "Editar/Cadastrar console" (MEL-0130).
 * Somente visual: nenhuma regra de negócio, permissão ou chamada de API vive aqui.
 */

export type ConsoleMenuItem = {
  key: string; title: string; /** Texto visível, se mais curto que o título (o título vira nome acessível). */ label?: string; icon: LucideIcon; group: string;
  done?: boolean; warning?: boolean; danger?: boolean; disabled?: boolean; hint?: string;
};

/** Ilustração original do console (PS5 branco/preto + DualSense); sem arquivo de imagem nem material de terceiros. */
function ConsoleArt({ platform }: { platform: string }) {
  const ps5 = platform === 'PS5';
  const id = useId();
  return <svg className="ce-art" viewBox="0 0 170 130" aria-hidden focusable="false">
    <defs>
      <linearGradient id={`${id}-w`} x1="0" x2="1"><stop offset="0" stopColor="#ffffff" /><stop offset=".6" stopColor="#e9e6f2" /><stop offset="1" stopColor="#bdb6d1" /></linearGradient>
      <linearGradient id={`${id}-k`} x1="0" x2="0" y1="0" y2="1"><stop offset="0" stopColor="#2b2542" /><stop offset="1" stopColor="#0d0a1a" /></linearGradient>
      <linearGradient id={`${id}-g`} x1="0" x2="0" y1="0" y2="1"><stop offset="0" stopColor="#7c5cff" stopOpacity="0" /><stop offset=".5" stopColor="#8fa8ff" /><stop offset="1" stopColor="#7c5cff" stopOpacity="0" /></linearGradient>
    </defs>
    <ellipse cx="68" cy="124" rx="52" ry="5" fill="#000" opacity=".45" />
    {ps5 ? <>
      <path d="M38 118c-8-2-10-10-10-20V30c0-12 4-22 14-26 4-2 10 2 12 8l3 14v82c0 8-4 12-10 12z" fill={`url(#${id}-w)`} />
      <path d="M98 118c8-2 10-10 10-20V30c0-12-4-22-14-26-4-2-10 2-12 8l-3 14v82c0 8 4 12 10 12z" fill={`url(#${id}-w)`} />
      <path d="M57 14h22c3 0 5 2 5 5v92c0 3-2 5-5 5H57c-3 0-5-2-5-5V19c0-3 2-5 5-5z" fill={`url(#${id}-k)`} />
      <rect x="66" y="20" width="3" height="84" rx="1.5" fill={`url(#${id}-g)`} opacity=".8" />
      <ellipse cx="68" cy="119" rx="34" ry="4" fill="#d8d3e6" />
    </> : <>
      <rect x="34" y="16" width="68" height="100" rx="10" fill={`url(#${id}-k)`} />
      <rect x="40" y="24" width="56" height="6" rx="3" fill="#3a3158" />
    </>}
    {/* controle (DualSense) */}
    <path d="M100 86c4-12 17-15 24-11h8c7-4 20-1 24 11 5 14 3 32-8 32-8 0-9-11-17-15h-6c-8 4-9 15-17 15-11 0-12-18-8-32z" fill={`url(#${id}-w)`} stroke="#cfc8e0" strokeWidth=".6" />
    <path d="M118 76c5 6 15 6 20 0v14c-5 5-15 5-20 0z" fill={`url(#${id}-k)`} />
    <path d="M118 78c6 5 14 5 20 0" fill="none" stroke="#6fa0ff" strokeWidth="1.6" strokeLinecap="round" />
    <rect x="125" y="88" width="6" height="3" rx="1.5" fill="#cfc8e0" />
    <circle cx="116" cy="98" r="4.2" fill="#1a1530" /><circle cx="140" cy="98" r="4.2" fill="#1a1530" />
    <path d="M108 86v6M105 89h6" stroke="#2a2342" strokeWidth="1.6" strokeLinecap="round" />
    <circle cx="150" cy="86" r="1.4" fill="#2a2342" /><circle cx="154" cy="90" r="1.4" fill="#2a2342" /><circle cx="150" cy="94" r="1.4" fill="#2a2342" /><circle cx="146" cy="90" r="1.4" fill="#2a2342" />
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
      {items.filter((item) => item.group === group).map(({ key, title, label, icon: Icon, done, warning, danger, disabled }) => {
        const current = key === active;
        return <button key={key} type="button" disabled={disabled} aria-label={label && label !== title ? title : undefined} aria-current={current ? 'step' : undefined}
          className={['ce-item', danger ? 'danger' : '', done && !current ? 'done' : ''].filter(Boolean).join(' ')} onClick={() => onSelect(key)}>
          <Icon size={19} aria-hidden />
          <span className="ce-item-title">{label ?? title}</span>
          {disabled ? <LockKeyhole size={15} aria-label={lockedLabel} className="ce-lock" />
            : warning && !danger ? <span className="ce-check ce-check-warning" aria-label="Há jogos sem reconhecimento"><Check size={13} aria-hidden /></span>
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
export function ConsoleDataFields({ value, onChange, platforms, platformLabel, platformFieldLabel = 'Tipo de console', platformHint, platformHelp, locked = false, extra, ownerWizard = false }: {
  value: ConsoleDataValue; onChange: (next: ConsoleDataValue) => void;
  /** Sem lista, o tipo aparece somente leitura (proprietário). */
  platforms?: string[]; platformLabel?: string; platformFieldLabel?: string; platformHint?: string; platformHelp?: string; locked?: boolean; extra?: ReactNode;
  /** Cadastro do proprietário (card 504): sem Modelo e Série nesta tela e com ajuda em cada campo. */
  ownerWizard?: boolean;
}) {
  const set = (key: keyof ConsoleDataValue, text: string) => onChange({ ...value, [key]: text });
  const help = (text: string) => ownerWizard ? text : undefined;
  return <fieldset className="ce-fields" disabled={locked}>
    <section className="ce-box" style={{ '--i': 0 } as CSSProperties}>
      <h4><Info size={18} aria-hidden /> Identificação</h4>
      <div className="ce-grid ce-grid-ident">
        {extra}
        <Field label="Nome" required help={help('Apelido do console, para você reconhecê-lo na lista.')}><input maxLength={60} minLength={2} value={value.name} placeholder="Ex.: PS5 da sala 1" onChange={(e) => set('name', e.target.value)} /></Field>
        <Field label={platformFieldLabel} required={!!platforms} hint={platformHint} help={platformHelp ?? help('Modelo de videogame deste cadastro.')}>
          {platforms
            ? <select value={value.platform_code} onChange={(e) => set('platform_code', e.target.value)}>{platforms.map((code) => <option key={code} value={code}>{PLATFORM_SHORT[code] ?? code}</option>)}</select>
            : <input readOnly value={platformLabel ?? value.platform_code} aria-readonly="true" />}
        </Field>
        {!ownerWizard && <><Field label="Modelo"><input maxLength={120} value={value.model} placeholder="Ex.: CFI-1214A" onChange={(e) => set('model', e.target.value)} /></Field>
        <Field label="Série / identificador"><input maxLength={120} value={value.serial_number} placeholder="Ex.: S01-123456" onChange={(e) => set('serial_number', e.target.value)} /></Field></>}
      </div>
    </section>
    <section className="ce-box" style={{ '--i': 1 } as CSSProperties}>
      <h4><Tag size={18} aria-hidden /> Informações operacionais</h4>
      <div className="ce-grid ce-grid-ops">
        <Field label="Localização operacional" help={help('Onde o console fica ligado, por exemplo o cômodo.')}><input maxLength={120} value={value.location} placeholder="Ex.: Sala de jogos" onChange={(e) => set('location', e.target.value)} /></Field>
        <Field label="Descrição / observações" help={help('Informações úteis para a equipe sobre este console.')}><textarea rows={3} maxLength={500} value={value.description} placeholder="Ex.: PS5 da sala, uso exclusivo da locadora…" onChange={(e) => set('description', e.target.value)} /></Field>
      </div>
    </section>
  </fieldset>;
}

/** Rodapé fixo: estado das alterações + Cancelar / Salvar. */
export function ConsoleFormFooter({ dirty, busy, canSave, onCancel, onSave, saveLabel = 'Salvar alterações', saveType = 'button' }: {
  dirty: boolean; busy?: boolean; canSave?: boolean; onCancel: () => void; onSave?: () => void; saveLabel?: string; saveType?: 'button' | 'submit';
}) {
  const id = useId();
  // aria-disabled (e não disabled): o botão continua alcançável por teclado/leitor de tela, que ouvem o motivo em #id.
  const cancelOff = Boolean(busy) || !dirty;
  const saveOff = Boolean(busy) || !dirty || canSave === false;
  return <footer className="ce-footer">
    <p id={id} className={`ce-pending${dirty ? ' dirty' : ''}`} role="status">
      {dirty ? <Info size={18} aria-hidden /> : <CircleCheck size={18} aria-hidden />}{dirty ? 'Há alterações não salvas' : 'Nenhuma alteração pendente'}
    </p>
    <div className="ce-footer-actions">
      <button type="button" className="btn" aria-disabled={cancelOff || undefined} aria-describedby={id}
        onClick={() => { if (!cancelOff) onCancel(); }}>Cancelar</button>
      <BusyButton type={saveType} className="btn primary" busy={Boolean(busy)} busyLabel="Salvando…" aria-describedby={id} aria-disabled={saveOff || undefined}
        onClick={(event) => { if (saveOff) event.preventDefault(); else if (saveType === 'button') onSave?.(); }}>
        <Save size={17} aria-hidden />{saveLabel}</BusyButton>
    </div>
  </footer>;
}

export { Gamepad2 as ConsoleIcon };
