'use client';
import { useState } from 'react';
import PsnLinkWizard from '@/components/PsnLinkWizard';
import { Field, Modal, StatusPill } from '@/components/ui';
import { post, put } from '@/lib/api';
import { DataTable, DropdownActions, NewRecord, useAction, useConfirm, useDelete } from '@/components/admin/common';
import { ConsolePicker, type OwnerConsole, type PsnAccount } from './shared';
import { useDraftValue } from './registrationDraft';
import { APP_LINK_LABEL } from '@/components/PsAppLinkWizard';
import { useFeatures } from '@/lib/features';
import AgentNotice from './AgentNotice';
import PsnSecondaryAccountNotice from './PsnSecondaryAccountNotice';
import { appLinkBlockReason } from './step2';
import { withUnlinkHint } from '@/lib/psnRemoval';
import { COOLDOWN_LIVE_PROPS, cooldownAnnouncement, cooldownLabel, NOTICE_COOLDOWN_SECONDS, useCooldown } from '@/lib/useCooldown';
import { BusyButton, BusyOverlay } from '@/components/busy/Busy';

const PSN_STATUS: Record<string, string> = { pending: 'Login pendente', linked: 'Conectada', expired: 'Expirada', error: 'Com erro', disabled: 'Desativada' };

function NewPsnAccountForm({ wizard, label, setLabel, psnConsole, setPsnConsole, playStations, busy, onSaveDraft, onSubmit }: {
  wizard: boolean; label: string; setLabel: (value: string) => void; psnConsole: string; setPsnConsole: (value: string) => void;
  playStations: OwnerConsole[]; busy: boolean; onSaveDraft?: () => void; onSubmit: () => void;
}) {
  const remaining = useCooldown(NOTICE_COOLDOWN_SECONDS);
  return <form className="stack" onSubmit={(e) => {
    e.preventDefault();
    if (busy || remaining > 0) return;
    onSubmit();
  }}>
    <Field label="Nome para identificar a conta" help="Um apelido para você reconhecer esta conta PSN na lista."><input required minLength={2} maxLength={80} value={label} onChange={(e) => setLabel(e.target.value)} /></Field>
    {!wizard && <Field label="Console PlayStation" help="Console em que esta conta PSN está logada.">
      <select required value={psnConsole} onChange={(e) => setPsnConsole(e.target.value)}>
        <option value="">Selecione</option>{playStations.map((c) => <option key={c.id} value={c.id}>{c.name} · {c.platform_code}</option>)}</select></Field>}
    <span {...COOLDOWN_LIVE_PROPS}>{cooldownAnnouncement('Cadastrar conta PSN', remaining)}</span>
    <div className="row"><BusyButton shared busy={busy} busyLabel="Cadastrando…" type="submit" className="btn primary" disabled={busy || remaining > 0}>{cooldownLabel('Cadastrar conta PSN', remaining)}</BusyButton>
      {onSaveDraft && <button type="button" className="btn" onClick={onSaveDraft}>Salvar rascunho</button>}</div>
  </form>;
}

/** Contas PSN do proprietário: cadastrar, fazer o login Sony e vincular ao console (a equipe só confere o vínculo). */
export default function OwnerPsn({ consoles, accounts, reloadAccounts, reloadConsoles, selected, setSelected, wizard = false, onSaveDraft }: {
  consoles: OwnerConsole[] | null; accounts: PsnAccount[] | null; reloadAccounts: () => void; reloadConsoles: () => void;
  selected: string; setSelected: (id: string) => void; wizard?: boolean; onSaveDraft?: () => void;
}) {
  const [label, setLabel] = useDraftValue('psnLabel', '');
  const [psnConsole, setPsnConsole] = useState('');
  const [wizardAccountId, setWizardAccountId] = useState<string>();
  const appLinkOn = useFeatures()?.psapp_link_enabled === true;
  const { busy, msg, run } = useAction();
  const deletion = useDelete();
  const [confirm, confirmDialog] = useConfirm();
  const playStations = (consoles ?? []).filter((c) => ['PS4', 'PS5'].includes(c.platform_code));
  const current = consoles?.find((c) => c.id === selected);
  const consoleAccount = current && accounts?.find((a) => a.id === (current.owner_requested_psn_account_id ?? current.psn_account_id));
  const isPs5 = current?.platform_code !== 'PS4';
  const wizardAccount = accounts?.find((a) => a.id === wizardAccountId);
  // Card 504: o cartão do console só libera com alguma conta já vinculada (Sony testada e, no PS5, PlayStation App).
  // Sem agente atribuído, o App não pode ser vinculado ainda, então o que depende dele não trava (card 396).
  const needsApp = appLinkOn && isPs5 && (!current?.agent_state || current.agent_state === 'assigned');
  const consoleLocked = wizard && !current?.approved_at && !(accounts ?? []).some((a) => a.status === 'linked' && a.sony_tested !== false
    && (!needsApp || a.app_link_status === 'active') && (!a.agent_id || !current?.agent_id || a.agent_id === current.agent_id));
  // No cadastro do console, o que está concluído na conta só conta para ele depois de escolhida (console novo começa sem vínculo).
  const thisConsole = wizard && current && ['PS4', 'PS5'].includes(current.platform_code) ? current : undefined;
  const elsewhere = (a: PsnAccount) => !!thisConsole && consoleAccount?.id !== a.id;
  const off = (a: PsnAccount) => a.status === 'disabled';
  const NOT_HERE = 'Não usada aqui';
  const TEAM_DISABLED = 'Esta conta foi desativada pela equipe. Fale com a equipe para reativar.';
  const [connecting, setConnecting] = useState(false);
  const use = (accountId: string) => run(async () => {
    setConnecting(true);
    try { await put(`/owner/consoles/${current!.id}/connection`, { psn_account_id: accountId }); reloadConsoles(); }
    finally { setConnecting(false); }
  }, current!.approved_at ? 'Troca de conta enviada para a validação da equipe.' : 'Conta vinculada ao console.');
  const reactivate = async (a: PsnAccount) => {
    if (!await confirm({ title: `Reativar a conta ${a.label}?`, confirm: 'Reativar',
      message: 'A conta volta a ficar disponível e você precisa fazer o login Sony de novo.' })) return;
    await run(async () => { await post(`/owner/psn-accounts/${a.id}/reactivate`); reloadAccounts(); reloadConsoles(); },
      'Conta reativada. Faça o login Sony para voltar a usá-la.');
  };
  const linkedTo = (accountId: string) => playStations.filter((c) => (c.owner_requested_psn_account_id ?? c.psn_account_id) === accountId).map((c) => c.name).join(', ');

  return <section className="stack" id="psn">
    {msg}{deletion.dialog}{confirmDialog}
    <BusyOverlay active={connecting} level={3} title="Salvando conexão" message="Salvando a conexão do console…" stalledHref={null} stalledMessage="O pedido continua em andamento. Recarregue a página e confira antes de tentar de novo." />
    <div className="card stack">
      <div className="spread"><h2 style={{ margin: 0 }}>Contas PSN</h2>
        <NewRecord title="Nova conta PSN" primary intro={(accept, cancel) => <PsnSecondaryAccountNotice onAccept={accept} onClose={cancel} />}>{(close) => <NewPsnAccountForm
          wizard={wizard} label={label} setLabel={setLabel} psnConsole={psnConsole} setPsnConsole={setPsnConsole}
          playStations={playStations} busy={busy} onSaveDraft={onSaveDraft} onSubmit={() => {
            void run(async () => {
              const consoleId = wizard ? selected : psnConsole;
              const created = await post<{ id: string }>('/owner/psn-accounts', { console_id: consoleId || null, label: label.trim() });
              if (!wizard) setSelected(consoleId);
              setLabel(''); setPsnConsole(''); reloadAccounts(); reloadConsoles(); close();
              setWizardAccountId(created.id);   // segue direto para o assistente de vínculo
            }, 'Conta cadastrada. Siga o assistente para vincular à Sony.');
          }} />}</NewRecord></div>
      <DataTable rows={accounts} empty="Nenhuma conta PSN cadastrada."
        cols={[['Conta', (a) => a.label], ['ID PSN', (a) => a.online_id ?? '—'], ['Console', (a) => linkedTo(a.id) || '—'],
          // Card 504 x 511: "Desativada" tem coluna própria; as colunas de vínculo não repetem o estado nem o dão por concluído.
          ['Status', (a) => off(a) ? <div style={{ minWidth: 120 }}><span className="pill amber">Desativada</span>
            {a.disabled_by_team && <div className="small muted">{TEAM_DISABLED}</div>}</div> : <span className="pill green">Ativa</span>],
          ['Conta Sony', (a) => off(a) ? '—'
            : elsewhere(a) && a.status === 'linked' && a.sony_tested ? <span className="pill amber">{NOT_HERE}</span> : <StatusPill status={a.status === 'linked' && !a.sony_tested ? 'untested' : a.status} map={{ ...PSN_STATUS, linked: 'Testada', untested: 'Falta testar' }}
            tone={a.status === 'linked' && a.sony_tested ? 'green' : 'amber'} />],
          ...(appLinkOn ? [['PlayStation App', (a: PsnAccount) => off(a) ? '—'
            : elsewhere(a) && a.app_link_status === 'active' ? <span className="pill amber">{NOT_HERE}</span> : <><StatusPill status={a.app_link_status ?? 'incomplete'} map={APP_LINK_LABEL}
            tone={a.app_link_status === 'active' ? 'green' : 'amber'} />
            {a.app_link_cleanup_pending && <div className="small muted">Limpeza no agente pendente</div>}
            {a.app_link_status !== 'active' && !a.app_link_cleanup_pending && !!appLinkBlockReason(a) && <div className="small muted">{appLinkBlockReason(a)}</div>}</>] as [string, (a: PsnAccount) => React.ReactNode]] : []),
          ...(isPs5 ? [['Consulta PS5', (a: PsnAccount) => off(a) ? '—'
            : <StatusPill status={a.ps5_queried && !elsewhere(a) ? 'ok' : 'pending'} map={{ ok: 'Concluída', pending: 'Pendente' }}
              tone={a.ps5_queried && !elsewhere(a) ? 'green' : 'amber'} />] as [string, (a: PsnAccount) => React.ReactNode]] : []),
          ['', (a) => <DropdownActions label={`Ações da conta ${a.label}`} disabled={busy} actions={[
            ...(off(a) && !a.disabled_by_team ? [{ id: 'reactivate', label: 'Reativar', execute: () => void reactivate(a) }] : []),
            ...(elsewhere(a) && !off(a) && current!.review_status !== 'submitted' ? [{ id: 'use', label: 'Usar neste console', execute: () => void use(a.id) }] : []),
            { id: 'link', label: a.status === 'linked' && a.sony_tested ? 'Ver vínculo' : a.status === 'linked' ? 'Continuar vínculo' : 'Vincular conta', disabled: a.status === 'disabled', execute: () => setWizardAccountId(a.id) },
            { id: 'delete', label: 'Excluir', execute: () => deletion.remove(`/owner/psn-accounts/${a.id}`, `Excluir a conta ${a.label}?`,
              (request) => run(async () => { await withUnlinkHint(request, 'owner'); reloadAccounts(); reloadConsoles(); }, 'Conta PSN excluída.'),
              'O login Sony guardado no agente também é apagado. Não é possível excluir uma conta em uso por um console aprovado.') },
          ]} />]]} />
    </div>
    <div className="card stack">
      <h2 style={{ margin: 0 }}>Conta PSN do console</h2>
      {!wizard && <ConsolePicker consoles={playStations} value={playStations.some((c) => c.id === selected) ? selected : ''} onChange={setSelected} />}
      {wizard && current && <AgentNotice consoleId={current.id} state={current.agent_state} locked={current.review_status === 'submitted' || !!current.approved_at}
        onChanged={() => { reloadConsoles(); reloadAccounts(); }} />}
      {consoleLocked && <p className="small muted" role="status" style={{ margin: 0 }}>
        Conclua o vínculo da conta Sony{needsApp ? ' e do PlayStation App' : ''} em “Contas PSN” para liberar este quadro.</p>}
      <fieldset className="card-lock stack" disabled={consoleLocked}>
      {current && !['PS4', 'PS5'].includes(current.platform_code) && <p className="muted">Este console não usa conta PSN.</p>}
      {current && ['PS4', 'PS5'].includes(current.platform_code) && (
        <Field label="Conta PSN que o console vai usar" help="Conta logada no console que o sistema usa para conectar e abrir os jogos.">
          <select value={current.owner_requested_psn_account_id ?? current.psn_account_id ?? ''} disabled={busy || current.review_status === 'submitted'} onChange={(e) => {
            const psn_account_id = e.target.value;
            if (psn_account_id) void use(psn_account_id);
          }}>
            <option value="">Selecione</option>
            {accounts?.filter((a) => !a.agent_id || !current.agent_id || a.agent_id === current.agent_id).map((a) => <option key={a.id} value={a.id} disabled={off(a)}>{a.label}{off(a) ? ' (desativada)' : a.status === 'linked' ? '' : ' (login pendente)'}</option>)}
          </select></Field>)}
      {consoleAccount && <div className="stack" style={{ gap: 8 }}>
        <div className="row" style={{ gap: 8, alignItems: 'center' }}>
          <span>Login Sony:</span><StatusPill status={consoleAccount.status} map={PSN_STATUS} />
          {consoleAccount.online_id && <span className="small muted">ID PSN: {consoleAccount.online_id}</span>}
        </div>
        {off(consoleAccount)
          ? <div className="row" style={{ gap: 8, alignItems: 'center' }}>
            <p className="small" role="status" style={{ margin: 0 }}>{consoleAccount.disabled_by_team ? TEAM_DISABLED : 'Esta conta está desativada. Reative para voltar a usá-la, ou escolha outra.'}</p>
            {!consoleAccount.disabled_by_team && <BusyButton shared busy={busy} busyLabel="Reativando…" type="button" className="btn sm primary" disabled={busy} onClick={() => void reactivate(consoleAccount)}>Reativar conta</BusyButton>}
          </div>
          : consoleAccount.status !== 'linked'
          ? <p className="small muted" style={{ margin: 0 }}>Abra “Vincular conta” na lista de contas e entre na conta Sony usada neste console.</p>
          : !consoleAccount.sony_tested
            ? <p className="small muted" style={{ margin: 0 }}>Abra “Continuar vínculo” na lista de contas e teste o login Sony.</p>
            : <p className="small muted" style={{ margin: 0 }}>Conta conectada e testada. A equipe confere o vínculo na aprovação.</p>}
      </div>}
      {current && ['PS4', 'PS5'].includes(current.platform_code) && !consoleAccount && (accounts?.length ?? 0) === 0 &&
        <p className="small muted" style={{ margin: 0 }}>Cadastre uma conta em “Nova conta PSN” acima.</p>}
      </fieldset>
    </div>
    {wizardAccount && <Modal title={`Vínculo da conta ${wizardAccount.label}`} onClose={() => setWizardAccountId(undefined)} allowEscape>
      <PsnLinkWizard scope="owner" account={wizardAccount} appLinkOn={appLinkOn && isPs5} includePs5={isPs5} consoleId={current?.platform_code === 'PS5' ? current.id : undefined}
        onChanged={async () => { await reloadAccounts(); }} />
    </Modal>}
  </section>;
}
