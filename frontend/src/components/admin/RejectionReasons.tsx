'use client';
import { useState } from 'react';
import { BusyButton } from '@/components/busy/Busy';
import { Alert, BlockError, Field, Modal, Switch } from '@/components/ui';
import { patch, post } from '@/lib/api';
import { useApi } from '@/lib/hooks';
import { DataTable, DropdownActions, need, useAction } from './common';

export type Reason = { id: string; title: string; text: string; active: boolean; position: number };
export const REASONS = '/admin/streamers/rejection-reasons';
const WARNING = 'O texto vai ao candidato; não cite terceiros, suspeitas, antifraude nem características pessoais.';

function ReasonModal({ reason, onDone, onClose }: { reason: Reason | null; onDone: () => void; onClose: () => void }) {
  const [title, setTitle] = useState(reason?.title ?? '');
  const [text, setText] = useState(reason?.text ?? '');
  const [position, setPosition] = useState(reason ? String(reason.position) : '');
  const [active, setActive] = useState(reason?.active ?? true);
  const { run, msg, busy } = useAction();
  const save = () => run(async () => {
    need(title.trim().length >= 2, 'Informe o título (ao menos 2 caracteres).');
    need(text.trim().length >= 10, 'Informe o texto ao candidato (ao menos 10 caracteres).');
    const body = { title: title.trim(), text: text.trim(), active, ...(position && { position: Number(position) }) };
    if (reason) await patch(`${REASONS}/${reason.id}`, body); else await post(REASONS, body);
    onDone();
  });
  return <Modal compact title={reason ? 'Editar motivo de recusa' : 'Novo motivo de recusa'} onClose={onClose}>
    <form className="stack" noValidate onSubmit={(e) => { e.preventDefault(); void save(); }}>
      {msg}
      <Alert inline kind="warn">{WARNING}</Alert>
      <Field label="Título (só a equipe vê)" required><input maxLength={80} value={title} onChange={(e) => setTitle(e.target.value)} /></Field>
      <Field label="Texto ao candidato" required><textarea rows={4} maxLength={500} value={text} onChange={(e) => setText(e.target.value)} /></Field>
      <Field label="Ordem na lista"><input inputMode="numeric" maxLength={4} placeholder="No fim" value={position} onChange={(e) => setPosition(e.target.value.replace(/\D/g, ''))} /></Field>
      <Switch label="Ativo (aparece na janela Recusar)" checked={active} onChange={setActive} />
      <BusyButton type="submit" className="btn primary" busy={busy} busyLabel="Salvando…" disabled={busy}>Salvar motivo</BusyButton>
    </form>
  </Modal>;
}

/** Card 601: motivos prontos de recusa de candidatura. Não se apaga: desativa. */
export default function RejectionReasons() {
  const list = useApi<Reason[]>(REASONS);
  const [form, setForm] = useState<{ editing: Reason | null } | null>(null);
  const { run, msg } = useAction();
  const toggle = (r: Reason) => run(async () => { await patch(`${REASONS}/${r.id}`, { active: !r.active }); await list.reload(); }, r.active ? 'Motivo desativado.' : 'Motivo reativado.');
  return <section className="card stack" aria-label="Motivos de recusa"><h2>Motivos de recusa</h2>
    {msg}
    <Alert inline kind="warn">{WARNING}</Alert>
    <div><button type="button" className="btn primary" onClick={() => setForm({ editing: null })}>Novo motivo</button></div>
    {list.error && <BlockError what="os motivos" error={list.error} onRetry={() => void list.reload()} />}
    <DataTable mobileCards="tablet" limit={10} rows={list.data} empty="Nenhum motivo cadastrado." cols={[
      ['Ordem', (r) => r.position],
      ['Título', (r) => <strong>{r.title}</strong>],
      ['Texto ao candidato', (r) => r.text],
      ['Ativo', (r) => (r.active ? 'Sim' : 'Não')],
      ['', (r) => <DropdownActions label={`Ações de ${r.title}`} actions={[
        { id: 'edit', label: 'Editar', execute: () => setForm({ editing: r }) },
        { id: 'toggle', label: r.active ? 'Desativar' : 'Reativar', execute: () => { void toggle(r); } },
      ]} />],
    ]} />
    {form && <ReasonModal reason={form.editing} onClose={() => setForm(null)} onDone={() => { setForm(null); void list.reload(); }} />}
  </section>;
}
