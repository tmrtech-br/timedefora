'use client';
import SonyLoginForm from '@/components/SonyLoginForm';
import { useEffect, useId, useState, type ReactNode } from 'react';
import {
  AlertTriangle,
  CheckCircle2,
  ChevronRight,
  Gamepad2,
  Link2,
  RefreshCw,
  Search,
  ShieldCheck,
  Smartphone,
  Unlink,
} from 'lucide-react';
import { Alert, Field, Modal, StatusPill } from '@/components/ui';
import AdminHeader from './AdminHeader';
import { api, ApiError, patch, post } from '@/lib/api';
import { useApi } from '@/lib/hooks';
import { DataTable, NewRecord, useAction, useDelete } from './common';
import { dateTime } from '@/lib/format';
import PsAppLinkWizard, { APP_LINK_LABEL, APP_LINK_VERSION, friendlyError } from '@/components/PsAppLinkWizard';
import { useFeatures } from '@/lib/features';
import { executeUnlinkSonyPs5, getPs5ActionState, type PsnPlatform } from '@/lib/psnAccountActions';
import styles from './PsnAccounts.module.css';

type Platform = PsnPlatform;
type Account = Record<string, unknown> & {
  id: string; agent_id: string | null; agent_name: string | null; label: string; status: string;
  online_id: string | null; last_check_at: string | null; last_error: string; platforms?: Platform[];
  agent_action?: 'pending' | 'disabled' | 'delete' | null; agent_action_until?: string | null; app_link_status?: string; app_link_cleanup_pending?: boolean;
};
type Agent = { id: string; name: string; is_simulated: boolean };
type PsnDevice = { platform: string; duid: string; name: string; remoteplay_enabled: boolean };
type LanPs4 = { address: string; state: string; host_name: string | null };
type Ps4Diagnostic = { duid: string; message: string };

const STATUS = { pending: 'Pendente', linked: 'Vinculada', expired: 'Expirada', error: 'Erro', disabled: 'Desvinculada' };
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
  const [appLink, setAppLink] = useState<'link' | 'revoke'>();
  const appLinkOn = useFeatures()?.psapp_link_enabled === true;
  const path = `/admin/psn-accounts/${account.id}`;
  const canTestPs4 = Boolean(account.agent_id && account.status !== 'disabled');
  const ps5 = getPs5ActionState(account, { appLinkOn, busy });
  const ids = {
    sonyHeading: useId(),
    appHeading: useId(),
    queryHeading: useId(),
    sonyDesc: useId(),
    appDesc: useId(),
    queryDesc: useId(),
  };

  useEffect(() => () => { setUnlinkPassword(''); }, []);

  function handlePlatformChange(next: string) {
    setPlatform(next);
    setConfirmUnlink(false);
    setUnlinkPassword('');
    setLoginUrl('');
    setRedirect('');
    setResult(undefined);
  }

  async function execute(
    label: string,
    action: () => Promise<ReactNode>,
    { closeUnlinkOnStart = true }: { closeUnlinkOnStart?: boolean } = {},
  ) {
    setBusy(true);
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
      setBusy(false);
    }
  }

  const startSonyLink = (label: string) => execute(label, async () => {
    setLoginUrl(''); setRedirect('');
    if (account.status === 'disabled') {
      await patch(path, { status: 'pending' });
      await onChange();
    }
    const response = await post<{ login_url: string }>(path + '/login/start');
    setLoginUrl(response.login_url);
    return 'Abra o login Sony e cole a URL completa de retorno para concluir o vínculo.';
  });

  const testAuth = () => execute('Testar autenticação', async () => {
    const response = await post<{ ok: boolean; message?: string }>(path + '/test');
    await onChange();
    if (!response.ok) throw new Error(response.message || 'A conta PSN não foi validada.');
    return response.message || 'Autenticação PSN validada.';
  });

  const queryPs5Devices = () => execute('Consultar PS5', async () => {
    const response = await post<{ devices: PsnDevice[] }>(path + '/devices');
    return <DataTable rows={response.devices} empty="Nenhum PS5 retornado pela Sony." cols={[
      ['Nome', (item) => item.name], ['Remote Play', (item) => item.remoteplay_enabled ? 'Habilitado' : 'Indisponível'],
      ['DUID', (item) => <code>{item.duid}</code>],
    ]} />;
  });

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

  const sonyDesc = ps5.sonyLinked
    ? (account.online_id ? `Conta autenticada como ${account.online_id}.` : 'Conta Sony autenticada no agente.')
    : !account.agent_id
      ? 'Associe um agente Windows para vincular a conta Sony.'
      : account.status === 'expired'
        ? 'O login Sony expirou. Refaça o vínculo da conta Sony para reativar a autenticação.'
        : account.status === 'error'
          ? 'O vínculo Sony apresentou erro. Refaça o vínculo da conta Sony.'
          : 'Vincule a conta Sony no agente para liberar a autenticação.';

  const appDesc = ps5.appCleanupPending
    ? 'Limpeza pendente no agente. Conclua a remoção antes de vincular novamente.'
    : ps5.appActive
      ? (ps5.sonyLinked
        ? 'Vínculo ativo com o PlayStation App.'
        : 'Vínculo ativo com o PlayStation App. Você pode desvincular o App ou refazer o vínculo Sony.')
      : ps5.sonyLinked
        ? 'Necessário para habilitar a consulta e a abertura de jogos no PS5.'
        : 'Disponível após concluir o vínculo da Conta Sony.';

  const queryDesc = ps5.queryPs5.disabled
    ? (appLinkOn
      ? 'Exige Conta Sony e PlayStation App vinculados.'
      : 'Exige Conta Sony vinculada para consultar o console.')
    : 'Lista os consoles PS5 disponíveis nesta conta.';

  return <Modal title={`Ações da conta ${account.label}`} onClose={() => { if (!busy) onClose(); }} allowEscape>
    <div className="stack">
      <div className={styles.consoleBar}>
        <div className={styles.consolePicker}>
          <Field label="Console"><select value={platform} disabled={busy || availablePlatforms.length === 1} onChange={(e) => handlePlatformChange(e.target.value)}>
            <option value="">Selecione o console</option>
            {availablePlatforms.map((item) => <option key={item}>{item}</option>)}
          </select></Field>
        </div>
        <div className={styles.consoleMeta}>
          {platform && <span className={styles.consoleBadge}><Gamepad2 size={15} aria-hidden="true" /> {platform}</span>}
          {account.agent_name && <span className={styles.metaTag}>Agente: <strong>{account.agent_name}</strong></span>}
          {account.online_id && <span className={styles.metaTag}>PSN ID: <strong>{account.online_id}</strong></span>}
        </div>
      </div>

      {platform === 'PS5' && <>
        <ol className={styles.flowBar} aria-label="Fluxo de vínculos do PS5">
          <li className={`${styles.flowItem} ${ps5.steps.sony === 'done' ? styles.flowDone : styles.flowCurrent}`}>
            <span className={styles.flowNum} aria-hidden="true">{ps5.steps.sony === 'done' ? <CheckCircle2 size={14} /> : '1'}</span>
            <span>Conta Sony</span>
          </li>
          {appLinkOn && <>
            <li aria-hidden="true" className={styles.flowSep}><ChevronRight size={16} /></li>
            <li className={`${styles.flowItem} ${ps5.steps.app === 'done' ? styles.flowDone : ps5.steps.app === 'pending_cleanup' ? styles.flowWarn : ps5.steps.app === 'current' ? styles.flowCurrent : ''}`}>
              <span className={styles.flowNum} aria-hidden="true">{ps5.steps.app === 'done' ? <CheckCircle2 size={14} /> : '2'}</span>
              <span>PlayStation App</span>
            </li>
          </>}
          <li aria-hidden="true" className={styles.flowSep}><ChevronRight size={16} /></li>
          <li className={`${styles.flowItem} ${ps5.steps.query === 'done' ? styles.flowDone : ''}`}>
            <span className={styles.flowNum} aria-hidden="true">{ps5.steps.query === 'done' ? <CheckCircle2 size={14} /> : appLinkOn ? '3' : '2'}</span>
            <span>Consultar PS5</span>
          </li>
        </ol>

        <div className={`${styles.stepsGrid}${appLinkOn ? '' : ` ${styles.stepsGridTwo}`}`}>
          <section
            aria-labelledby={ids.sonyHeading}
            className={`${styles.stepCard} ${ps5.sonyLinked ? styles.stepCardDone : styles.stepCardCurrent}`}
          >
            <div className={styles.stepBody}>
              <div className={styles.stepHead}>
                <h3 id={ids.sonyHeading} className={styles.stepTitle}>Conta Sony</h3>
                <span className={`pill ${ps5.sonyLinked ? 'green' : styles.pillMuted}`}>{ps5.sonyStatusLabel}</span>
              </div>
              <p id={ids.sonyDesc} className={styles.stepDesc}>{sonyDesc}</p>
            </div>
            <div className={styles.actionRowTwo}>
              <button
                type="button"
                className={`btn ${styles.actionBtn} ${ps5.sonyAction.variant === 'danger' ? `danger psn-unlink ${styles.actionBtnDanger}` : `primary ${styles.actionBtnPrimary}`}`}
                disabled={ps5.sonyAction.disabled}
                aria-describedby={ids.sonyDesc}
                onClick={() => {
                  if (ps5.sonyAction.mode === 'unlink') {
                    setResult(undefined);
                    setUnlinkPassword('');
                    setConfirmUnlink(true);
                  } else {
                    void startSonyLink('Vincular Sony');
                  }
                }}
              >
                {ps5.sonyAction.mode === 'unlink'
                  ? <Unlink size={16} aria-hidden="true" />
                  : <Link2 size={16} aria-hidden="true" />}
                <span>{ps5.sonyAction.label}</span>
              </button>
              <button
                type="button"
                className={`btn ${styles.actionBtn} ${styles.actionBtnSecondary}`}
                disabled={ps5.testAuth.disabled}
                aria-describedby={ids.sonyDesc}
                onClick={() => void testAuth()}
              >
                <ShieldCheck size={16} aria-hidden="true" />
                <span>{ps5.testAuth.label}</span>
              </button>
            </div>
          </section>

          {appLinkOn && <section
            aria-labelledby={ids.appHeading}
            className={`${styles.stepCard} ${ps5.steps.app === 'done' ? styles.stepCardDone : ps5.steps.app === 'pending_cleanup' ? styles.stepCardWarn : ps5.steps.app === 'current' ? styles.stepCardCurrent : styles.stepCardLocked}`}
          >
            <div className={styles.stepBody}>
              <div className={styles.stepHead}>
                <h3 id={ids.appHeading} className={styles.stepTitle}>PlayStation App</h3>
                <span className={`pill ${ps5.appActive ? 'green' : ps5.appCleanupPending ? 'amber' : styles.pillMuted}`}>{ps5.appStatusLabel}</span>
              </div>
              <p id={ids.appDesc} className={styles.stepDesc}>{appDesc}</p>
            </div>
            <div className={styles.actionRowOne}>
              <button
                type="button"
                className={`btn ${styles.actionBtn} ${ps5.appAction.variant === 'danger' ? `danger psn-unlink ${styles.actionBtnDanger}` : `primary ${styles.actionBtnPrimary}`}`}
                disabled={ps5.appAction.disabled}
                aria-describedby={ids.appDesc}
                onClick={() => {
                  setConfirmUnlink(false);
                  setUnlinkPassword('');
                  setAppLink(ps5.appAction.mode === 'link' ? 'link' : 'revoke');
                }}
              >
                {ps5.appAction.mode === 'cleanup'
                  ? <RefreshCw size={16} aria-hidden="true" />
                  : ps5.appAction.mode === 'revoke'
                    ? <Unlink size={16} aria-hidden="true" />
                    : <Smartphone size={16} aria-hidden="true" />}
                <span>{ps5.appAction.label}</span>
              </button>
            </div>
          </section>}

          <section
            aria-labelledby={ids.queryHeading}
            className={`${styles.stepCard} ${ps5.steps.query === 'done' ? styles.stepCardDone : styles.stepCardLocked}`}
          >
            <div className={styles.stepBody}>
              <div className={styles.stepHead}>
                <h3 id={ids.queryHeading} className={styles.stepTitle}>Consultar PS5</h3>
                <span className={`pill ${ps5.steps.query === 'done' ? 'cyan' : styles.pillMuted}`}>{ps5.queryStatusLabel}</span>
              </div>
              <p id={ids.queryDesc} className={styles.stepDesc}>{queryDesc}</p>
            </div>
            <div className={styles.actionRowOne}>
              <button
                type="button"
                className={`btn ${styles.actionBtn} ${styles.actionBtnQuery}`}
                disabled={ps5.queryPs5.disabled}
                aria-describedby={ids.queryDesc}
                onClick={() => void queryPs5Devices()}
              >
                <Search size={16} aria-hidden="true" />
                <span>{ps5.queryPs5.label}</span>
              </button>
            </div>
          </section>
        </div>

        {canImport && <div className={styles.utilityRow}>
          <button type="button" className="btn sm" disabled={busy || !account.agent_id || account.status === 'disabled'} onClick={() => execute('Importar Chiaki', async () => {
            await post(path + '/import/chiaki'); await onChange();
            return 'Credencial importada. Execute o teste de autenticação.';
          })}>Importar Chiaki</button>
        </div>}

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
          <button type="button" className="btn" disabled={busy || !account.agent_id} onClick={() => execute('Buscar PS4 na rede local', async () => {
            const response = await post<{ devices: LanPs4[] }>(path + '/devices/ps4-lan');
            return <DataTable rows={response.devices} empty="Nenhum PS4 respondeu à busca." cols={[
              ['Console', (item) => item.host_name || 'PS4'], ['Endereço', (item) => <code>{item.address}</code>], ['Estado', (item) => item.state],
            ]} />;
          })}>Buscar PS4 na rede local</button>
          <button type="button" className="btn" disabled={busy || account.status !== 'linked'} onClick={() => execute('Diagnosticar PS4 via PSN', async () => {
            const response = await post<Ps4Diagnostic>(path + '/diagnose/ps4-psn');
            return <div className="stack"><span>{response.message}</span>{response.duid && <span>DUID <code>{response.duid}</code></span>}</div>;
          })}>Diagnosticar PS4 via PSN</button>
          {canImport && <button type="button" className="btn" disabled={busy || !canTestPs4} onClick={() => execute('Importar Chiaki', async () => {
            await post(path + '/import/chiaki'); await onChange();
            return 'Credencial importada. Execute o teste de autenticação.';
          })}>Importar Chiaki</button>}
          <button type="button" className="btn danger psn-unlink" disabled={busy || account.status === 'disabled'} onClick={() => setConfirmUnlink(true)}>Desvincular</button>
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
        onSubmit={() => execute('Concluir vínculo', async () => {
          await post(path + '/login/finish', { redirect_url: redirect.trim() });
          setLoginUrl(''); setRedirect(''); await onChange();
          return 'Conta vinculada à PSN.';
        })} />}
      {appLink && <PsAppLinkWizard base={path} accountLabel={account.label} mode={appLink} onClose={() => setAppLink(undefined)} onChanged={() => { void onChange(); }} />}
      {busy && <p role="status">Executando ação…</p>}
      {result && <section className="card stack psn-action-result" role={result.error ? 'alert' : 'status'}>
        <h3>{result.label}</h3><div className={result.error ? 'err' : undefined}>{result.content}</div>
      </section>}
    </div>
  </Modal>;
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
  const { run, msg, busy } = useAction();
  const deletion = useDelete();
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
      {msg}{deletion.dialog}
      <NewRecord title="Nova conta PSN">{(close) => <>
        <div className="grid2">
          <Field label="Rótulo interno"><input maxLength={80} value={newLabel} onChange={(e) => setNewLabel(e.target.value)} /></Field>
          <Field label="Agente Windows"><select value={agentId} onChange={(e) => setAgentId(e.target.value)}>
            <option value="">Selecione um agente</option>{agentOptions}
          </select></Field>
        </div>
        <div><button className="btn primary" disabled={busy || !agentId || newLabel.trim().length < 2} onClick={() => run(async () => {
          await post('/admin/psn-accounts', { label: newLabel.trim(), agent_id: agentId });
          setNewLabel(''); await refresh(); close();
        }, 'Conta cadastrada. Use Ações para vincular à Sony.')}>Cadastrar conta</button></div>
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
        <DataTable<Account> rows={rows} error={accounts.error?.message} cols={[
          ['Rótulo', (a) => <b>{a.label}</b>], ['Agente', (a) => a.agent_name ?? 'Aguardando agente'],
          ['PSN ID', (a) => a.online_id || '—'], ['Plataforma', (a) => a.platforms?.join(', ') || '—'],
          ...(appLinkOn ? [['PlayStation App', (a: Account) => a.platforms?.includes('PS5')
            ? <><StatusPill status={a.app_link_status ?? 'incomplete'} map={APP_LINK_LABEL} tone={a.app_link_status === 'active' ? 'green' : 'amber'} />
            {a.app_link_cleanup_pending && <div className="small muted">Limpeza no agente pendente</div>}</> : '—'] as [string, (a: Account) => ReactNode]] : []),
          ['Estado', (a) => <div className="stack"><StatusPill status={a.status} map={STATUS} />
            {a.agent_action && <Alert inline kind="warn">Aguardando confirmação do agente.
              Retome {a.agent_action === 'delete' ? 'a exclusão' : a.agent_action === 'disabled' ? 'a desvinculação' : 'a reativação'}.
              Confira a conexão do PC se o agente estiver indisponível.</Alert>}</div>],
          ['Última verificação', (a) => dateTime(a.last_check_at)],
          ['Ações', (a) => <div className="row">
            {a.agent_action && a.agent_action !== 'delete' ? <button className="btn sm" disabled={busy}
              onClick={() => run(async () => {
                try { await patch(`/admin/psn-accounts/${a.id}`, { status: a.agent_action }); }
                finally { await refresh(); }
              }, 'Operação confirmada pelo agente.')}>Retomar {a.agent_action === 'disabled' ? 'desvinculação' : 'reativação'}</button>
              : !a.agent_action && <button className="btn sm" onClick={() => { setActionAccountId(a.id); void accounts.reload(); }}>Ações</button>}
            <button className="btn sm danger" disabled={busy || Boolean(a.agent_action && a.agent_action !== 'delete')} onClick={() => deletion.remove(
              `/admin/psn-accounts/${a.id}`, 'Excluir conta PSN?',
              (request) => run(async () => { await request(); await refresh(); }, 'Conta excluída do agente e do banco.'),
              `Os tokens da conta ${a.label} serão eliminados do agente.`,
            )}>{a.agent_action === 'delete' ? 'Retomar exclusão' : 'Excluir'}</button>
          </div>],
        ]} />
        {rows?.filter((a) => a.last_error).map((a) => <div className="small muted" key={a.id}>{a.label}: {a.last_error}</div>)}
      </section>
      {account && <AccountActions key={account.id} account={account} initialPlatform={filters.platform || initialPlatform}
        canImport={Boolean(options.data?.chiaki_import_enabled)} onChange={refresh} onClose={() => setActionAccountId(null)} />}
    </div>
  );
}
