'use client';
import { useState } from 'react';
import { BusyButton } from '@/components/busy/Busy';
import { Alert, BlockError, Field, Modal, Switch } from '@/components/ui';
import { patch, post } from '@/lib/api';
import { useApi } from '@/lib/hooks';
import type { Me } from '@/lib/types';
import AdminHeader from './AdminHeader';
import { DataTable, DropdownActions, need, useAction } from './common';

export type Reason = { id: string; title: string; text: string; active: boolean; position: number };
export type RejectionReasonScopeId = 'streamer_application';
export type RejectionReasonScope = {
  id: RejectionReasonScopeId;
  label: string;
  endpoint: string;
  usageHint: string;
  textLabel: string;
  warning: string;
  activeSwitchLabel: string;
};

export const REASONS = '/admin/streamers/rejection-reasons';
export const REJECTION_REASONS_PATH = '/admin/motivos-recusa';
export const REJECTION_REASON_WARNING = 'O texto vai ao candidato; não cite terceiros, suspeitas, antifraude nem características pessoais.';

/** Card 606: catálogo preparado para outros usos de recusa no futuro; hoje apenas candidaturas de streamer está ativo. */
export const REJECTION_REASON_SCOPES: readonly RejectionReasonScope[] = [
  {
    id: 'streamer_application',
    label: 'Candidaturas de streamer',
    endpoint: REASONS,
    usageHint: 'Usados na janela Recusar em Financeiro → Streamers → Candidaturas.',
    textLabel: 'Texto ao candidato',
    warning: REJECTION_REASON_WARNING,
    activeSwitchLabel: 'Ativo (aparece na janela Recusar)',
  },
];

/** Mesma permissão da tela atual (Streamers / API /admin/streamers/rejection-reasons): admin com Financeiro ou superadmin. */
export function canManageRejectionReasons(me: Pick<Me, 'roles' | 'permission_overrides'> | null | undefined): boolean {
  if (!me) return false;
  const overrides = me.permission_overrides ?? {};
  const isSuper = me.roles.includes('superadmin');
  const isAdmin = isSuper || me.roles.includes('admin');
  if (!isAdmin || overrides['level:admin'] === false) return false;
  return isSuper || overrides['menu:financeiro'] !== false;
}

function ReasonModal({ scope, reason, onDone, onClose }: {
  scope: RejectionReasonScope; reason: Reason | null; onDone: () => void; onClose: () => void;
}) {
  const [title, setTitle] = useState(reason?.title ?? '');
  const [text, setText] = useState(reason?.text ?? '');
  const [position, setPosition] = useState(reason ? String(reason.position) : '');
  const [active, setActive] = useState(reason?.active ?? true);
  const { run, msg, busy } = useAction();
  const save = () => run(async () => {
    need(title.trim().length >= 2, 'Informe o título (ao menos 2 caracteres).');
    need(text.trim().length >= 10, 'Informe o texto ao candidato (ao menos 10 caracteres).');
    const body = { title: title.trim(), text: text.trim(), active, ...(position && { position: Number(position) }) };
    if (reason) await patch(`${scope.endpoint}/${reason.id}`, body); else await post(scope.endpoint, body);
    onDone();
  });
  return <Modal compact title={reason ? 'Editar motivo de recusa' : 'Novo motivo de recusa'} onClose={onClose}>
    <form className="stack" noValidate onSubmit={(e) => { e.preventDefault(); void save(); }}>
      {msg}
      <Alert inline kind="warn">{scope.warning}</Alert>
      <Field label="Título (só a equipe vê)" required><input maxLength={80} value={title} onChange={(e) => setTitle(e.target.value)} /></Field>
      <Field label={scope.textLabel} required><textarea rows={4} maxLength={500} value={text} onChange={(e) => setText(e.target.value)} /></Field>
      <Field label="Ordem na lista"><input inputMode="numeric" maxLength={4} placeholder="No fim" value={position} onChange={(e) => setPosition(e.target.value.replace(/\D/g, ''))} /></Field>
      <Switch label={scope.activeSwitchLabel} checked={active} onChange={setActive} />
      <BusyButton type="submit" className="btn primary" busy={busy} busyLabel="Salvando…" disabled={busy}>Salvar motivo</BusyButton>
    </form>
  </Modal>;
}

/** Card 606 (reaproveita Card 601): motivos prontos de recusa no grupo Sistema. Não se apaga: desativa. */
export default function RejectionReasons({ initialScope = 'streamer_application' }: { initialScope?: RejectionReasonScopeId } = {}) {
  const [scopeId, setScopeId] = useState<RejectionReasonScopeId>(initialScope);
  const scope = REJECTION_REASON_SCOPES.find((item) => item.id === scopeId) ?? REJECTION_REASON_SCOPES[0];
  const list = useApi<Reason[]>(scope.endpoint);
  const [form, setForm] = useState<{ editing: Reason | null } | null>(null);
  const { run, msg } = useAction();
  const toggle = (r: Reason) => run(async () => { await patch(`${scope.endpoint}/${r.id}`, { active: !r.active }); await list.reload(); }, r.active ? 'Motivo desativado.' : 'Motivo reativado.');
  return <div className="stack">
    <AdminHeader
      eyebrow="Sistema"
      title="Motivos de recusa"
      subtitle="Textos prontos usados pela equipe ao recusar solicitações. Motivos não são apagados: desative quando não quiser mais exibir."
    />
    {REJECTION_REASON_SCOPES.length > 1 && <div className="tabs" role="group" aria-label="Uso dos motivos de recusa">
      {REJECTION_REASON_SCOPES.map((item) => (
        <button key={item.id} type="button" className={scope.id === item.id ? 'on' : ''} aria-pressed={scope.id === item.id} onClick={() => setScopeId(item.id)}>
          {item.label}
        </button>
      ))}
    </div>}
    <section className="card stack" aria-label="Motivos de recusa">
      <div className="spread">
        <div>
          <h2 style={{ margin: 0 }}>{scope.label}</h2>
          <p className="small muted" style={{ margin: '4px 0 0' }}>{scope.usageHint}</p>
        </div>
        <span className="pill">Uso atual</span>
      </div>
      {msg}
      <Alert inline kind="warn">{scope.warning}</Alert>
      <div><button type="button" className="btn primary" onClick={() => setForm({ editing: null })}>Novo motivo</button></div>
      {list.error && <BlockError what="os motivos" error={list.error} onRetry={() => void list.reload()} />}
      <DataTable mobileCards="tablet" limit={10} rows={list.data} empty="Nenhum motivo cadastrado." cols={[
        ['Ordem', (r) => r.position],
        ['Título', (r) => <strong>{r.title}</strong>],
        [scope.textLabel, (r) => r.text],
        ['Ativo', (r) => (r.active ? 'Sim' : 'Não')],
        ['', (r) => <DropdownActions label={`Ações de ${r.title}`} actions={[
          { id: 'edit', label: 'Editar', execute: () => setForm({ editing: r }) },
          { id: 'toggle', label: r.active ? 'Desativar' : 'Reativar', execute: () => { void toggle(r); } },
        ]} />],
      ]} />
      {form && <ReasonModal scope={scope} reason={form.editing} onClose={() => setForm(null)} onDone={() => { setForm(null); void list.reload(); }} />}
    </section>
  </div>;
}
