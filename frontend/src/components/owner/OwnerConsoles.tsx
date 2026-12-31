'use client';

import { useEffect, useState } from 'react';
import { Plus } from 'lucide-react';
import { ErrorBox, Modal, StatusPill } from '@/components/ui';
import { BusyOverlay } from '@/components/busy/Busy';
import { del } from '@/lib/api';
import { deleteConsoleThenAccounts, unusedPsnAccounts } from '@/lib/psnRemoval';
import ConsoleDeleteDialog from './ConsoleDeleteDialog';
import { toast } from '@/components/Toaster';
import { OwnerConsoleHistory } from '@/components/OwnerReviewPanel';
import { DataTable, DropdownActions, useAction, useDelete } from '@/components/admin/common';
import OwnerRegistration, { RegistrationSummary } from './OwnerRegistration';
import { PayoutModal, usePayoutSetup } from './PayoutGate';
import { ConnectionPendingNotice, type ConnectionSettings } from './OwnerConnection';
import { useApi } from '@/lib/hooks';
import { readRegistrationDrafts, type RegistrationDraft, type RegistrationDrafts } from './registrationDraft';
import type { OwnerConsole, PsnAccount } from './shared';

const LABELS = { published: 'Publicado', draft: 'Em rascunho', submitted: 'Aguardando aprovação', inactive: 'Inativo', rejected: 'Reprovado' };
function registrationStatus(console: OwnerConsole): keyof typeof LABELS {
  if (console.review_status === 'rejected') return 'rejected';
  if (console.review_status === 'submitted') return 'submitted';
  if (console.is_published) return 'published';
  return console.approved_at || console.status === 'disabled' ? 'inactive' : 'draft';
}

/** Aviso da lista: a diferença depende da configuração em uso, que a lista de consoles não traz. */
function ListPendingNotice({ item, onGoToTest }: { item: OwnerConsole; onGoToTest?: () => void }) {
  const approved = item.review_status === 'approved';
  const settings = useApi<{ current: ConnectionSettings | null }>(approved ? `/owner/consoles/${item.id}/connection-settings` : null);
  return <ConnectionPendingNotice
    consoleName={`${item.name} (${item.code})`}
    pending={item.pending!.connection as ConnectionSettings}
    current={approved ? settings.data?.current : undefined}
    reviewStatus={item.review_status}
    onGoToTest={onGoToTest}
  />;
}

export default function OwnerConsoles({ consoles, accounts, reload, reloadAccounts, ownerId, onSupport, readOnly = false }: {
  consoles: OwnerConsole[] | null; accounts: PsnAccount[] | null; reload: () => Promise<void>; reloadAccounts: () => Promise<void>;
  ownerId: string; onSupport: () => void; readOnly?: boolean;
}) {
  const storageKey = `lp-owner-registration:${ownerId}`;
  const [drafts, setDrafts] = useState<RegistrationDrafts>(() => readRegistrationDrafts(storageKey));
  const [open, setOpen] = useState<{ id: string; step?: number }>();
  const [view, setView] = useState<OwnerConsole>();
  const [reason, setReason] = useState<OwnerConsole>();
  const [discard, setDiscard] = useState<string>();
  const { run, msg } = useAction();
  const deletion = useDelete();
  const [removing, setRemoving] = useState<OwnerConsole>();
  const [deleting, setDeleting] = useState(false);
  // Card 676: sem recebimento configurado, a janela abre ao entrar e console novo fica bloqueado.
  const payout = usePayoutSetup(!readOnly);
  const [payoutSeen, setPayoutSeen] = useState(false);
  const blocked = !readOnly && !payout.ready;
  const blockedBy = blocked && !payout.loading && !payout.error ? 'owner-payout-hint' : undefined;
  useEffect(() => { setDrafts(readRegistrationDrafts(storageKey)); }, [storageKey]);

  function write(next: RegistrationDrafts) {
    try {
      window.localStorage.setItem(storageKey, JSON.stringify(next));
      setDrafts(next);
      return true;
    } catch {
      toast('error', 'Não foi possível salvar o rascunho neste navegador.');
      return false;
    }
  }
  function save(id: string, draft: RegistrationDraft, migrateFrom?: string) {
    const next = { ...readRegistrationDrafts(storageKey), [id]: draft };
    if (migrateFrom && migrateFrom !== id) delete next[migrateFrom];
    return write(next);
  }
  function removeDraft(id: string) {
    const next = readRegistrationDrafts(storageKey);
    delete next[id];
    return write(next);
  }

  const unused = readOnly ? [] : unusedPsnAccounts(consoles, accounts);
  const removePsn = (account: PsnAccount) => void deletion.remove(`/owner/psn-accounts/${account.id}`, `Excluir a conta PSN ${account.label}?`,
    (request) => run(async () => { await request(); await reloadAccounts(); await reload(); }, 'Conta PSN excluída.'),
    'O login Sony guardado no agente também é apagado.');
  function removeConsole(item: OwnerConsole, reason: string, withAccounts: PsnAccount[]) {
    setRemoving(undefined);
    setDeleting(true);
    void run(async () => {
      try {
        await deleteConsoleThenAccounts(
          async () => { await del(`/owner/consoles/${item.id}`, { reason }); removeDraft(item.id); },
          (account) => del(`/owner/psn-accounts/${account.id}`, { reason }), withAccounts);
      } finally {
        setDeleting(false);
        await Promise.all([reload(), reloadAccounts()]);
      }
    }, withAccounts.length ? 'Console e conta PSN excluídos.' : 'Console excluído.');
  }

  if (open && !readOnly) return <OwnerRegistration
    key={open.id} initial={consoles?.find((item) => item.id === open.id)} records={consoles} accounts={accounts}
    draft={drafts[open.id]} draftKey={open.id} startAt={open.step} reload={reload} reloadAccounts={reloadAccounts}
    onSave={save} onClose={() => { setOpen(undefined); void reload(); }} onSupport={onSupport} />;

  // Rascunhos ficam no navegador de quem os criou: na visão da equipe não há o que mostrar.
  const localDrafts = readOnly ? [] : Object.entries(drafts).filter(([key]) => key.startsWith('draft-'));
  const viewConsole = view && (consoles?.find((item) => item.id === view.id) ?? view);
  const reasonConsole = reason && (consoles?.find((item) => item.id === reason.id) ?? reason);
  return <section className="card stack owner-registration-grid" aria-labelledby="owner-registrations-title">
    <div className="spread">
      <h2 id="owner-registrations-title">Meus cadastros</h2>
      {!readOnly && <div className="row">
        {blockedBy && <span id={blockedBy} className="small muted" role="status">{payout.hint}</span>}
        <button className="btn primary" disabled={blocked} aria-describedby={blockedBy}
          onClick={() => setOpen({ id: `draft-${crypto.randomUUID()}` })}><Plus size={17} aria-hidden /> Novo cadastro</button>
      </div>}
    </div>
    {!readOnly && payout.error && <ErrorBox error={payout.error} onRetry={payout.reload} />}
    {blockedBy && !payoutSeen && <PayoutModal missing={payout.missing} onClose={() => setPayoutSeen(true)}
      onAccept={() => { setPayoutSeen(true); window.location.hash = 'recebimento'; }} />}
    {msg}{deletion.dialog}
    <BusyOverlay active={deleting} level={2} title="Exclusão" message="Excluindo…" />
    {removing && <ConsoleDeleteDialog console={removing} consoles={consoles ?? []} accounts={accounts ?? []}
      onClose={() => setRemoving(undefined)} onConfirm={(reason, withAccounts) => removeConsole(removing, reason, withAccounts)} />}
    {consoles?.filter((item) => item.pending?.connection).map((item) => (
      <ListPendingNotice key={`pending-${item.id}`} item={item}
        onGoToTest={readOnly ? undefined : () => setOpen({ id: item.id, step: 8 })} />
    ))}
    {localDrafts.map(([key, draft]) => {
      const unsaved = draft.fields.console as { name?: string; code?: string; platform_code?: string } | undefined;
      return <div className="spread owner-local-draft" key={key}>
      <div><strong>{unsaved?.name || 'Novo console'}</strong><div className="small muted">{[unsaved?.code, unsaved?.platform_code].filter(Boolean).join(' · ') || 'Rascunho neste navegador'}</div></div>
      <div className="row"><StatusPill status="draft" map={LABELS} />
        <button className="btn sm" disabled={blocked} aria-describedby={blockedBy} onClick={() => setOpen({ id: key })}>Continuar cadastro</button>
        <button className="btn sm danger" onClick={() => setDiscard(key)}>Excluir</button></div>
    </div>; })}
    <DataTable rows={consoles} empty={localDrafts.length ? 'Nenhum outro console cadastrado.' : 'Nenhum console cadastrado.'} cols={[
      ['Console', (item) => <span><strong>{item.name}</strong><br /><small className="muted">{item.code}</small></span>],
      ['Plataforma', (item) => item.platform_code],
      ['Status', (item) => <StatusPill status={registrationStatus(item)} map={LABELS} />],
      ['Ações', (item) => <div className="row owner-console-actions"><DropdownActions label={`Ações de ${item.name}`} actions={[
        { id: 'view', label: 'Ver', execute: () => setView(item) },
        ...(!readOnly && item.review_status !== 'submitted' ? [{ id: 'edit', label: 'Editar', execute: () => setOpen({ id: item.id, step: 0 }) }] : []),
        ...(!readOnly && registrationStatus(item) !== 'published' ? [{ id: 'continue', label: 'Continuar cadastro', execute: () => setOpen({ id: item.id }) }] : []),
        ...(item.review_status === 'rejected' ? [{ id: 'reason', label: 'Ver motivo', execute: () => setReason(item) }] : []),
        ...unused.map((account) => ({ id: `psn-${account.id}`, label: `Excluir conta PSN ${account.label}`, danger: true, execute: () => removePsn(account) })),
      ]} />
        {!readOnly && <button type="button" className="btn sm danger" aria-label={`Excluir o console ${item.name}`} onClick={() => setRemoving(item)}>Excluir</button>}
      </div>],
    ]} />
    {/* Sem console não há menu "•••": a conta que sobrou continua excluível aqui. */}
    {consoles && !consoles.length && unused.map((account) => <div className="spread" key={account.id}>
      <span>Conta PSN <b>{account.label}</b> sem console.</span>
      <button type="button" className="btn sm danger" onClick={() => removePsn(account)}>Excluir conta PSN</button>
    </div>)}
    {viewConsole && <Modal title={viewConsole.name} onClose={() => setView(undefined)} allowEscape>
      <div className="stack"><div><StatusPill status={registrationStatus(viewConsole)} map={LABELS} /></div>
        <RegistrationSummary console={viewConsole} accounts={accounts} />
        <OwnerConsoleHistory consoleId={viewConsole.id} />
        {!readOnly && viewConsole.is_published && <div><button className="btn" onClick={() => { setView(undefined); setOpen({ id: viewConsole.id, step: 7 }); }}>Ver testes e publicação</button></div>}
      </div>
    </Modal>}
    {reasonConsole && <Modal title="Motivo da reprovação" onClose={() => setReason(undefined)} allowEscape>
      <p style={{ whiteSpace: 'pre-wrap' }}>{reasonConsole.review_notes || 'A equipe não registrou observações.'}</p>
      {!readOnly && <button className="btn primary" onClick={() => { setOpen({ id: reasonConsole.id, step: 0 }); setReason(undefined); }}>Corrigir cadastro</button>}
    </Modal>}
    {discard && <Modal title="Excluir o rascunho?" onClose={() => setDiscard(undefined)} allowEscape>
      <p>Os dados preenchidos neste navegador serão apagados.</p>
      <button className="btn danger" onClick={() => { if (removeDraft(discard)) setDiscard(undefined); }}>Excluir rascunho</button>
    </Modal>}
  </section>;
}
