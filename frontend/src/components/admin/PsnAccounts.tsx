'use client';
import SonyLoginForm from '@/components/SonyLoginForm';
import { useEffect, useState, type ReactNode } from 'react';
import { BusyButton, BusyOverlay } from '@/components/busy/Busy';
import {
  AlertTriangle,
  Gamepad2,
  Unlink,
} from 'lucide-react';
import { Alert, Field, Modal, StatusPill } from '@/components/ui';
import AdminHeader from './AdminHeader';
import { api, ApiError, patch, post } from '@/lib/api';
import { withUnlinkHint } from '@/lib/psnRemoval';
import { useApi } from '@/lib/hooks';
import { DataTable, NewRecord, useAction, useConfirm, useDelete } from './common';
import { useAuth } from '@/lib/auth';
import { dateTime } from '@/lib/format';
import PsnLinkWizard from '@/components/PsnLinkWizard';
import { APP_LINK_LABEL, APP_LINK_VERSION, friendlyError } from '@/components/PsAppLinkWizard';
import { useFeatures } from '@/lib/features';
import { executeUnlinkSonyPs5, getPs5ActionState, type PsnPlatform } from '@/lib/psnAccountActions';
import styles from './PsnAccounts.module.css';

type Platform = PsnPlatform;
type Account = Record<string, unknown> & {
  id: string; agent_id: string | null; agent_name: string | null; label: string; status: string;
  online_id: string | null; last_check_at: string | null; last_error: string; platforms?: Platform[];
  agent_action?: 'pending' | 'disabled' | 'delete' | null; agent_action_until?: string | null; app_link_status?: string; app_link_cleanup_pending?: boolean;
  sony_tested?: boolean; ps5_queried?: boolean; owner_user_id?: string | null; owner_active?: boolean;
};
type Agent = { id: string; name: string; is_simulated: boolean };
type PsnDevice = { platform: string; duid: string; name: string; remoteplay_enabled: boolean };
type LanPs4 = { address: string; state: string; host_name: string | null };
type Ps4Diagnostic = { duid: string; message: string };

const STATUS = { pending: 'Pendente', linked: 'Vinculada', expired: 'Expirada', error: 'Erro', disabled: 'Desativada' };
const STATUS_TONE: Record<string, string> = { linked: 'green', expired: 'amber', error: 'red' };
const FILTERS = { search: '', agent: '', status: '', platform: '' };

function AccountActions({ account, initialPlatform, canImport, onChange, onClose }: {
  account: Account; initialPlatform: string; canImport: boolean; onChange: () => Promise<void> | void; onClose: () => void;
}) {
  const availablePlatforms = account.platforms?.length ? account.platforms : ['PS4', 'PS5'];
  const [platform, setPlatform] = useState(availablePlatforms.length === 1 ? availablePlatforms[0]
    : availablePlatforms.includes(initialPlatform as Platform) ? initialPlatform : '');
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<{ label: string; content: ReactNode; error?: boolean }>();
  const [loginUrl, setLoginUrl] = useState('');
  const [redirect, setRedirect] = useState('');
  const [confirmUnlink, setConfirmUnlink] = useState(false);
  const [unlinkPassword, setUnlinkPassword] = useState('');
  const [passwordFieldKey, setPasswordFieldKey] = useState(0);
  const appLinkOn = useFeatures()?.psapp_link_enabled === true;
  const path = `/admin/psn-accounts/${account.id}`;
  const canTestPs4 = Boolean(account.agent_id && account.status !== 'disabled');
  const ps5 = getPs5ActionState(account, { appLinkOn, busy });

  useEffect(() => () => { setUnlinkPassword(''); }, []);

  function handlePlatformChange(next: string) {
    setPlatform(next);
    setConfirmUnlink(false);
    setUnlinkPassword('');
    setLoginUrl('');
    setRedirect('');
    setResult(undefined);
  }

  const [running, setRunning] = useState('');   // ação em andamento: só o botão dela gira
  async function execute(
    label: string,
    action: () => Promise<ReactNode>,
    { closeUnlinkOnStart = true }: { closeUnlinkOnStart?: boolean } = {},
  ) {
    setBusy(true); setRunning(label);
    setResult(undefined);
    if (closeUnlinkOnStart) {
      setConfirmUnlink(false);
      setUnlinkPassword('');
    }
    try {
      setResult({ label, content: await action() });
    } catch (error) {
      setResult({ label, content: error instanceof Error ? error.message : 'Não foi possível concluir a ação.', error: true });
    } finally {
      setBusy(false); setRunning('');
    }
  }

  const [validating, setValidating] = useState<'link' | 'test' | 'finish' | null>(null);
  const [validated, setValidated] = useState<'link' | 'test' | 'finish'>('test');   // texto do bloqueio enquanto ele some
  const sony = (kind: 'link' | 'test' | 'finish', send: () => Promise<string>) => async () => {
    setValidating(kind); setValidated(kind);
    try { return await send(); } finally { setValidating(null); }
  };

  const startSonyLink = (label: string) => execute(label, sony('link', async () => {
    setLoginUrl(''); setRedirect('');
    if (account.status === 'disabled') {
      await patch(path, { status: 'pending' });
      await onChange();
    }
    const response = await post<{ login_url: string }>(path + '/login/start');
    setLoginUrl(response.login_url);
    return 'Abra o login Sony e cole a URL completa de retorno para concluir o vínculo.';
  }));

  const testAuth = () => execute('Testar autenticação', sony('test', async () => {
    const response = await post<{ ok: boolean; message?: string }>(path + '/test');
    await onChange();
    if (!response.ok) throw new Error(response.message || 'A conta PSN não foi validada.');
    return response.message || 'Autenticação PSN validada.';
  }));

  const confirmPs5SonyUnlink = () => execute('Desvincular Sony', async () => {
    const password = unlinkPassword;
    setUnlinkPassword('');
    setPasswordFieldKey((current) => current + 1);
    const outcome = await executeUnlinkSonyPs5({
      path,
      password,
      requiresAppRevoke: ps5.requiresAppRevokeOnSonyUnlink,
      appLinkVersion: APP_LINK_VERSION,
      post,
      get: api,
      patch,
      onRefresh: onChange,
      formatAppError: (error) => (
        error instanceof ApiError && error.code === 'not_found'
          ? 'Não foi possível revogar o PlayStation App porque o recurso está desabilitado no servidor. A conta Sony não foi desvinculada.'
          : friendlyError(error)
      ),
    });
    setLoginUrl('');
    setRedirect('');
    setConfirmUnlink(false);
    return outcome.message;
  }, { closeUnlinkOnStart: false });

  return <>
  <BusyOverlay active={validating !== null} level={3} title="Validando conta Sony" message={validated === 'link' ? 'Iniciando o login Sony…' : validated === 'finish' ? 'Validando o login e vinculando a conta na Sony…' : 'Testando a autenticação na Sony…'} stalledHref={null} stalledMessage="O pedido continua em andamento. Recarregue a página e confira antes de tentar de novo." />
  <Modal title={`Ações da conta ${account.label}`} onClose={() => { if (!busy) onClose(); }} allowEscape>
    <div className="stack">
      <div className={styles.consoleBar}>
        <div className={styles.consolePicker}>
          <Field label="Console"><select value={platform} disabled={busy || availablePlatforms.length === 1} onChange={(e) => handlePlatformChange(e.target.value)}>
            <option value="">Selecione o console</option>
            {availablePlatforms.map((item) => <option key={item}>{item}</option>)}
          </select></Field>
        </div>
        <div className={styles.consoleMeta}>
          {platform && <span className={styles.consoleBadge} data-testid="psn-meta-platform"><Gamepad2 size={15} aria-hidden="true" /> {platform}</span>}
          {account.agent_name && <span className={styles.metaTag} data-testid="psn-meta-agent">Agente: <strong>{account.agent_name}</strong></span>}
          {account.online_id && <span className={styles.metaTag} data-testid="psn-meta-psn-id">PSN ID: <strong>{account.online_id}</strong></span>}
        </div>
      </div>

      {platform === 'PS5' && <>
        <PsnLinkWizard scope="admin" account={account} appLinkOn={appLinkOn} onChanged={onChange} extra={<>
          {ps5.sonyLinked && <button type="button" className="btn danger psn-unlink" disabled={busy} onClick={() => {
            setResult(undefined); setUnlinkPassword(''); setConfirmUnlink(true);
          }}><Unlink size={16} aria-hidden="true" /> Desvincular Sony</button>}
          {canImport && <BusyButton busy={running === 'Importar Chiaki'} busyLabel="Importando…" className="btn sm" disabled={busy || !account.agent_id || account.status === 'disabled'} onClick={() => execute('Importar Chiaki', async () => {
            await post(path + '/import/chiaki'); await onChange();
            return 'Credencial importada. Execute o teste de autenticação.';
          })}>Importar Chiaki</BusyButton>}
        </>} />

        {confirmUnlink && <form
          className={styles.confirmCard}
          aria-label="Confirmação de desvinculação Sony"
          onSubmit={(event) => {
            event.preventDefault();
            void confirmPs5SonyUnlink();
          }}
        >
          <h4 className={styles.confirmTitle}>
            <AlertTriangle size={18} aria-hidden="true" />
            <span>{ps5.requiresAppRevokeOnSonyUnlink ? 'Desvincular conta Sony e PlayStation App' : 'Desvincular conta Sony'}</span>
          </h4>
          {ps5.requiresAppRevokeOnSonyUnlink ? <>
            <p>
              {account.app_link_cleanup_pending
                ? `Há uma limpeza pendente do PlayStation App no agente. Confirme sua senha para concluir a limpeza e desvincular a conta Sony ${account.label}.`
                : `Desvincular a conta Sony também desfará o vínculo do PlayStation App. A conta ${account.label} ficará indisponível para novas conexões até ser vinculada novamente.`}
            </p>
            <Field key={passwordFieldKey} label="Sua senha">
              <input
                type="password"
                required
                autoComplete="current-password"
                maxLength={128}
                value={unlinkPassword}
                disabled={busy}
                onChange={(e) => setUnlinkPassword(e.target.value)}
              />
            </Field>
          </> : <p>A conta {account.label} ficará indisponível para novas conexões até ser vinculada novamente.</p>}
          <div className="row">
            <button
              type="submit"
              className="btn danger psn-unlink"
              disabled={busy || (ps5.requiresAppRevokeOnSonyUnlink && !unlinkPassword)}
            >
              {busy ? 'Desvinculando…' : 'Confirmar desvinculação'}
            </button>
            <button
              type="button"
              className="btn"
              disabled={busy}
              onClick={() => { setConfirmUnlink(false); setUnlinkPassword(''); }}
            >
              Cancelar
            </button>
          </div>
        </form>}
      </>}

      {platform === 'PS4' && <>
        <div className="psn-action-grid">
          <button type="button" className="btn" disabled={busy || !account.agent_id} onClick={() => void startSonyLink('Vincular')}>Vincular</button>
          <button type="button" className="btn" disabled={busy || !canTestPs4} onClick={() => void testAuth()}>Testar autenticação</button>
          <BusyButton busy={running === 'Buscar PS4 na rede local'} busyLabel="Buscando…" className="btn" disabled={busy || !account.agent_id} onClick={() => execute('Buscar PS4 na rede local', async () => {
            const response = await post<{ devices: LanPs4[] }>(path + '/devices/ps4-lan');
            return <DataTable rows={response.devices} empty="Nenhum PS4 respondeu à busca." cols={[
              ['Console', (item) => item.host_name || 'PS4'], ['Endereço', (item) => <code>{item.address}</code>], ['Estado', (item) => item.state],
            ]} />;
          })}>Buscar PS4 na rede local</BusyButton>
          <BusyButton busy={running === 'Diagnosticar PS4 via PSN'} busyLabel="Diagnosticando…" className="btn" disabled={busy || account.status !== 'linked'} onClick={() => execute('Diagnosticar PS4 via PSN', async () => {
            const response = await post<Ps4Diagnostic>(path + '/diagnose/ps4-psn');
            return <div className="stack"><span>{response.message}</span>{response.duid && <span>DUID <code>{response.duid}</code></span>}</div>;
          })}>Diagnosticar PS4 via PSN</BusyButton>
          {canImport && <BusyButton busy={running === 'Importar Chiaki'} busyLabel="Importando…" className="btn" disabled={busy || !canTestPs4} onClick={() => execute('Importar Chiaki', async () => {
            await post(path + '/import/chiaki'); await onChange();
            return 'Credencial importada. Execute o teste de autenticação.';
          })}>Importar Chiaki</BusyButton>}
          {/* A confirmação fecha ao enviar; o giro fica no botão que continua na tela. */}
          <BusyButton busy={running === 'Desvincular'} busyLabel="Desvinculando…" className="btn danger psn-unlink" disabled={busy || account.status === 'disabled'} onClick={() => setConfirmUnlink(true)}>Desvincular</BusyButton>
        </div>

        {confirmUnlink && <div className="card stack">
          <p>A conta {account.label} ficará indisponível para novas conexões.</p>
          <div className="row">
            <button type="button" className="btn danger psn-unlink" disabled={busy} onClick={() => execute('Desvincular', async () => {
              await patch(path, { status: 'disabled' }); setLoginUrl(''); setRedirect(''); await onChange();
              return 'Conta PSN desvinculada.';
            })}>Confirmar desvinculação</button>
            <button type="button" className="btn" disabled={busy} onClick={() => setConfirmUnlink(false)}>Cancelar</button>
          </div>
        </div>}
      </>}

      {loginUrl && <SonyLoginForm url={loginUrl} value={redirect} onChange={setRedirect} busy={busy}
        onSubmit={() => execute('Concluir vínculo', sony('finish', async () => {
          await post(path + '/login/finish', { redirect_url: redirect.trim() });
          setLoginUrl(''); setRedirect(''); await onChange();
          return 'Conta vinculada à PSN.';
        }))} />}
      {busy && <p role="status">Executando ação…</p>}
      {result && <section className="card stack psn-action-result" role={result.error ? 'alert' : 'status'}>
        <h3>{result.label}</h3><div className={result.error ? 'err' : undefined}>{result.content}</div>
      </section>}
    </div>
  </Modal>
  </>;
}

export default function PsnAccounts({ onAccountsChanged, initialPlatform = 'all' }: {
  onAccountsChanged?: () => void; initialPlatform?: string;
} = {}) {
  const accounts = useApi<Account[]>('/admin/psn-accounts', 5000);
  const appLinkOn = useFeatures()?.psapp_link_enabled === true;
  const options = useApi<{ chiaki_import_enabled: boolean }>('/admin/psn-accounts/options');
  const agents = useApi<Agent[]>('/admin/agents');
  const [newLabel, setNewLabel] = useState('');
  const [agentId, setAgentId] = useState('');
  const [draft, setDraft] = useState(FILTERS);
  const [filters, setFilters] = useState(FILTERS);
  const [actionAccountId, setActionAccountId] = useState<string | null>(null);
  const [newAccountId, setNewAccountId] = useState<string | null>(null);
  const { run, msg, busy } = useAction();
  const deletion = useDelete();
  const [confirm, confirmDialog] = useConfirm();
  const superadmin = useAuth().me?.roles.includes('superadmin') === true;
  // Conta de proprietário: a equipe só consulta; o superadministrador desativa, reativa ou recupera (contenção de incidente).
  const [acting, setActing] = useState('');   // '<conta>:<ação>' em andamento, ou 'new' no cadastro
  const moderation = (a: Account) => {
    const act = (action: string, request: () => Promise<unknown>, done: string) => run(async () => {
      setActing(`${a.id}:${action}`);
      try { await request(); } finally { try { await refresh(); } finally { setActing(''); } }
    }, done);
    const path = `/admin/psn-accounts/${a.id}`;
    if (a.agent_action) return <BusyButton key="recover" compact busy={acting === `${a.id}:recover`} busyLabel="Recuperando…" className="btn sm" disabled={busy} onClick={() => act('recover', () => post(`${path}/recover`), 'Operação conferida no agente.')}>Recuperar operação</BusyButton>;
    if (a.status === 'disabled') return <BusyButton key="reactivate" compact busy={acting === `${a.id}:reactivate`} busyLabel="Reativando…" className="btn sm" disabled={busy} onClick={() => act('reactivate', () => patch(path, { status: 'pending' }), 'Conta reativada. O proprietário precisa refazer o login.')}>Reativar</BusyButton>;
    return <BusyButton key="disable" compact busy={acting === `${a.id}:disable`} busyLabel="Desativando…" className="btn sm danger" disabled={busy} onClick={async () => {
      if (await confirm({ title: 'Desativar conta do proprietário', danger: true, confirm: 'Desativar',
        message: <>A conta <strong>{a.label}</strong> deixa de ser usada até ser reativada. A ação fica registrada na auditoria.</> })) {
        await act('disable', () => patch(path, { status: 'disabled' }), 'Conta desativada.');
      }
    }}>Desativar</BusyButton>;
  };
  const refresh = async () => { await accounts.reload(); onAccountsChanged?.(); };
  const account = accounts.data?.find((item) => item.id === actionAccountId);
  const query = filters.search.trim().toLocaleLowerCase('pt-BR');
  const agentOptions = agents.data?.filter((a) => !a.is_simulated).map((a) => <option value={a.id} key={a.id}>{a.name}</option>);
  const rows = accounts.data?.filter((a) =>
    (!query || [a.label, a.online_id, a.agent_name].some((field) => field?.toLocaleLowerCase('pt-BR').includes(query)))
    && (!filters.agent || a.agent_id === filters.agent)
    && (!filters.status || a.status === filters.status)
    && (!filters.platform || (filters.platform === 'unlinked' ? !a.platforms?.length : a.platforms?.includes(filters.platform as Platform)))) ?? null;

  return (
    <div className="stack">
      <AdminHeader eyebrow="Consoles" title="Contas PSN" subtitle="Vincule contas PlayStation aos agentes e consulte a autenticação de cada conta." />
      {msg}{deletion.dialog}{confirmDialog}
      <NewRecord title="Nova conta PSN">{(close) => <>
        <div className="grid2">
          <Field label="Rótulo interno"><input maxLength={80} value={newLabel} onChange={(e) => setNewLabel(e.target.value)} /></Field>
          <Field label="Agente Windows"><select value={agentId} onChange={(e) => setAgentId(e.target.value)}>
            <option value="">Selecione um agente</option>{agentOptions}
          </select></Field>
        </div>
        <div><BusyButton busy={acting === 'new'} busyLabel="Cadastrando…" className="btn primary" disabled={busy || !agentId || newLabel.trim().length < 2} onClick={() => run(async () => {
          setActing('new');
          try {
            const created = await post<{ id: string }>('/admin/psn-accounts', { label: newLabel.trim(), agent_id: agentId });
            setNewLabel(''); await refresh(); close();
            // Cards 386/387: o cadastro segue direto para o assistente de vínculo (Conta Sony > PlayStation App > Consultar PS5).
            setNewAccountId(created.id); setActionAccountId(created.id);
          } finally { setActing(''); }
        }, 'Conta cadastrada. Siga o assistente para vincular à Sony.')}>Cadastrar conta</BusyButton></div>
      </>}</NewRecord>
      <section className="card stack">
        <h2>Contas vinculadas ao agente</h2>
        <form className="stack psn-filters" onSubmit={(e) => { e.preventDefault(); setFilters(draft); }}>
          <div className="psn-filter-grid">
            <Field label="Buscar conta"><input type="search" placeholder="Rótulo, PSN ID ou agente" value={draft.search} onChange={(e) => setDraft({ ...draft, search: e.target.value })} /></Field>
            <Field label="Agente"><select value={draft.agent} onChange={(e) => setDraft({ ...draft, agent: e.target.value })}>
              <option value="">Todos</option>{agentOptions}
            </select></Field>
            <Field label="Estado"><select value={draft.status} onChange={(e) => setDraft({ ...draft, status: e.target.value })}>
              <option value="">Todos</option>{Object.entries(STATUS).map(([key, label]) => <option key={key} value={key}>{label}</option>)}
            </select></Field>
            <Field label="Plataforma"><select value={draft.platform} onChange={(e) => setDraft({ ...draft, platform: e.target.value })}>
              <option value="">Todas</option><option>PS4</option><option>PS5</option><option value="unlinked">Sem console vinculado</option>
            </select></Field>
          </div>
          <div className="row">
            <button className="btn primary" type="submit">Filtrar</button>
            <button className="btn" type="button" onClick={() => { setDraft(FILTERS); setFilters(FILTERS); }}>Limpar filtros</button>
          </div>
        </form>
        <div className={styles.states}><DataTable<Account> rows={rows} error={accounts.error?.message} cols={[
          ['Rótulo', (a) => <b>{a.label}</b>], ['Agente', (a) => a.agent_name ?? 'Aguardando agente'],
          ['PSN ID', (a) => a.online_id || '—'], ['Plataforma', (a) => a.platforms?.join(', ') || '—'],
          ...(appLinkOn ? [['PlayStation App', (a: Account) => a.status === 'disabled' ? <StatusPill status="disabled" map={STATUS} tone="amber" /> : a.platforms?.includes('PS5')
            ? <><StatusPill status={a.app_link_status ?? 'incomplete'} map={APP_LINK_LABEL} tone={a.app_link_status === 'active' ? 'green' : 'amber'} />
            {a.app_link_cleanup_pending && <div className="small muted">Limpeza no agente pendente</div>}</> : '—'] as [string, (a: Account) => ReactNode]] : []),
          ['Consulta PS5', (a) => a.status === 'disabled' ? <StatusPill status="disabled" map={STATUS} tone="amber" /> : a.platforms?.includes('PS5')
            ? <StatusPill status={a.ps5_queried ? 'ok' : 'pending'} map={{ ok: 'Concluída', pending: 'Pendente' }} tone={a.ps5_queried ? 'green' : 'amber'} /> : '—'],
          ['Estado', (a) => <div className="stack"><StatusPill status={a.status} map={STATUS} tone={STATUS_TONE[a.status]} />
            {a.last_error && <span className="small muted">{a.last_error}</span>}
            {a.agent_action && <Alert inline kind="warn">Aguardando confirmação do agente.
              Retome {a.agent_action === 'delete' ? 'a exclusão' : a.agent_action === 'disabled' ? 'a desvinculação' : 'a reativação'}.
              Confira a conexão do PC se o agente estiver indisponível.</Alert>}</div>],
          ['Última verificação', (a) => dateTime(a.last_check_at)],
          ['Ações', (a) => a.owner_user_id && a.owner_active !== false ? <div className="row"><span className="small muted">Somente o proprietário altera</span>{superadmin && moderation(a)}</div> : <div className="row">
            {a.agent_action && a.agent_action !== 'delete' ? <BusyButton compact busy={acting === `${a.id}:retry`} busyLabel="Retomando…" className="btn sm" disabled={busy}
              onClick={() => run(async () => {
                setActing(`${a.id}:retry`);
                try { await patch(`/admin/psn-accounts/${a.id}`, { status: a.agent_action }); }
                finally { try { await refresh(); } finally { setActing(''); } }
              }, 'Operação confirmada pelo agente.')}>Retomar {a.agent_action === 'disabled' ? 'desvinculação' : 'reativação'}</BusyButton>
              : !a.agent_action && <button className="btn sm" onClick={() => { setActionAccountId(a.id); void accounts.reload(); }}>Ações</button>}
            <button className="btn sm danger" disabled={busy || Boolean(a.agent_action && a.agent_action !== 'delete')} onClick={() => deletion.remove(
              `/admin/psn-accounts/${a.id}`, 'Excluir conta PSN?',
              (request) => run(async () => { await withUnlinkHint(request, 'admin'); await refresh(); }, 'Conta excluída do agente e do banco.'),
              `Os tokens da conta ${a.label} serão eliminados do agente.`,
            )}>{a.agent_action === 'delete' ? 'Retomar exclusão' : 'Excluir'}</button>
          </div>],
        ]} /></div>
      </section>
      {account && <AccountActions key={account.id} account={account} initialPlatform={account.id === newAccountId ? 'PS5' : filters.platform || initialPlatform}
        canImport={Boolean(options.data?.chiaki_import_enabled)} onChange={refresh} onClose={() => { setActionAccountId(null); setNewAccountId(null); }} />}
    </div>
  );
}
