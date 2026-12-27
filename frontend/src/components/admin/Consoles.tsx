'use client';
import { useDetectionRefresh } from '@/lib/detectionRefresh';
import NativeConnection, { nativePayload, useNativeSelection } from '@/components/NativeConnection';
import Ps5CloudBinding from '@/components/Ps5CloudBinding';
import { CLOUD_STATUS_LABEL, cloudMissingBanner, unifiedCloudFields, type CloudBindingSummary } from '@/lib/ps5Cloud';
import { useFeatures } from '@/lib/features';
import DateFilter from '@/components/DateFilter';
import ConsoleHours from '@/components/admin/ConsoleHours';
import { AvailabilityCalendar } from '@/components/owner/OwnerHours';
import switchStyles from '@/app/configuracoes/settings.module.css';
import { CONSOLE_TESTS as TESTS, ProgressModal } from '@/components/admin/ProgressModal';
import { createContext, useContext, useEffect, useId, useState } from 'react';
import {
  ArrowRight, BadgeCheck, CalendarClock, Eraser, FlaskConical, Gamepad2, History, Link2, LockKeyhole, Radio, Rocket, ScanSearch, Trash2, Wrench,
  type LucideIcon,
} from 'lucide-react';
import LaunchScripts from '@/components/LaunchScripts';
import DigitCodeField from '@/components/DigitCodeField';
import { Alert, Field, FieldHelp, Modal, StatusPill } from '@/components/ui';
import AdminHeader from './AdminHeader';
import {
  ConsoleBadge, ConsoleDataFields, ConsoleEditLayout, ConsoleFormFooter, ConsoleHero, ConsoleSideMenu, ConsoleStepHeading,
  type ConsoleDataValue, type ConsoleMenuItem,
} from '@/components/console-edit/ConsoleEditShell';
import { del, get, patch, post, put, safeErrorMessage, type ApiError } from '@/lib/api';
import { useAuth } from '@/lib/auth';
import { useSeesMoney } from '@/lib/useSeesMoney';
import { canStaffPublishGames, unpublishedAwaitingApproval, unpublishedDetectedTitles, unpublishedGameNotice, unpublishedToastKey, visibleConnectionMethods } from '@/lib/consoleMethods';
import { toast } from '@/components/Toaster';
import { useApi } from '@/lib/hooks';
import { dateTime, moneyWithCents as money } from '@/lib/format';
import InstalledGames, { linkState, type Inventory, type PendingInstalledGame } from '@/components/owner/InstalledGames';
import InstalledGameRegisterModal from './InstalledGameRegisterModal';
import { DataTable, DropdownActions, type DropdownActionItem, FIELD_LABELS, fromLocalInput, type GridSort, toLocalInput, useAction, useConfirm, FilterBar } from './common';
import { BusyButton, BusyOverlay } from '@/components/busy/Busy';

type Method = { method: string; label: string; status: string; applicable: boolean; operational: boolean; guide: string; needs: string[] };
function currentGames(c: { current_assignments?: { title: string }[]; current_assignment?: { title?: string } | null }) {
  return c.current_assignments?.map((a) => a.title).join(', ') || c.current_assignment?.title || '—';
}

/** O servidor verifica reservas sob lock; esta indicação antecipa o resultado possível. */
export function needsPs5SelectionWarning(platform: string, saved: { agent_id?: unknown; psn_account_id?: unknown; network_route?: unknown }, draft: { agent_id?: unknown; psn_account_id?: unknown; network_route?: unknown }, hasSelection: boolean): boolean {
  if (platform !== 'PS5' || draft.network_route !== 'internet_psn' || hasSelection) return false;
  return (['agent_id', 'psn_account_id', 'network_route'] as const)
    .some((key) => String(saved[key] || '') !== String(draft[key] || ''));
}

type Conn = Record<string, unknown> & { method: string; method_label?: string; connection_status: string; agent_id: string | null; psn_account_id?: string | null; validated_at: string | null;
  video_validated_at: string | null; audio_validated_at: string | null; control_validated_at: string | null; heartbeat_validated_at: string | null };
export type AdminConsole = { id: string; code: string; name: string; platform_code: string; status: string; is_published: boolean; model: string; serial_number: string | null;
  spectator_warning?: string | null;
  publication_games?: { offered_count: number; excluded_games: { game_id: string; title: string }[]; blocker?: string;
    detection?: { total_count: number; recognized_count: number } };
  owner_user_id?: string | null; owner_active?: boolean; owner_onboarding_agent_id?: string | null; owner_requested_psn_account_id?: string | null;
  location: string; description: string; connection: Conn; tests: { test_type: string; result: string; simulated: boolean; message: string; run_at: string }[];
  last_health: Record<string, unknown> | null; current_assignment: { title: string; ends_at: string } | null; current_assignments?: { title: string; ends_at: string }[]; active_session: { id: string } | null;
  pairing: { status: string } | null; method_history?: { id: string; from_method: string; to_method: string; reason: string; created_at: string }[];
  operating_starts_at?: string | null; operating_ends_at?: string | null;
  hours?: { weekday: number; opens_at: string; closes_at: string }[];
  cloud_binding?: CloudBindingSummary };
type Agent = { id: string; name: string; is_simulated: boolean };
type PsnAccount = { id: string; label?: string; agent_id: string; owner_user_id?: string | null; status: string };
type Dev = { id: string; agent_id: string; manufacturer: string; model: string; device_identifier?: string; identifier?: string; input_port?: string; used_by_console: string | null; authorized?: boolean };
type Diagnostic = { id: string; status: 'queued' | 'running' | 'cancelling' | 'cancelled' | 'completed' | 'failed'; test_type?: string; error?: string; results: { test_type: string; result: string; message: string }[] };

const ROUTE_HINT: Record<string, string> = {
  lan: 'O PC do agente fica na mesma rede (de preferência no cabo) que o console. Menor atraso; liga o console pela rede.',
  internet_psn: 'O agente conecta ao console pela PSN, sem abrir portas. O agente precisa estar logado na conta PSN do console.',
  internet_port_forward: 'O agente conecta pelo IP público do roteador do console. Exige redirecionar as portas do Remote Play no roteador.',
};

const TEST_DETAILS: Record<string, [string, string]> = {
  discover: ['Localiza o console pela rota configurada.', 'Console desligado ou identificação incorreta.'],
  pair: ['Registra o agente para uso remoto.', 'Código expirado ou uso remoto desativado no console.'],
  connection: ['Tenta iniciar a conexão com o console.', 'Console indisponível, rota, pareamento ou autenticação incorretos.'],
  video_audio: ['Verifica se o adaptador recebe vídeo e áudio.', 'Conexão ainda indisponível ou captura incompatível.'],
  controls: ['Valida o canal de comandos do controle.', 'Dispositivo de entrada não associado ou sem permissão.'],
  heartbeat: ['Verifica se o agente está acessível.', 'Agente offline ou credenciais inválidas.'],
  latency: ['Consulta uma medição de latência disponível.', 'A medição pode exigir uma sessão ativa.'],
  psn_auth: ['Verifica a autenticação da conta PSN configurada para a rota pela internet.', 'Login Sony expirado ou agente sem acesso à PSN.'],
};
const RESULT_PT: Record<string, string> = { passed: 'aprovado', failed: 'falhou', inconclusive: 'inconclusivo', not_available: 'não disponível' };
const DIAGNOSTIC_KIND: Record<string, 'ok' | 'fail' | 'warn' | 'skip'> = { passed: 'ok', failed: 'fail', inconclusive: 'warn', not_available: 'skip' };
const ACTIVE_SESSION_DIAGNOSTIC_MSG =
  'O teste não foi executado porque há uma sessão de jogo em andamento neste console. Aguarde a sessão terminar para testar depois.';

const PLATFORMS = ['PS5', 'PS4', 'XBOX_SERIES', 'XBOX_ONE', 'SWITCH'];
const EMPTY_WINDOW = { game_id: '', starts_at: '', ends_at: '' };
const localInput = (value?: string | null) => value ? new Date(Date.parse(value) - 10800000).toISOString().slice(0, 16) : '';

/** Aba ativa do assistente de console (null = layout antigo em seções recolhíveis). */
const ActiveTab = createContext<string | null>(null);

function ConsoleSection({ group, title, summary, children }: { group: string; title: string; summary: string; children: React.ReactNode }) {
  const active = useContext(ActiveTab);
  if (active !== null) return active === title ? <div className="admin-wizard-panel" role="tabpanel" aria-label={title}>
    {summary && <div className="admin-wizard-status"><span className="pill">{summary}</span></div>}
    <div className="stack">{children}</div>
  </div> : null;
  return <details className="card console-section" name={group}>
    <summary><strong>{title}</strong><span className="pill">{summary}</span></summary>
    <div className="stack console-section-content">{children}</div>
  </details>;
}

function ConnectionSwitch({ label, help, checked, onChange }: {
  label: string; help: string; checked: boolean; onChange: (checked: boolean) => void;
}) {
  return <div className="console-toggle">
    <label className={switchStyles.switchRow}>
      <input type="checkbox" role="switch" className={`switch ${switchStyles.toggle}`} checked={checked} onChange={(e) => onChange(e.target.checked)} />{label}
    </label>
    <FieldHelp text={help} />
  </div>;
}

function LanConsolePicker({ consoleId, agentId, address, label, help, onSelect }: {
  consoleId: string; agentId: string; address: string; label: string; help: string;
  onSelect: (address: string) => void;
}) {
  const [devices, setDevices] = useState<{ address: string; name: string }[] | null>(null);
  const { run, msg, busy } = useAction();
  return <div className="console-lan-picker">
    <div className="field-label"><span>{label}</span><FieldHelp text={help} /></div>
    {msg}
    <div><BusyButton busy={busy} busyLabel="Pesquisando…" className="btn sm" disabled={!agentId || busy} onClick={() => void run(async () => {
      setDevices(null);
      setDevices(await post(`/admin/consoles/${consoleId}/discover-lan`, { agent_id: agentId }));
    })}>Pesquisar consoles na rede local</BusyButton></div>
    {devices && (devices.length ? <Field label="Consoles encontrados">
      <select value={devices.some((device) => device.address === address) ? address : ''} onChange={(e) => { if (e.target.value) onSelect(e.target.value); }}>
        <option value="">Selecione para preencher o IP</option>
        {devices.map(({ address, name }) => <option value={address} key={address}>{name ? `${name} · ${address}` : address}</option>)}
      </select>
    </Field> : <p className="small muted">Nenhum console respondeu ao agente na rede local.</p>)}
  </div>;
}

function ConsoleDateTime({ label, value, min, onChange }: {
  label: string; value: string; min?: string; onChange: (value: string) => void;
}) {
  const [date = '', time = ''] = value.split('T');
  return <div className="grid2">
    <DateFilter label={`Data ${label}`} value={date} min={min?.split('T')[0]} onChange={(next) => onChange(`${next}T${time}`)} />
    <Field label={`Hora ${label}`} required><input type="time" required value={time} onChange={(e) => onChange(`${date}T${e.target.value}`)} /></Field>
  </div>;
}

function formatAssignmentError(error: unknown): string {
  const apiError = error as Partial<ApiError>;
  const message = safeErrorMessage(error, 'Não foi possível vincular o jogo.');
  const fields = apiError.fields && Object.keys(apiError.fields).length
    ? ' Corrija: ' + Object.entries(apiError.fields).map(([k, v]) => `${FIELD_LABELS[k] || k} (${String(v).replace(/^Valor inválido\.?$/, 'valor inválido ou não preenchido').replace(/^Campo obrigatório\.?$/, 'obrigatório')})`).join(' · ') + '.'
    : '';
  return message + fields;
}

function ConsoleWindows({ c, group, onChange }: { c: AdminConsole; group: string; onChange: () => void }) {
  const { me } = useAuth();
  const [confirm, confirmDialog] = useConfirm();
  const [window, setWindow] = useState(EMPTY_WINDOW);
  // Remonta o formulário após salvar: zera o estado "tocado" dos campos obrigatórios.
  const [formKey, setFormKey] = useState(0);
  const [linking, setLinking] = useState(false);
  const [linkError, setLinkError] = useState<string | null>(null);
  const [registeringGame, setRegisteringGame] = useState<PendingInstalledGame | null>(null);
  const [now] = useState(() => new Date().toISOString());
  const games = useApi<{ id: string; title: string; platform_codes: string[] }[]>('/admin/games');
  const assignments = useApi<{ id: string; game_id: string; game_title: string; starts_at: string; ends_at: string; detection_approved: boolean }[]>(`/admin/assignments?console_id=${c.id}&date_from=${now}`, 5000);
  useDetectionRefresh(c.id, assignments.reload);
  const { run, msg, busy } = useAction();
  useEffect(() => { setLinkError(null); }, [c.id]);
  // PS5 pela conta PlayStation: só os jogos instalados (e cadastrados) podem ser vinculados.
  const accountId = c.platform_code === 'PS5' ? c.connection.psn_account_id ?? null : null;
  const inventory = useApi<Inventory>(accountId ? `/admin/psn-accounts/${accountId}/games?console_id=${c.id}` : null);
  useEffect(() => {
    if (accountId) void inventory.reload();
  }, [accountId, c.connection.version, c.cloud_binding?.revision, inventory.reload]);
  // Falha ao ler a lista (exceto flag desligada = 404) não libera o catálogo inteiro: vincula só com lista válida.
  const { restricted, failed, expired, installed } = linkState(accountId, inventory.data, inventory.error);
  const canDelete = !!me?.roles.some((role) => role === 'admin' || role === 'superadmin') &&
    me.permission_overrides?.['level:admin'] !== false && me.permission_overrides?.['menu:agenda'] !== false &&
    me.permission_overrides?.['action:DELETE:/admin/assignments/{aid}'] !== false;
  const validWindow = window.starts_at.length === 16 && window.ends_at.length === 16 && window.starts_at < window.ends_at;
  const ownerOnlyLinks = Boolean(c.owner_user_id && c.owner_active !== false);   // só o proprietário cria vínculo
  return <ConsoleSection group={group} title="Vínculo de jogos" summary={assignments.data?.length ? `${assignments.data.length} vínculo(s)` : 'Sem vínculos'}>
    {c.platform_code === 'PS5' && <Alert inline kind="info">1. Vincule o jogo. 2. Em Detectar jogo no console, detecte e aprove o reconhecimento.
      3. Libere o console. Aguardando detecção: o vínculo não libera reservas; pela PSN, o jogo também precisa constar no inventário recente.</Alert>}
    {confirmDialog}
    {msg}
    {accountId && (inventory.data || failed) && <InstalledGames scope="admin" accountId={accountId} readOnly={Boolean(c.owner_user_id)}
      inventory={inventory.data ?? { result: 'unavailable', games: [], pending: [] }} consoleId={c.id}
      allGames={(games.data ?? []).filter((g) => g.platform_codes.includes(c.platform_code))}
      onRegister={(item) => setRegisteringGame(item)}
      onRefreshed={async () => { await Promise.all([inventory.reload(), games.reload()]); }} />}
    {registeringGame && accountId && <InstalledGameRegisterModal
      accountId={accountId}
      consoleId={c.id}
      consolePlatform={c.platform_code}
      code={registeringGame.code}
      name={registeringGame.name}
      coverUrl={registeringGame.cover_url}
      existing={(games.data ?? []).filter((g) => g.platform_codes.includes(c.platform_code))}
      onClose={() => setRegisteringGame(null)}
      onDone={async () => { await Promise.all([inventory.reload(), games.reload()]); onChange(); }} />}
    {ownerOnlyLinks && <Alert inline kind="info">Console de proprietário: somente o proprietário cria vínculos. A equipe pode cancelar ou excluir.</Alert>}
    <fieldset disabled={ownerOnlyLinks} className="owner-readonly-fieldset"><form key={formKey} className="stack" onSubmit={async (e) => {
      e.preventDefault();
      if (!validWindow || linking) return;
      setLinking(true);
      setLinkError(null);
      try {
        await post('/admin/assignments', { console_id: c.id, game_id: window.game_id,
          starts_at: fromLocalInput(window.starts_at), ends_at: fromLocalInput(window.ends_at) });
        setWindow(EMPTY_WINDOW);
        setFormKey((k) => k + 1);
        void assignments.reload();
        onChange();
        void run(async () => {}, c.platform_code === 'PS5'
          ? 'Jogo vinculado. Confira a detecção e a aprovação em Detectar jogo no console antes de liberar ao jogador.'
          : 'Jogo vinculado.');
      } catch (error) {
        setLinkError(formatAssignmentError(error));
      } finally {
        setLinking(false);
      }
    }}>
      <div className="stack">
        <Field label="Jogo" required><select required value={window.game_id} onChange={(e) => setWindow({ ...window, game_id: e.target.value })}>
          <option value="">Selecione</option>{restricted
            ? installed.map((g) => <option key={g.id} value={g.id}>{g.title}{g.detected ? '' : ' (Instalado no PS5 - ainda sem detecção neste console)'}</option>)
            : games.data?.filter((g) => g.platform_codes.includes(c.platform_code)).map((g) => <option key={g.id} value={g.id}>{g.title}</option>)}
        </select></Field>
        {failed && <Alert inline kind="warn">Não foi possível ler a lista de jogos instalados. Atualize a página ou tente de novo em instantes.</Alert>}
        {restricted && !failed && installed.length === 0 && <p className="small muted" style={{ margin: 0 }}>Nenhum jogo instalado e cadastrado para vincular. {expired ? 'Atualize a lista abaixo.' : 'Cadastre os jogos instalados sem cadastro abaixo.'}</p>}
        <ConsoleDateTime label="inicial" value={window.starts_at} onChange={(starts_at) => setWindow({ ...window, starts_at })} />
        <ConsoleDateTime label="final" value={window.ends_at} min={window.starts_at || undefined} onChange={(ends_at) => setWindow({ ...window, ends_at })} />
      </div>
      <div><BusyButton type="submit" busy={linking} busyLabel="Vinculando…" className="btn primary" disabled={busy || linking || !window.game_id || !validWindow || (restricted && expired)}>Vincular jogo</BusyButton></div>
      {linkError && <Alert inline kind="error">{linkError}</Alert>}
    </form></fieldset>
    <DataTable rows={assignments.data} error={assignments.error?.message ?? games.error?.message} empty="Nenhum vínculo na agenda."
      cols={[[ 'Jogo', (r) => <>{r.game_title}{c.platform_code === 'PS5' && <small className="muted"> · {r.detection_approved ? 'Detecção aprovada' : 'Aguardando detecção'}</small>}</> ], ['Início', (r) => dateTime(r.starts_at)], ['Fim', (r) => dateTime(r.ends_at)],
        ['Ações', (r) => canDelete && <DropdownActions label={`Ações do vínculo de ${r.game_title} no console ${c.name}`} disabled={busy || linking} actions={[{ id: 'delete', label: 'Excluir vínculo', execute: async () => {
            if (!await confirm({ title: 'Excluir vínculo de jogo', danger: true, confirm: 'Excluir vínculo',
              message: <>Excluir o vínculo de <strong>{r.game_title}</strong> no console <strong>{c.name}</strong> ({c.code}),
                de {dateTime(r.starts_at)} até {dateTime(r.ends_at)}? O jogo, o console e o histórico serão preservados.</> })) return;
            void run(async () => {
              await del(`/admin/assignments/${r.id}`, { reason: 'Exclusão de vínculo pelo editor do console.' });
              void assignments.reload();
              onChange();
            }, 'Vínculo excluído.');
          } }]} />]]} />
  </ConsoleSection>;
}

export function ConsoleEditor({ c, onChange, onDelete, onSelectTab, onboarding = false, publication = true }: {
  c: AdminConsole; onChange: () => void; onDelete?: () => void; onSelectTab?: (title: string) => void; onboarding?: boolean; publication?: boolean;
}) {
  const { me } = useAuth();
  const features = useFeatures();
  const enabled = features?.ps5_psn_enabled === true;
  const psappLinkEnabled = features?.psapp_link_enabled === true;
  const methods = useApi<Method[]>(`/admin/connection-methods?platform=${c.platform_code}`).data;
  const agents = useApi<Agent[]>('/admin/agents').data;
  const psnAccounts = useApi<PsnAccount[]>('/admin/psn-accounts').data;
  const caps = useApi<Dev[]>('/admin/capture-devices').data;
  const ctls = useApi<Dev[]>('/admin/control-adapters').data;
  const [cfg, setCfg] = useState<Record<string, unknown>>({});
  const group = useId();
  const pinId = useId();
  const [basic, setBasic] = useState<ConsoleDataValue>(() => ({ platform_code: c.platform_code, name: c.name, model: c.model ?? '', serial_number: c.serial_number || '', location: c.location ?? '', description: c.description ?? '' }));
  const [savedBasic, setSavedBasic] = useState<ConsoleDataValue>(basic);
  const basicDirty = (Object.keys(basic) as (keyof ConsoleDataValue)[]).some((key) => basic[key] !== savedBasic[key]);
  const [pairCode, setPairCode] = useState('');
  const [rePair, setRePair] = useState(false);
  const [runId, setRunId] = useState<string>();
  const [requestedTest, setRequestedTest] = useState<string>();
  const [cancelRequested, setCancelRequested] = useState(false);
  const [cancelError, setCancelError] = useState<string>();
  const [finishedRun, setFinishedRun] = useState<Diagnostic>();
  const [showResult, setShowResult] = useState(false);   // a janela fica aberta com o resultado até a pessoa fechar
  const [sending, setSending] = useState<'' | 'tests' | 'clear'>('');
  const [diagNotice, setDiagNotice] = useState<{ kind: 'warn' | 'error'; text: string }>();
  const batch = useApi<Diagnostic>(runId ? `/admin/consoles/${c.id}/diagnostic-runs/${runId}` : null, 2500);
  const activeRun = batch.data?.id === runId ? batch.data : null;
  const [statusReason, setStatusReason] = useState('');
  const [hours, setHours] = useState(c.hours || []);
  const [since] = useState(() => new Date().toISOString());
  const calendar = useApi<{ id: string; game_title: string; starts_at: string; ends_at: string }[]>(`/admin/assignments?console_id=${c.id}&date_from=${since}`);
  const [connecting, setConnecting] = useState(false);
  const { run, msg, busy } = useAction();
  const [refunding, setRefunding] = useState(false);
  /** Avisa (nunca publica) quando há jogo detectado neste console que ainda não foi publicado no catálogo. */
  const warnUnpublished = async () => {
    try {
      const data = await get<{ games: { title: string; game_status?: string | null; title_id?: string | null; detected_at?: string | null; detection_approved_at?: string | null }[] }>(`/admin/consoles/${c.id}/launch-scripts`);
      const notice = unpublishedGameNotice(unpublishedDetectedTitles(data.games), canStaffPublishGames(me), unpublishedAwaitingApproval(data.games));
      if (notice) toast('warn', notice, unpublishedToastKey(c.id));
    } catch { /* aviso é só informativo */ }
  };
  const [sure, confirmation] = useConfirm();
  const seesMoney = useSeesMoney();
  const [opening, setOpening] = useState(() => {
    const [startDate = '', startTime = ''] = localInput(c.operating_starts_at).split('T');
    const [endDate = '', endTime = ''] = localInput(c.operating_ends_at).split('T');
    return { startDate, startTime, endDate, endTime };
  });
  const openingStart = opening.startDate && opening.startTime ? `${opening.startDate}T${opening.startTime}` : '';
  const openingEnd = opening.endDate && opening.endTime ? `${opening.endDate}T${opening.endTime}` : '';
  const openingValid = !Object.values(opening).some(Boolean) || Boolean(openingStart && openingEnd && openingStart < openingEnd);
  useEffect(() => {
    setDiagNotice(undefined);
    setPairCode('');
    setRePair(false);
  }, [c.id]);
  useEffect(() => {
    if (!activeRun || !['completed', 'failed', 'cancelled'].includes(activeRun.status)) return;
    setFinishedRun(activeRun);
    setShowResult(true);
    if (activeRun.status === 'cancelled' && activeRun.results.length === 0) {
      setDiagNotice({
        kind: 'warn',
        text: activeRun.error || 'O teste não foi executado porque o pedido foi cancelado antes de iniciar. Se houver uma sessão de jogo em andamento, aguarde a sessão terminar para testar depois.',
      });
    } else if (activeRun.status === 'failed') {
      setDiagNotice({
        kind: 'error',
        text: activeRun.error ?? 'Diagnóstico interrompido.',
      });
    }
    setRunId(undefined);
    setCancelRequested(false);
    onChange();
  }, [activeRun, onChange]);
  useEffect(() => {
    const x = c.connection;
    setCfg({ method: x.method, agent_id: x.agent_id || c.owner_onboarding_agent_id || '', internal_host: x.internal_host || '', console_identifier: x.console_identifier || '', discovery_mode: x.discovery_mode,
      network_route: x.network_route || 'lan', public_host: x.public_host || '', public_port: x.public_port || '',
      resolution: x.resolution, fps: x.fps, codec: x.codec, bitrate_kbps: x.bitrate_kbps, low_latency: x.low_latency, audio_enabled: x.audio_enabled,
      capture_device_id: x.capture_device_id || '', control_adapter_id: x.control_adapter_id || '', video_encoder: x.video_encoder || '', capture_color_space: x.capture_color_space || '',
      psn_account_id: x.psn_account_id || (x.method === 'remote_play_native' && (x.network_route || 'lan') === 'lan'
        ? '' : c.owner_requested_psn_account_id || ''), psn_device_uid: x.psn_device_uid || '',
      standby_after_session: x.standby_after_session ?? true, keep_awake_minutes: x.keep_awake_minutes ?? 15, reason: '' });
  }, [c]);
  const m = String(cfg.method || 'unconfigured');
  const selectionContext = `${c.id}/${c.platform_code}/${m}/${cfg.network_route}/${cfg.psn_account_id}/${cfg.agent_id}`;
  const savedContext = `${c.id}/${c.platform_code}/${c.connection.method}/${c.connection.network_route || 'lan'}/${c.connection.psn_account_id || c.owner_requested_psn_account_id || ''}/${c.connection.agent_id || c.owner_onboarding_agent_id || ''}`;
  const [optionId, selectOption, savedSelection] = useNativeSelection(selectionContext, String(c.connection.ps5_selection_id || ''), savedContext);
  const [cloudOptionId, setCloudOptionId] = useState('');
  const [cloudConfirmed, setCloudConfirmed] = useState(false);
  const [discovering, setDiscovering] = useState(false);
  const [linking, setLinking] = useState(false);
  const [cloudFocusSeq, setCloudFocusSeq] = useState(0);
  useEffect(() => { setCloudOptionId(''); setCloudConfirmed(false); }, [selectionContext]);
  const goToCloudBinding = () => {
    onSelectTab?.('Método de conexão e transmissão');
    setCloudFocusSeq((n) => n + 1);
  };
  const hasUnsavedCloudContext = String(cfg.agent_id || '') !== String(c.connection.agent_id || c.owner_onboarding_agent_id || '')
    || String(cfg.psn_account_id || '') !== String(c.connection.psn_account_id || c.owner_requested_psn_account_id || '');
  const needsOption = enabled && c.platform_code === 'PS5' && m === 'remote_play_native' && cfg.network_route === 'internet_psn';
  const savedMethod = c.connection.method;
  const queueDiagnostic = (test_type?: string) => {
    if (c.active_session) {
      setFinishedRun(undefined);
      setDiagNotice({ kind: 'warn', text: ACTIVE_SESSION_DIAGNOSTIC_MSG });
      return;
    }
    setDiagNotice(undefined);
    return run(async () => {
      setSending(test_type ? '' : 'tests');
      try {
        const code = pinLocked ? null : (pairCode || null);
        const job = await post<{ id: string }>(`/admin/consoles/${c.id}/diagnostic-runs`, { code, test_type });
        setRequestedTest(test_type);
        setCancelError(undefined);
        setFinishedRun(undefined);
        setRunId(job.id);
      } catch (error) {
        const message = safeErrorMessage(error, 'Não foi possível iniciar o diagnóstico. Verifique sua conexão e tente novamente.');
        setDiagNotice({ kind: 'error', text: message });
        throw error;
      } finally { setSending(''); }
    });
  };
  const savedRoute = c.connection.network_route || 'lan';
  const effectiveRoute = m === 'remote_play_chiaki' || m === 'remote_play_native' ? cfg.network_route : 'lan';
  const effectiveAccount = m === 'remote_play_native' && (effectiveRoute === 'lan' || effectiveRoute === 'internet_psn') ? cfg.psn_account_id : null;
  const warnMissingPs5 = needsOption && needsPs5SelectionWarning(c.platform_code,
    { agent_id: c.connection.agent_id, psn_account_id: c.connection.psn_account_id, network_route: savedRoute },
    { agent_id: cfg.agent_id, psn_account_id: effectiveAccount, network_route: effectiveRoute },
    Boolean(optionId || savedSelection));
  const warnPsnToLan = c.platform_code === 'PS5' && savedMethod === 'remote_play_native'
    && savedRoute === 'internet_psn' && m === 'remote_play_native' && effectiveRoute === 'lan';
  const usesPsn = savedRoute === 'internet_psn';
  const nativePsnRoute = savedMethod === 'remote_play_native' && usesPsn;
  const needsPin = savedMethod === 'remote_play_direct' ||
    (savedMethod === 'remote_play_native' && savedRoute === 'lan') ||
    (savedMethod === 'remote_play_chiaki' && !usesPsn);
  const paired = c.pairing?.status !== 'revoked' && (
    c.pairing?.status === 'paired' ||
    c.connection.connection_status === 'online' ||
    Boolean(c.connection.validated_at) ||
    Boolean(c.tests?.some((t) => t.test_type === 'connection' && t.result === 'passed'))
  );
  const pinLocked = needsPin && paired && !rePair;
  const pinRequired = needsPin && (!paired || rePair);
  const testsDisabled = busy || Boolean(runId) || savedMethod === 'unconfigured' || (pinRequired && pairCode.length !== 8);
  const ownerReadOnly = Boolean(c.owner_user_id);   // card 396: cadastro do proprietário só leitura (a equipe: agente e manutenção)
  const canSetOwnerAgent = Boolean(c.owner_user_id && !c.is_published && me?.roles.includes('superadmin'));
  const info = methods?.find((x) => x.method === m);
  const set = (k: string, v: unknown) => setCfg({ ...cfg, [k]: v });
  const save = () => run(async () => {
    setLinking(true);
    try { await saveConnection(); } finally { setLinking(false); }
  }, 'Configuração salva. Execute os testes para validar novamente.');
  const saveConnection = async () => {
    const body: Record<string, unknown> = { ...cfg, fps: Number(cfg.fps), bitrate_kbps: Number(cfg.bitrate_kbps), public_port: cfg.public_port ? Number(cfg.public_port) : null };
    if (body.method !== 'remote_play_chiaki' && body.method !== 'remote_play_native') body.network_route = 'lan';
    body.keep_awake_minutes = Number(body.keep_awake_minutes);
    if (!body.psn_account_id) body.psn_account_id = null;
    if (c.platform_code === 'PS4' && body.method === 'remote_play_native') body.psn_device_uid = null;
    for (const k of ['agent_id', 'capture_device_id', 'control_adapter_id', 'internal_host', 'console_identifier', 'video_encoder', 'capture_color_space', 'public_host']) if (!body[k]) body[k] = null;
    const payload = enabled && m === 'remote_play_native' ? nativePayload(c.platform_code, { ...body, ps5_selection_id: savedSelection }, optionId) : body;
    Object.assign(payload, unifiedCloudFields({ optionId: cloudOptionId, confirmed: cloudConfirmed }));
    if (enabled) payload.expected_version = c.connection.version;
    try {
      await put(`/admin/consoles/${c.id}/connection`, payload);
    } catch (error) {
      if (needsOption) selectOption('');
      setCloudOptionId('');
      setCloudConfirmed(false);
      throw error;
    }
    setCloudOptionId('');
    setCloudConfirmed(false);
    onChange();
    void warnUnpublished();
  };
  const connect = async (send: () => Promise<void>) => {
    setConnecting(true);
    try { await send(); } finally { setConnecting(false); }
  };
  const unlinkPsn = async () => {
    const confirmed = await sure({
      title: 'Desvincular conta PSN',
      message: `A conexão de ${c.code} será desativada e precisará ser configurada e validada novamente. A conta permanece cadastrada em Contas PSN.`,
      confirm: 'Desvincular',
      danger: true,
    });
    if (!confirmed) return;
    await run(() => connect(async () => {
      await put(`/admin/consoles/${c.id}/connection`, {
        method: 'unconfigured', agent_id: c.connection.agent_id, reason: 'Conta PSN desvinculada no painel',
      });
      onChange();
    }), 'Conta PSN desvinculada deste console.');
  };
  const streamToggles = <>
    <ConnectionSwitch label="Perfil de baixa latência" help="Prioriza resposta rápida aos comandos durante o jogo."
      checked={!!cfg.low_latency} onChange={(checked) => set('low_latency', checked)} />
    <ConnectionSwitch label="Áudio" help="Ativa o canal de som do console na transmissão."
      checked={!!cfg.audio_enabled} onChange={(checked) => set('audio_enabled', checked)} />
  </>;
  const nativeForm = enabled && m === 'remote_play_native';
  const nativeLegacy = !enabled && m === 'remote_play_native';
  const flag = (v: unknown) => (v ? <span className="pill green">validado</span> : <span className="pill red">não validado</span>);
  const cloudBanner = c.platform_code === 'PS5'
    ? cloudMissingBanner(c.cloud_binding, { scope: 'admin', psappLinkEnabled, method: savedMethod })
    : null;
  return (
    <div className="stack">
      <BusyOverlay active={connecting} level={3} title="Salvando conexão" message="Salvando a conexão do console…" stalledHref={null} stalledMessage="O pedido continua em andamento. Recarregue a página e confira antes de tentar de novo." />
      {confirmation}
      {msg}
      {/* Fora das seções: o assistente desmonta a seção inativa e o bloqueio sumiria junto. */}
      <BusyOverlay active={linking} level={3} title="Salvando conexão" message="Salvando a conexão do console…" stalledHref={null} stalledMessage="O pedido continua em andamento. Recarregue a página e confira a conexão antes de tentar de novo." />
      {cloudBanner && (
        <Alert inline kind="warn">
          <div className="spread" style={{ gap: 8, flexWrap: 'wrap', alignItems: 'center' }}>
            <span><b>{cloudBanner.title}:</b> {cloudBanner.text}</span>
            {!c.is_published && (
              <button type="button" className="btn sm primary" onClick={goToCloudBinding}>
                Ir para Conexão e transmissão
              </button>
            )}
          </div>
        </Alert>
      )}
      <ConsoleSection group={group} title="Dados do console" summary="">
        <fieldset disabled={ownerReadOnly} className="owner-readonly-fieldset">
        <ConsoleDataFields value={basic} onChange={setBasic} platforms={PLATFORMS} />
        {!ownerReadOnly && <ConsoleFormFooter dirty={basicDirty} busy={busy} canSave={basic.name.trim().length >= 2} onCancel={() => setBasic(savedBasic)}
          onSave={() => void run(async () => {
            await patch(`/admin/consoles/${c.id}`, { ...basic, name: basic.name.trim(), serial_number: basic.serial_number || null });
            setSavedBasic({ ...basic, name: basic.name.trim() });
            setBasic({ ...basic, name: basic.name.trim() });
            onChange();
            void warnUnpublished();
          }, 'Dados salvos.')} />}
        </fieldset>
      </ConsoleSection>

      <ConsoleSection group={group} title="Método de conexão e transmissão" summary={savedMethod === 'unconfigured' ? 'Não configurado' : 'Configurado'}>
        {ownerReadOnly && <Alert inline kind="info"><span>Console de proprietário: a conexão e a transmissão são configuradas por ele. A equipe só escolhe o agente
          {c.owner_onboarding_agent_id ? '' : ' (este console ainda não tem agente)'} e pode colocar o console em manutenção.</span></Alert>}
        {canSetOwnerAgent && <Field label="Agente autorizado para o proprietário" help="Agente que o proprietário pode selecionar durante o cadastro.">
          <select disabled={busy} value={c.owner_onboarding_agent_id ?? ''} onChange={(e) => {
            const agent_id = e.target.value;
            if (agent_id) void run(() => connect(async () => {
              await put(`/admin/console-onboardings/${c.id}/owner-agent`, { agent_id }); onChange();
            }), 'Agente autorizado.');
          }}>
            <option value="">Selecione</option>{agents?.filter((agent) => !agent.is_simulated).map((a) => <option key={a.id} value={a.id}>{a.name}</option>)}
          </select>
        </Field>}
        <fieldset disabled={ownerReadOnly} className="owner-readonly-fieldset">
        
        <Field label="Método (obrigatório)" help="Define a integração usada para transmitir vídeo e enviar comandos ao console."><select value={m} onChange={(e) => set('method', e.target.value)}>
          {visibleConnectionMethods(methods, savedMethod).map((x) => <option key={x.method} value={x.method} disabled={!x.applicable}>{x.label}{!x.applicable ? ' — não aplicável a esta plataforma' : ''}</option>)}</select></Field>
        {m === 'remote_play_chiaki' && cfg.network_route !== 'lan' && <Alert inline kind="warn"><span><b>Console em outra rede (pela internet):</b> mais atraso e menos estabilidade que na rede local;
          ligar o console do modo de repouso pode não funcionar; o PS4 deve ficar em modo de repouso com "Permanecer conectado à Internet" ativo. Indicado para testes — para clientes, prefira um agente na mesma rede do console.</span></Alert>}
        {info && <Alert inline key={m} kind={info.status === 'simulated' ? 'warn' : 'info'}><span><b>{info.label}</b> · {info.operational ? 'operacional' : 'NÃO validado com hardware'}<br />{info.guide}</span></Alert>}
        {m !== 'unconfigured' && <div className="grid3">
          <Field label="Agente local / PC host" help="PC que executa o agente e se conecta ao console."><select value={String(cfg.agent_id)} onChange={(e) => set('agent_id', e.target.value)}><option value="">Selecione</option>
            {agents?.filter((a) => (m === 'simulated') === a.is_simulated).map((a) => <option key={a.id} value={a.id}>{a.name}</option>)}</select></Field>
          {!cfg.agent_id && m !== 'simulated' && <p className="small muted console-connection-hint">Selecione o agente local para habilitar os campos de conexão.</p>}
          <fieldset className="grid3 console-fields console-connection-fields" disabled={!cfg.agent_id && m !== 'simulated'}>
          {m === 'remote_play_chiaki' && <>
            <Field label="Rota de rede (onde o console está)" help="Especifica se o acesso ocorre na rede local ou pela internet." hint={ROUTE_HINT[String(cfg.network_route)]}>
              <select value={String(cfg.network_route)} onChange={(e) => setCfg({ ...cfg, network_route: e.target.value, ...(e.target.value !== 'lan' ? { discovery_mode: 'manual' } : {}) })}>
                <option value="lan">Mesma rede do agente (recomendado)</option>
                <option value="internet_psn">Outra rede — pela internet via PSN</option>
                <option value="internet_port_forward">Outra rede — pela internet com portas abertas</option></select></Field>
            {cfg.network_route === 'lan' && <>
              <Field label="Descoberta" help="Escolhe como localizar o console na rede local."><select value={String(cfg.discovery_mode)} onChange={(e) => set('discovery_mode', e.target.value)}><option value="manual">IP/hostname manual</option><option value="lan_discovery">Descoberta na LAN</option></select></Field>
              <LanConsolePicker key={String(cfg.agent_id)} consoleId={c.id} agentId={String(cfg.agent_id || '')}
              address={String(cfg.internal_host || '')} label="IP / hostname interno" help="Endereço do console na rede privada."
              onSelect={(address) => setCfg({ ...cfg, internal_host: address, discovery_mode: 'manual' })} />
            </>}
            {cfg.network_route === 'internet_port_forward' && <>
              <Field label="IP público ou DDNS do roteador do console" help="Endereço público pelo qual o agente alcança o roteador." required><input maxLength={253} value={String(cfg.public_host)} onChange={(e) => set('public_host', e.target.value)} placeholder="meuconsole.ddns.net" /></Field>
              <Field label="Porta base do Remote Play" help="Porta inicial usada para o acesso pela internet." hint="Padrão 9295 (portas 9295–9304 redirecionadas para o console)"><input type="number" min={1} max={65535} value={String(cfg.public_port)} onChange={(e) => set('public_port', e.target.value)} placeholder="9295" /></Field>
            </>}
            <Field label="Identificação do console" help="Nome ou identificador usado pelo agente para localizar o console." required={cfg.network_route === 'internet_psn'} hint={cfg.network_route === 'internet_psn' ? 'Nome/ID do console registrado na conta PSN do agente' : undefined}>
              <input maxLength={120} value={String(cfg.console_identifier)} onChange={(e) => set('console_identifier', e.target.value)} /></Field>
          </>}
          {m === 'remote_play_direct' && <>
            <LanConsolePicker key={String(cfg.agent_id)} consoleId={c.id} agentId={String(cfg.agent_id || '')}
              address={String(cfg.internal_host || '')} label="IP do console na rede local" help="Pesquise e selecione o console na rede do agente."
              onSelect={(address) => setCfg({ ...cfg, internal_host: address, discovery_mode: 'manual' })} />
            <Field label="Identificação do console" help="Nome ou identificador usado pelo agente para localizar o console." required hint='Mesmo nome usado em "consoles" no config.json do agente (ex.: PS4-118).'>
              <input maxLength={120} value={String(cfg.console_identifier)} onChange={(e) => set('console_identifier', e.target.value)} /></Field>
          </>}
          {nativeForm && <NativeConnection platform={c.platform_code} consoleId={c.id} scope="admin" toggles={streamToggles}
            value={{ ...cfg, ps5_selection_id: savedSelection, ps5_display_name: c.connection.ps5_display_name }} set={set} accountId={String(cfg.psn_account_id || '')} optionId={optionId} onSelect={selectOption}
            cloudOptionId={cloudOptionId} onSelectCloud={setCloudOptionId} cloudConfirmed={cloudConfirmed} onConfirmCloud={setCloudConfirmed}
            onDiscoveringChange={setDiscovering}
            accounts={psnAccounts?.filter(a => a.agent_id === cfg.agent_id && a.status === 'linked' && (a.owner_user_id ?? null) === (c.owner_user_id ?? null)) ?? []}
            lanPicker={<LanConsolePicker key={String(cfg.agent_id)} consoleId={c.id} agentId={String(cfg.agent_id || '')}
              address={String(cfg.internal_host || '')} label="IP / hostname LAN do console" help="Endereço do console na mesma rede do agente."
              onSelect={address => setCfg({ ...cfg, internal_host: address, discovery_mode: 'manual' })} />} />}
          {m === 'remote_play_native' && !enabled && <>
            <Field label="Rota de rede" help="Escolhe o acesso direto pela LAN ou via conta PSN."><select value={String(cfg.network_route || 'lan')} onChange={(e) => set('network_route', e.target.value)}>
              <option value="lan">Mesma rede (LAN)</option>
              <option value="internet_psn" disabled={c.platform_code !== 'PS4'}>Outra rede (PSN) — PS4</option>
            </select></Field>
            <Field label="Identificação do console" help={c.platform_code === 'PS5' ? 'Identificação local do console PS5.' : 'Identificação local do console. Pela PSN, o acesso é feito ao PS4 principal da conta vinculada.'}>
              <input maxLength={120} value={String(cfg.console_identifier || '')} onChange={(e) => set('console_identifier', e.target.value)} />
            </Field>
            {cfg.network_route === 'lan' ? <>
              <LanConsolePicker key={String(cfg.agent_id)} consoleId={c.id} agentId={String(cfg.agent_id || '')}
              address={String(cfg.internal_host || '')} label="IP / hostname LAN do console" help="Endereço do console na mesma rede do agente."
              onSelect={(address) => setCfg({ ...cfg, internal_host: address, discovery_mode: 'manual' })} />
              <Field label="Conta PSN do console" help="A conta escolhida precisa estar logada no console."><select value={String(cfg.psn_account_id || '')} onChange={(e) => set('psn_account_id', e.target.value)}>
                <option value="">Seleção automática (comportamento atual)</option>
                {psnAccounts?.filter((a) => a.agent_id === cfg.agent_id && a.status === 'linked' &&
                  (a.owner_user_id ?? null) === (c.owner_user_id ?? null)).map((a) => <option key={a.id} value={a.id}>{a.label ?? 'Conta PSN vinculada'}</option>)}
              </select></Field>
            </> : <>
              <Field label="Conta PSN vinculada" help={c.platform_code === 'PS5' ? 'Conta vinculada ao console PS5.' : 'Conta que possui o PS4 principal para uso remoto via internet.'}><select value={String(cfg.psn_account_id || '')} onChange={(e) => set('psn_account_id', e.target.value)}>
                <option value="">Selecione uma conta</option>
                {psnAccounts?.filter((a) => a.agent_id === cfg.agent_id && a.status === 'linked' &&
                  (a.owner_user_id ?? null) === (c.owner_user_id ?? null)).map((a) => <option key={a.id} value={a.id}>{a.label ?? 'Conta PSN vinculada'}</option>)}
              </select></Field>
            </>}
            <div className="short-field"><Field label="Manter acordado se houver reserva em X minutos" help="Tempo em que o console permanece ligado entre reservas próximas."><input type="number" min={0} max={240} value={Number(cfg.keep_awake_minutes ?? 15)} onChange={(e) => set('keep_awake_minutes', Number(e.target.value))} /></Field></div>
          </>}
          {m === 'hdmi_capture' && <>
            <Field label="Capturadora / entrada HDMI" help="Entrada de vídeo e áudio utilizada por este console."><select value={String(cfg.capture_device_id)} onChange={(e) => set('capture_device_id', e.target.value)}><option value="">Selecione</option>
              {caps?.filter((d) => d.agent_id === cfg.agent_id).map((d) => <option key={d.id} value={d.id} disabled={!!d.used_by_console && d.used_by_console !== c.id}>{d.manufacturer} {d.model} · {d.device_identifier} · {d.input_port}{d.used_by_console && d.used_by_console !== c.id ? ' (em uso)' : ''}</option>)}</select></Field>
            <Field label="Canal de controle SEPARADO" help="Dispositivo independente usado para enviar comandos."><select value={String(cfg.control_adapter_id)} onChange={(e) => set('control_adapter_id', e.target.value)}><option value="">Selecione</option>
              {ctls?.filter((d) => d.agent_id === cfg.agent_id).map((d) => <option key={d.id} value={d.id} disabled={!d.authorized || (!!d.used_by_console && d.used_by_console !== c.id)}>{d.identifier}{!d.authorized ? ' (não autorizado)' : ''}</option>)}</select></Field>
            <Field label="Encoder de vídeo" help="Codificador de vídeo a ser usado no agente."><input value={String(cfg.video_encoder)} onChange={(e) => set('video_encoder', e.target.value)} placeholder="ex.: NVENC / x264" /></Field>
          </>}
          {!(enabled && m === 'remote_play_native') && <>
          <Field label="Resolução" help="Dimensões da imagem transmitida."><select value={String(cfg.resolution)} onChange={(e) => set('resolution', e.target.value)}><option>720p</option><option>1080p</option></select></Field>
          <Field label="FPS" help="Aplicado na próxima conexão. Até 60 FPS quando console e codec suportarem; captura via chiaki-ng limitada a 30 FPS."><select value={String(cfg.fps)} onChange={(e) => set('fps', e.target.value)}><option>30</option><option value="60">Até 60</option></select></Field>
          <Field label="Codec" help="Formato de compressão do vídeo."><select value={String(cfg.codec)} onChange={(e) => set('codec', e.target.value)}><option value="h264">H.264</option><option value="h265">H.265</option></select></Field>
          <Field label="Bitrate (kbps)" help="Taxa alvo de transmissão. Em novos consoles o padrão é 6000 kbps."><input type="number" value={String(cfg.bitrate_kbps)} onChange={(e) => set('bitrate_kbps', e.target.value)} /></Field>
          </>}
          {!nativeForm && <div className="console-toggle-row">
            {nativeLegacy && <ConnectionSwitch label="Colocar em repouso ao terminar" help="Coloca o console em repouso após o jogo pela PSN, salvo se houver uma reserva próxima."
              checked={!!cfg.standby_after_session} onChange={(checked) => set('standby_after_session', checked)} />}
            {streamToggles}
          </div>}
          </fieldset>
        </div>}
        <Field label="Motivo da alteração (registrado na auditoria)" help="Justificativa registrada junto às alterações de conexão."><input maxLength={500} value={String(cfg.reason || '')} onChange={(e) => set('reason', e.target.value)} /></Field>
        {warnMissingPs5 && <Alert inline kind="warn">Sem escolher o PS5, a configuração ficará incompleta. Se houver reserva paga futura, escolha o PS5 para salvar.</Alert>}
        {warnPsnToLan && <Alert inline kind="warn">Se houver reserva paga futura, resolva as reservas ou aguarde seu término antes de mudar para a rota LAN.</Alert>}
        <div className="row"><button className="btn primary" disabled={busy || discovering || (m !== 'unconfigured' && m !== 'simulated' && !cfg.agent_id)} onClick={save}>{discovering ? 'Aguardando consulta PS5…' : 'Salvar configuração'}</button>
          <button className="btn" disabled={busy || m === 'unconfigured'} onClick={() => run(() => connect(async () => { await put(`/admin/consoles/${c.id}/connection`, { method: 'unconfigured', reason: 'Desativado no painel' }); onChange(); }), 'Conexão desativada.')}>Desativar</button>
          {c.connection.psn_account_id && <button className="btn danger" disabled={busy} onClick={unlinkPsn}>Desvincular conta PSN</button>}
        </div>
        {c.platform_code === 'PS5' && m !== 'unconfigured' && m !== 'simulated' && (
          <Ps5CloudBinding
            statusOnly
            id="ps5-cloud-binding"
            consoleId={c.id}
            scope="admin"
            accountId={String(cfg.psn_account_id || '')}
            agentId={String(cfg.agent_id || '')}
            summary={c.cloud_binding}
            disabled={busy}
            requiresSavedConnection={hasUnsavedCloudContext}
            unifiedInForm={needsOption}
            connectionSaved={savedMethod !== 'unconfigured'}
            forceExpandKey={cloudFocusSeq}
            onChanged={onChange}
          />
        )}
        </fieldset>
      </ConsoleSection>

      <ConsoleWindows c={c} group={group} onChange={onChange} />
      <ConsoleSection group={group} title="Horário de funcionamento" summary={hours.length || openingStart ? 'Configurado' : 'Sem restrição'}><fieldset disabled={ownerReadOnly} className="owner-readonly-fieldset">
        <div className="grid2">
          <DateFilter label="Data inicial" max={opening.endDate} value={opening.startDate} onChange={(startDate) => setOpening({ ...opening, startDate })} />
          <Field label="Hora inicial"><input type="time" value={opening.startTime} onChange={(e) => setOpening({ ...opening, startTime: e.target.value })} /></Field>
          <DateFilter label="Data final" min={opening.startDate} value={opening.endDate} onChange={(endDate) => setOpening({ ...opening, endDate })} />
          <Field label="Hora final"><input type="time" value={opening.endTime} onChange={(e) => setOpening({ ...opening, endTime: e.target.value })} /></Field>
        </div>
        {!openingValid && <p className="small muted">Informe as duas datas e horas, com o fim após o início, ou deixe o período todo em branco.</p>}
        <AvailabilityCalendar assignments={calendar.data?.map((a) => ({ ...a, title: a.game_title, status: 'active' }))} error={calendar.error ? safeErrorMessage(calendar.error) : undefined}
          week={[0, 1, 2, 3, 4, 5, 6].map((weekday) => hours.filter((h) => h.weekday === weekday).map((h) => ({ opens_at: h.opens_at.slice(0, 5), closes_at: h.closes_at.slice(0, 5) })))} />
        <ConsoleHours hours={hours} onChange={setHours} />
        <div><BusyButton shared busy={busy} busyLabel="Salvando…" className="btn primary" disabled={busy || !openingValid || hours.some((h) => h.opens_at.slice(0, 5) >= h.closes_at.slice(0, 5))} onClick={() => run(async () => { await put(`/admin/consoles/${c.id}/hours`, { hours, starts_at: fromLocalInput(openingStart), ends_at: fromLocalInput(openingEnd) }); onChange(); }, 'Horários salvos.')}>Salvar horários</BusyButton></div>
          <p className="small dim">As faixas semanais e o período informado limitam a disponibilidade dos vínculos.</p>
        </fieldset></ConsoleSection>
      <ConsoleSection group={group} title="Testes e diagnóstico" summary={c.connection.validated_at ? 'Validado' : 'Pendente'}><fieldset disabled={ownerReadOnly} className="owner-readonly-fieldset">
        
        <div className="row">Vídeo {flag(c.connection.video_validated_at)} Áudio {flag(c.connection.audio_validated_at)} Controle {flag(c.connection.control_validated_at)} Heartbeat {flag(c.connection.heartbeat_validated_at)}
          Conexão <StatusPill status={c.connection.connection_status} /></div>
        {nativePsnRoute && <p className="small muted">O registro remoto é realizado automaticamente no teste de conexão.</p>}
        {needsPin && (
          <div className="field console-pin-field">
            <DigitCodeField
              label="PIN de registro (8 dígitos)"
              length={8}
              centered
              disabled={pinLocked}
              value={pairCode}
              describedBy={`${pinId}-count ${pinId}-hint`}
              onError={(message) => setDiagNotice({ kind: 'error', text: message })}
              onChange={setPairCode}
              onSubmit={() => { if (!testsDisabled) queueDiagnostic(); }}
            />
            <span
              id={`${pinId}-count`}
              className={`counter console-pin-counter${pairCode.length === 8 ? ' complete' : ''}`}
              aria-live="polite"
              aria-atomic="true"
            >
              {pairCode.length}/8
            </span>
            {pinLocked ? (
              <div className="row">
                <span id={`${pinId}-hint`} className="dim small console-pin-hint">
                  Console já pareado. Os testes estão liberados sem PIN.
                </span>
                <button type="button" className="btn sm" onClick={() => setRePair(true)}>
                  Parear novamente
                </button>
              </div>
            ) : (
              <div className="row">
                <span id={`${pinId}-hint`} className="dim small console-pin-hint">
                  {paired
                    ? 'No console: Configurações → Configurações da Conexão de Uso Remoto → Adicionar Dispositivo. Digite o PIN e clique em Parear.'
                    : 'No console: Configurações → Configurações da Conexão de Uso Remoto → Adicionar Dispositivo. O PIN é necessário para liberar os testes.'}
                </span>
                {paired && (
                  <button
                    type="button"
                    className="btn sm"
                    onClick={() => {
                      setRePair(false);
                      setPairCode('');
                    }}
                  >
                    Cancelar
                  </button>
                )}
              </div>
            )}
          </div>
        )}
        <div className="row">
          <BusyButton busy={sending === 'tests'} busyLabel="Iniciando…" className="btn" disabled={testsDisabled} onClick={() => queueDiagnostic()}>Executar todos os testes</BusyButton>
          <DropdownActions label="Selecionar teste" placeholder="Executar um teste…" disabled={testsDisabled}
            actions={TESTS.filter(([test]) => test !== 'psn_auth' || usesPsn).map(([test, text]) => ({
              id: test, label: text, disabled: test === 'pair' && (usesPsn || pinLocked), execute: () => queueDiagnostic(test) }))} />
        </div>
        {diagNotice && <Alert inline kind={diagNotice.kind}>{diagNotice.text}</Alert>}
        {(runId || (showResult && finishedRun)) && (() => {
          const shown = runId ? activeRun : finishedRun;
          const outcome = runId ? 'running' as const : shown?.status === 'cancelled' ? 'cancelled' as const
            : shown?.status === 'failed' || shown?.results.some((item) => item.result === 'failed') ? 'failed' as const : 'passed' as const;
          return <ProgressModal outcome={outcome} psn={usesPsn}
          status={outcome === 'passed' ? 'Diagnóstico concluído.' : outcome === 'failed' ? (shown?.error ?? 'Um teste falhou.') : outcome === 'cancelled' ? 'Diagnóstico cancelado.'
            : cancelRequested || activeRun?.status === 'cancelling' ? 'Cancelando diagnóstico…' : activeRun?.status === 'running' ? 'Executando diagnóstico…' : 'Na fila de diagnósticos.'}
          error={runId ? cancelError ?? (batch.error ? safeErrorMessage(batch.error) : undefined) : undefined}
          tests={TESTS.filter(([test]) => {
            const selected = shown ? shown.test_type : requestedTest;
            return selected ? test === selected : test !== 'psn_auth' || usesPsn;
          }).map(([id, label], index) => {
            const result = shown?.results.find((item) => item.test_type === id);
            const running = !result && shown?.status === 'running' && index === shown.results.length;
            const text = result ? (RESULT_PT[result.result] || result.result) : running ? 'Em execução' : runId ? 'Na fila' : 'Não executado';
            return { id, label, pill: text.charAt(0).toUpperCase() + text.slice(1), detail: result && result.result !== 'passed' ? result.message : undefined,
              kind: result ? DIAGNOSTIC_KIND[result.result] ?? 'skip' : running ? 'run' as const : runId ? 'wait' as const : 'skip' as const };
          })}
          onClose={() => setShowResult(false)}
          retryDisabled={testsDisabled}
          onRetry={() => void queueDiagnostic(shown?.test_type)}
          onCancel={async () => {
            if (cancelRequested) return;
            setCancelError(undefined);
            setCancelRequested(true);
            try {
              await post(`/admin/consoles/${c.id}/diagnostic-runs/${runId}/cancel`);
              await batch.reload();
            } catch (error) {
              setCancelRequested(false);
              setCancelError(safeErrorMessage(error, 'Erro ao cancelar diagnóstico.'));
            }
          }} />;
        })()}
        {finishedRun && <details><summary>Resultado do diagnóstico</summary>
          <p role="status">{finishedRun.status === 'cancelled' ? 'Diagnóstico cancelado.' : finishedRun.status === 'failed' ? (finishedRun.error ?? 'Diagnóstico interrompido.') : 'Diagnóstico concluído.'}</p>
          <ul>{finishedRun.results.map((item) => <li key={item.test_type}>
            {TESTS.find(([test]) => test === item.test_type)?.[1] ?? item.test_type} · {RESULT_PT[item.result]} · {item.message}
          </li>)}</ul>
        </details>}
        <div className="spread"><h3 style={{ margin: 0 }}>Histórico de testes</h3>
          <BusyButton busy={sending === 'clear'} busyLabel="Limpando…" className="btn sm" disabled={busy || (!c.tests?.length && !finishedRun)} title="Apaga o histórico exibido e preserva as validações"
            onClick={() => run(async () => {
              setSending('clear');
              try { await del(`/admin/consoles/${c.id}/tests`, { reason: 'Histórico limpo pelo painel' }); setFinishedRun(undefined); onChange(); }
              finally { setSending(''); }
            }, 'Histórico de testes limpo.')}>
            <Eraser size={14} aria-hidden />Limpar diagnóstico</BusyButton></div>
        <DataTable rows={c.tests as unknown as Record<string, unknown>[]} empty="Nenhum teste executado." cols={[['Teste', (r) => (
          <details>
            <summary>{TESTS.find(([type]) => type === r.test_type)?.[1] ?? String(r.test_type)}</summary>
            <div className="test-detail">
              <h4 className="test-detail-title">Detalhes do teste</h4>
              <dl className="test-detail-list">
                <div><dt>Objetivo</dt><dd>{TEST_DETAILS[String(r.test_type)]?.[0]}</dd></div>
                <div><dt>Resultado</dt><dd>{RESULT_PT[String(r.result)] ?? String(r.result)}</dd></div>
                <div><dt>Duração</dt><dd>{typeof r.duration_ms === 'number' ? `${r.duration_ms} ms` : 'Indisponível'}</dd></div>
                {Boolean(r.network_route) && <div><dt>Rota</dt><dd>{String(r.network_route)}</dd></div>}
                <div><dt>Registro do adaptador</dt><dd>{String(r.message)}</dd></div>
                {r.result !== 'passed' && <div><dt>Possíveis causas</dt><dd>{TEST_DETAILS[String(r.test_type)]?.[1]}</dd></div>}
              </dl>
            </div>
          </details>
        )], ['Resultado', (r) => <StatusPill status={String(r.result)} />],
          ['Simulado', (r) => (r.simulated ? 'sim' : 'não')], ['Mensagem', (r) => String(r.message)], ['Quando', (r) => dateTime(String(r.run_at))]]} />
        <p className="small muted">Telemetria: {c.last_health ? `${c.last_health.status} · FPS ${c.last_health.fps ?? 'não disponível'} · RTT ${c.last_health.rtt_ms ?? 'não disponível'} · bitrate ${c.last_health.bitrate_kbps ?? 'não disponível'} · ${dateTime(String(c.last_health.checked_at))}${c.last_health.simulated ? ' (simulado)' : ''}` : 'sem amostras'}</p>
        <p className="small muted">Jogos vinculados agora: {currentGames(c)} · Sessão ativa: {c.active_session ? 'sim' : 'não'} · Pareamento: {c.pairing?.status || '—'}</p>
      </fieldset></ConsoleSection>

      <ConsoleSection group={group} title="Detectar jogo no console" summary="Código do jogo e print do reconhecimento">
        <p className="small muted launch-intro">
          {c.platform_code === 'PS5' ? 'Comece pelo Vínculo de jogos, porque só os jogos vinculados aparecem aqui. Depois reconheça' : 'Reconheça'} cada jogo abaixo: o sistema o abre pelo menu do console, e o próprio console confirma o código dele
          (pela presença na PSN ou pela rede local), para que o jogador não receba o jogo errado. O que a equipe salva já fica
          aprovado; o que o proprietário envia precisa ser conferido pelo print da tela e aprovado. Por fim, libere o console,
          lembrando que jogo sem reconhecimento aprovado continua indisponível para o jogador.</p>
        <LaunchScripts base={`/admin/consoles/${c.id}`} onChange={onChange} />
      </ConsoleSection>
      {!onboarding && <ConsoleSection group={group} title="Manutenção / status" summary={c.status === 'maintenance' ? 'Em manutenção' : 'Sem manutenção'}>
          
          <Field label="Justificativa"><input maxLength={500} value={statusReason} onChange={(e) => setStatusReason(e.target.value)} /></Field>
          <div className="row">
            <BusyButton shared busy={busy} busyLabel="Salvando…" className="btn" disabled={busy || statusReason.length < 3} onClick={() => run(async () => { await post(`/admin/consoles/${c.id}/status`, { status: 'maintenance', reason: statusReason }); onChange(); }, 'Em manutenção.')}>Manutenção</BusyButton>
            <BusyButton busy={refunding} busyLabel="Reembolsando…" className="btn danger" disabled={busy || statusReason.length < 3} onClick={async () => {
              const affected = await run(() => get<{ code: string; starts_at: string; refund_cents?: number }[]>(`/admin/consoles/${c.id}/maintenance-preview`));
              if (!affected) return;
              if (await sure({ title: 'Manutenção com reembolso?', danger: true, confirm: 'Confirmar manutenção',
                message: affected.length ? <><p>{seesMoney ? 'Reservas afetadas e valores previstos de reembolso' : 'Reservas afetadas (serão reembolsadas)'}</p><ul>
                  {affected.map((r) => <li key={r.code}>{r.code} · {dateTime(r.starts_at)}{seesMoney && r.refund_cents !== undefined ? ` · ${r.refund_cents ? money(r.refund_cents) : 'Sem pagamento aprovado'}` : ''}</li>)}
                </ul></> : 'Nenhuma reserva será afetada.' }))
                run(async () => { setRefunding(true); try { await post(`/admin/consoles/${c.id}/status`, { status: 'maintenance', reason: statusReason, resolution: 'cancel_and_refund' }); onChange(); } finally { setRefunding(false); } }, 'Em manutenção; reservas afetadas canceladas e reembolsadas.');
            }}>Manutenção + reembolsar afetados</BusyButton>
            <BusyButton shared busy={busy} busyLabel="Salvando…" className="btn" disabled={busy || statusReason.length < 3} onClick={() => run(async () => { await post(`/admin/consoles/${c.id}/status`, { status: 'online', reason: statusReason }); onChange(); }, 'Retornou à operação.')}>Retornar à operação</BusyButton>
          </div>
        </ConsoleSection>}
      {!onboarding && <ConsoleSection group={group} title="Histórico de métodos (rollback)" summary={`${c.method_history?.length ?? 0} alterações`}><fieldset disabled={ownerReadOnly} className="owner-readonly-fieldset">
        <DataTable rows={c.method_history ?? []} cols={[['De', (r) => methods?.find((m) => m.method === r.from_method)?.label ?? 'Método anterior'], ['Para', (r) => methods?.find((m) => m.method === r.to_method)?.label ?? 'Método novo'], ['Motivo', (r) => String(r.reason)],
          ['Quando', (r) => dateTime(String(r.created_at))], ['', (r) => <DropdownActions label={`Ações da configuração ${String(r.created_at)}`} actions={[{ id: 'restore', label: 'Restaurar', execute: () => run(async () => { await post(`/admin/consoles/${c.id}/connection/rollback/${r.id}`); onChange(); }, 'Configuração anterior restaurada (requer nova validação).') }]} />]]} /></fieldset></ConsoleSection>}
      {!onboarding && onDelete && <ConsoleSection group={group} title="Excluir console" summary={c.active_session ? 'Sessão ativa' : 'Exige confirmação'}>
        
        <p className="small muted" style={{ margin: 0 }}>Remove o console da operação: despublica, arquiva os vínculos futuros e libera capturadora/controle. O histórico (reservas, sessões, auditoria) é mantido.
          Bloqueado se houver sessão ativa ou reservas futuras.</p>
        {onDelete && <div><button className="btn danger" onClick={onDelete}>Excluir este console</button></div>}
      </ConsoleSection>}
        {publication && <ConsoleSection group={group} title="Publicação" summary={c.is_published ? 'Publicado' : 'Não publicado'}>
          <p className="small muted" style={{ margin: 0 }}>Publicar exige conexão validada e pelo menos um jogo com reconhecimento aprovado neste console. Simulados são dispensados do reconhecimento.</p>
          {!c.is_published && c.publication_games?.blocker
            ? <Alert inline kind="warn">{c.publication_games.blocker}</Alert>
            : !!c.publication_games?.excluded_games.length && <p className="small muted" style={{ margin: 0 }}>
            Jogos ocultos ao cliente por falta de reconhecimento aprovado: {c.publication_games.excluded_games.map((g) => g.title).join(', ')}.
            {' '}Os demais jogos podem ser publicados. Reservas existentes são mantidas.</p>}
          {ownerReadOnly && <p className="small muted" style={{ margin: 0 }}>Console de proprietário: somente o proprietário publica.</p>}
          <div className="row">
          {!ownerReadOnly && <BusyButton shared busy={busy} busyLabel="Publicando…" className="btn primary" disabled={busy || c.is_published} onClick={() => run(async () => { await post(`/admin/consoles/${c.id}/publish`); onChange(); void warnUnpublished(); }, 'Console publicado para vendas.')}><Rocket size={16} aria-hidden />Publicar</BusyButton>}
          {!c.is_published && cloudBanner && psappLinkEnabled && (
            <button type="button" className="btn" onClick={goToCloudBinding}>Ir para Conexão e transmissão</button>
          )}
          <BusyButton shared busy={busy} busyLabel="Despublicando…" className="btn" disabled={busy || !c.is_published} onClick={() => run(async () => { await post(`/admin/consoles/${c.id}/unpublish`); onChange(); }, 'Console despublicado.')}>Despublicar</BusyButton>
        </div></ConsoleSection>}
    </div>
  );
}

type Tab = { title: string; label?: string; group: string; icon: LucideIcon; hint: string; done?: boolean; warning?: boolean; danger?: boolean };
const CONFIG = 'Configuração', OPERATION = 'Operação', MANAGEMENT = 'Gerenciamento';
const PLATFORM_NAMES: Record<string, string> = { PS5: 'PlayStation 5', PS4: 'PlayStation 4', XBOX_SERIES: 'Xbox Series', XBOX_ONE: 'Xbox One', SWITCH: 'Nintendo Switch' };

export function consoleTabs(c: AdminConsole | null, { onboarding = false, publication = true, deletable = false } = {}): Tab[] {
  const conn = c?.connection;
  const hasAssignments = Boolean(
    c?.current_assignments?.length ||
    c?.current_assignment ||
    c?.publication_games?.offered_count ||
    c?.publication_games?.excluded_games?.length,
  );
  const hasHours = Boolean(c?.hours?.length || c?.operating_starts_at);
  const detection = c?.publication_games?.detection;
  const recognized = detection?.recognized_count ?? c?.publication_games?.offered_count ?? 0;
  const total = detection?.total_count ?? recognized + (c?.publication_games?.excluded_games.length ?? 0);
  const allRecognized = total > 0 && recognized === total;
  const pendingDetection = total > recognized;
  const tabs: (Tab | false)[] = [
    { title: 'Dados do console', group: CONFIG, icon: Gamepad2, hint: c ? `${c.code} · ${PLATFORM_NAMES[c.platform_code] ?? c.platform_code}` : 'Código, nome e plataforma', done: !!c },
    { title: 'Método de conexão e transmissão', label: 'Conexão e transmissão', group: CONFIG, icon: Radio, hint: conn && conn.method !== 'unconfigured' ? conn.method_label ?? 'Configurado' : 'Não configurado',
      done: !!conn && conn.method !== 'unconfigured' },
    { title: 'Vínculo de jogos', label: 'Vínculo de jogos', group: CONFIG, icon: Link2, hint: c ? `Agora: ${currentGames(c)}` : 'Jogos e períodos', done: hasAssignments },
    { title: 'Horário de funcionamento', group: CONFIG, icon: CalendarClock, hint: hasHours ? 'Configurado' : 'Sem restrição', done: hasHours },
    { title: 'Testes e diagnóstico', group: OPERATION, icon: FlaskConical, hint: conn?.validated_at ? 'Validado' : 'Pendente', done: !!conn?.validated_at },
    { title: 'Detectar jogo no console', group: OPERATION, icon: ScanSearch,
      hint: pendingDetection ? `${recognized} de ${total} jogos reconhecidos` : 'Código e print',
      done: allRecognized, warning: pendingDetection },
    !onboarding && { title: 'Manutenção / status', group: OPERATION, icon: Wrench, hint: c?.status === 'maintenance' ? 'Em manutenção' : 'Em operação' },
    !onboarding && { title: 'Histórico de métodos (rollback)', label: 'Histórico de métodos', group: OPERATION, icon: History, hint: `${c?.method_history?.length ?? 0} alterações` },
    publication && { title: 'Publicação', group: MANAGEMENT, icon: Rocket, hint: c?.is_published ? 'Publicado' : 'Não publicado', done: !!c?.is_published },
    !onboarding && deletable && { title: 'Excluir console', group: MANAGEMENT, icon: Trash2, hint: 'Exige confirmação', danger: true },
  ];
  return tabs.filter(Boolean) as Tab[];
}

const STATUS_BADGE: Record<string, [string, 'green' | 'amber' | 'red' | 'gray']> = {
  online: ['Online', 'green'], maintenance: ['Em manutenção', 'amber'], offline: ['Offline', 'red'], disabled: ['Desativado', 'gray'], unconfigured: ['Não configurado', 'gray'],
};

/** Cadastro/edição de console pelo administrador: cabeçalho, menu em grupos e quadros (apresentação compartilhada com o proprietário). */
export function AdminConsoleWizard({ c, onCreated, onChange, onDelete, onboarding = false, publication = true }: {
  c: AdminConsole | null; onCreated: (c: AdminConsole) => void; onChange: () => void; onDelete?: () => void; onboarding?: boolean; publication?: boolean;
}) {
  const tabs = consoleTabs(c, { onboarding, publication, deletable: !!onDelete });
  const [active, setActive] = useState(c ? (onboarding ? tabs[1].title : tabs[0].title) : tabs[0].title);
  const index = Math.max(0, tabs.findIndex((t) => t.title === active));
  const tab = tabs[index];
  useEffect(() => { if (!tabs.some((t) => t.title === active)) setActive(tabs[0].title); }, [tabs, active]);
  const items: ConsoleMenuItem[] = tabs.map(({ title, label, group, icon, done, warning, danger }, position) => ({
    key: title, title, label, group, icon, done, warning, danger, disabled: !c && position > 0 }));
  const [statusLabel, statusTone] = c ? STATUS_BADGE[c.status] ?? [c.status, 'gray' as const] : ['', 'gray' as const];
  const select = (key: string) => setActive(key);
  const isData = index === 0;
  return <section className="admin-console-wizard stack" aria-labelledby="admin-console-wizard-title">
    <h2 id="admin-console-wizard-title" className="sr-only">{c ? `${c.name} (${c.code})` : 'Novo console'}</h2>
    <ConsoleHero name={c ? c.name : 'Novo console'} platform={c?.platform_code ?? 'PS5'}
      subtitle={c ? `${c.code} · ${PLATFORM_NAMES[c.platform_code] ?? c.platform_code}` : 'Preencha os dados para liberar as demais etapas'}
      badges={c && <>
        <ConsoleBadge tone={statusTone}>{statusLabel}</ConsoleBadge>
        {c.is_published ? <ConsoleBadge tone="purple" icon={BadgeCheck}>Publicado</ConsoleBadge> : <ConsoleBadge tone="amber">Não publicado</ConsoleBadge>}
      </>} />
    {c?.spectator_warning && <Alert kind="warn">{c.spectator_warning}</Alert>}
    <ConsoleEditLayout
      tabs={<ConsoleSideMenu items={items} active={active} onSelect={select} vertical={false} />}
      menu={<ConsoleSideMenu items={items} active={active} onSelect={select} vertical />}>
      <ConsoleStepHeading icon={tab.icon} title={tab.title}
        subtitle={isData ? 'Gerencie as informações de identificação e operação do console.' : tab.hint} />
      {c ? <ActiveTab.Provider value={active}>
        <ConsoleEditor key={c.id + JSON.stringify(c.connection.version)} c={c} onboarding={onboarding} publication={publication} onChange={onChange} onDelete={onDelete} onSelectTab={select} />
      </ActiveTab.Provider> : <NewConsoleForm onCreated={(created) => { onCreated(created); setActive(tabs[1].title); }} />}
    </ConsoleEditLayout>
  </section>;
}

const EMPTY_NEW = { code: '', name: '', platform_code: 'PS5', model: '', serial_number: '', location: '', description: '' };

/** Etapa 1 do cadastro pelo administrador: qualquer plataforma; o console nasce "não configurado". */
function NewConsoleForm({ onCreated }: { onCreated: (c: AdminConsole) => void }) {
  const [f, setF] = useState(EMPTY_NEW);
  const { run, msg, busy } = useAction();
  const codeOk = /^[A-Z0-9-]{3,30}$/.test(f.code);
  const dirty = (Object.keys(EMPTY_NEW) as (keyof typeof EMPTY_NEW)[]).some((key) => f[key] !== EMPTY_NEW[key]);
  return <form className="stack" onSubmit={(e) => {
    e.preventDefault();
    if (!codeOk || f.name.trim().length < 2) return;
    void run(async () => {
      const created = await post<AdminConsole>('/admin/consoles', { ...f, name: f.name.trim(), serial_number: f.serial_number || null });
      onCreated(await get<AdminConsole>(`/admin/consoles/${created.id}`));
    }, 'Console criado como "não configurado". Configure a conexão.');
  }}>
    {msg}
    <ConsoleDataFields value={f} onChange={(next) => setF({ ...f, ...next })} platforms={PLATFORMS}
      platformHelp="O administrador pode cadastrar qualquer plataforma; o proprietário só PS4/PS5."
      extra={<Field label="Código do console" required hint="3 a 30 letras, números ou hífens (ex.: PS5-05)." error={f.code && !codeOk ? 'Use de 3 a 30 letras, números ou hífens.' : undefined}>
        <input maxLength={30} value={f.code} onChange={(e) => setF({ ...f, code: e.target.value.toUpperCase().replace(/[^A-Z0-9-]/g, '') })} /></Field>} />
    <ConsoleFormFooter dirty={dirty} busy={busy} canSave={codeOk && f.name.trim().length >= 2} saveType="submit" saveLabel="Salvar e continuar" onCancel={() => setF(EMPTY_NEW)} />
  </form>;
}

function ConsoleGames({ console: c }: { console: AdminConsole }) {
  const games = c.current_assignments ?? [];
  if (!games.length) return <p className="muted">Nenhum jogo vinculado a este console agora.</p>;
  return <div className="stack">
    <p className="small muted" style={{ margin: 0 }}>{games.length === 1 ? '1 jogo vinculado agora' : `${games.length} jogos vinculados agora`}</p>
    <ul className="console-games-summary">{games.map((g, i) => <li key={`${g.title}-${i}`}>
      <b>{g.title}</b><span className="small muted">Disponível até {dateTime(g.ends_at)}</span>
    </li>)}</ul>
  </div>;
}

function ConsoleSummary({ console: c }: { console: AdminConsole }) {
  const connection = c.connection;
  const routes: Record<string, string> = { lan: 'Mesma rede (LAN)', internet_psn: 'Outra rede (PSN)', internet_port_forward: 'Outra rede (portas abertas)' };
  const value = (data: unknown) => typeof data === 'number' || (typeof data === 'string' && data.trim()) ? String(data) : '—';
  const fields: { title: string; rows: [string, React.ReactNode][] }[] = [
    { title: 'Console', rows: [
      ['Código', c.code], ['Plataforma', PLATFORM_NAMES[c.platform_code] ?? c.platform_code], ['Modelo', value(c.model)], ['Número de série', value(c.serial_number)],
      ['Localização', value(c.location)], ['Descrição', value(c.description)],
    ] },
    { title: 'Conexão e transmissão', rows: [
      ['Método', connection.method_label ?? 'Não configurado'],
      ['Rota', connection.method !== 'unconfigured' ? routes[String(connection.network_route)] ?? '—' : '—'],
      ['Identificação', value(connection.console_identifier)],
      ['IP ou hostname', value(connection.network_route === 'internet_port_forward' ? connection.public_host : connection.internal_host)],
      ['Conta PSN', connection.psn_account_id ? 'Vinculada' : 'Sem vínculo'], ['Agente', value(connection.agent_name)],
      ['Resolução', value(connection.resolution)], ['FPS', value(connection.fps)], ['Codec', value(connection.codec)],
      ['Bitrate', connection.bitrate_kbps ? `${value(connection.bitrate_kbps)} kbps` : '—'],
      ['Áudio', connection.audio_enabled ? 'Ativado' : 'Desativado'], ['Baixa latência', connection.low_latency ? 'Ativada' : 'Desativada'],
    ] },
    { title: 'Disponibilidade e diagnóstico', rows: [
      ['Jogos vinculados agora', currentGames(c)], ['Sessão ativa', c.active_session ? 'Sim' : 'Não'],
      ['Período de operação', c.operating_starts_at && c.operating_ends_at
        ? `${dateTime(c.operating_starts_at)} a ${dateTime(c.operating_ends_at)}` : 'Sem período específico'],
      ['Última validação', dateTime(connection.validated_at)],
    ] },
  ];
  return <div className="stack">
    <div className="row"><StatusPill status={c.status} /><span className={`pill ${c.is_published ? 'green' : 'amber'}`}>{c.is_published ? 'Publicado' : 'Não publicado'}</span></div>
    {fields.map(({ title, rows }) => <section className="card" key={title}>
      <h3>{title}</h3>
      <dl className="console-summary-grid">{rows.map(([label, detail]) => <div key={label}><dt>{label}</dt><dd>{detail}</dd></div>)}</dl>
    </section>)}
  </div>;
}

const NON_AGENT_METHODS = new Set(['unconfigured', 'simulated', 'native_remote_play']);

export function canHaveCloudSuspension(consoleRow: { platform_code?: unknown; connection?: Partial<Conn> | null }): boolean {
  if (consoleRow.platform_code !== 'PS5') return false;
  const conn = consoleRow.connection;
  if (!conn || !conn.method || NON_AGENT_METHODS.has(conn.method)) return false;
  if (conn.agent_id === null || conn.agent_id === '') return false;
  return true;
}

function isTransientCloudPollError(error: unknown, hasLoadedData: boolean): boolean {
  if (!error || typeof error !== 'object') return false;
  const err = error as { status?: unknown; code?: unknown };
  const status = typeof err.status === 'number' ? err.status : null;
  const code = typeof err.code === 'string' ? err.code : '';
  if (status === 0 || status === 503 || status === 504) return true;
  if (code === 'timeout' || code === 'network' || code === 'service_unavailable') return true;
  if (hasLoadedData && status === 502) return true;
  return false;
}

export function CloudSuspension({ console: c, onChange, children }: {
  console: { id: string; name: string; configured?: boolean }; onChange: () => void; children?: (action: DropdownActionItem | null) => React.ReactNode;
}) {
  const configured = c.configured !== false;
  const path = configured ? `/admin/consoles/${c.id}/cloud-suspension` : null;
  const suspension = useApi<{ active: boolean; blocked_until: string | null; cloud_binding_missing?: boolean }>(path, 20000);
  const [open, setOpen] = useState(false);
  const [reason, setReason] = useState('');
  const [now, setNow] = useState(Date.now);
  const { run, msg, busy } = useAction();
  const until = suspension.data?.blocked_until;
  const missingCloudBinding = suspension.data?.cloud_binding_missing === true;
  const showError = Boolean(suspension.error) && !isTransientCloudPollError(suspension.error, Boolean(suspension.data));
  const active = !showError && !missingCloudBinding && suspension.data?.active && !!until && Date.parse(until) > now;
  useEffect(() => {
    if (!configured) return;
    const timer = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(timer);
  }, [configured]);
  const validReason = reason.trim().length >= 10 && reason.trim().length <= 500;
  async function release() {
    if (!path || !active || !validReason || busy) return;
    const ok = await run(async () => {
      await post(`${path}/release`, { reason: reason.trim() });
      return true;
    }, 'Suspensão cloud liberada.');
    if (ok) {
      setOpen(false);
      suspension.setData({ active: false, blocked_until: null });
      onChange();
    }
    void suspension.reload();
  }
  const localUntil = until ? new Date(until).toLocaleString('pt-BR') : '';
  const cloudAction: DropdownActionItem | null = active ? { id: 'cloud-release', label: 'Liberar suspensão', execute: () => { setReason(''); setOpen(true); } } : null;
  if (!configured || (!showError && !active && !open && !msg)) return children ? <>{children(null)}</> : null;
  return <div className="console-cloud-suspension">
    {children?.(cloudAction)}
    {showError && <span className="small muted console-cloud-msg" role="status">Suspensão cloud: {safeErrorMessage(suspension.error)}</span>}
    {active && <>
      <span className="small console-cloud-msg">Abertura pela nuvem suspensa até {localUntil} (horário local).</span>
      {!children && cloudAction && <DropdownActions label={`Ações da suspensão de ${c.name}`} actions={[cloudAction]} />}
    </>}
    {!open && msg}
    {open && <Modal title={`Liberar suspensão de ${c.name}`} onClose={() => { if (!busy) setOpen(false); }}>
      <div className="stack">
        <Alert inline kind="warn">Confira o console antes de liberar: o envio pela nuvem pode ter sido executado sem confirmação.</Alert>
        <p style={{ margin: 0 }}>Abertura pela nuvem suspensa até {localUntil} (horário local). Confirma a liberação?</p>
        {!active && <Alert inline kind="warn">A suspensão expirou ou não pôde ser confirmada. Consulte novamente.</Alert>}
        <Field label="Motivo da liberação da suspensão" required>
          <textarea minLength={10} maxLength={500} value={reason} disabled={busy} onChange={(e) => setReason(e.target.value)} />
        </Field>
        <div className="row console-cloud-modal-actions">
          <BusyButton busy={busy} busyLabel="Liberando…" className="btn primary" disabled={busy || !active || !validReason} onClick={() => void release()}>Confirmar liberação da suspensão</BusyButton>
          <button type="button" className="btn" disabled={busy} onClick={() => setOpen(false)}>Cancelar</button>
        </div>
        {msg}
      </div>
    </Modal>}
  </div>;
}

export default function Consoles({ registration = false }: { registration?: boolean }) {
  const { me } = useAuth();
  const isSuperadmin = Boolean(me?.roles.includes('superadmin'));
  const list = useApi<AdminConsole[]>('/admin/consoles', 20000);
  const [sel, setSel] = useState<string | null>(null);
  const [detail, setDetail] = useState<AdminConsole | null>(null);
  const [onboarding, setOnboarding] = useState(false);
  const [viewing, setViewing] = useState<AdminConsole | null>(null);
  const [gamesOf, setGamesOf] = useState<AdminConsole | null>(null);
  const [creating, setCreating] = useState(false);
  const { run, msg, busy } = useAction();
  // Card 503 (A8): a lista vem inteira, então busca, data e ordem são feitas na tela
  const [find, setFind] = useState({ q: '', from: '', to: '' });
  const [sort, setSort] = useState<GridSort>({ key: 'name', direction: 'asc' });
  const term = find.q.trim().toLocaleLowerCase('pt-BR');
  const found = list.data?.filter((c) => {
    const day = toLocalInput((c as { created_at?: string }).created_at).slice(0, 10);
    return (!term || [c.name, c.model, c.code].some((v) => String(v ?? '').toLocaleLowerCase('pt-BR').includes(term)))
      && (!find.from || day >= find.from) && (!find.to || day <= find.to);
  }) ?? null;
  const load = async (id: string) => setDetail(await get<AdminConsole>(`/admin/consoles/${id}`));
  const openEdit = (id: string) => run(async () => {
    const data = await get<AdminConsole>(`/admin/consoles/${id}`);
    setOnboarding(false);
    setSel(id);
    setDetail(data);
  });
  const [delC, setDelC] = useState<{ id: string; code: string; name: string } | null>(null);
  const [delTyped, setDelTyped] = useState('');
  const [deleteReason, setDeleteReason] = useState('');
  const del_ = useAction();
  async function confirmDelete() {
    if (!delC || delTyped !== delC.code || deleteReason.trim().length < 3) return;
    const ok = await del_.run(async () => { await del(`/admin/consoles/${delC.id}`, { reason: deleteReason.trim() }); return true; }, `Console ${delC.name} excluído.`);
    if (ok) { if (sel === delC.id) { setSel(null); setDetail(null); } setDelC(null); list.reload(); }
  }
  const askDelete = (x: { id: string; code: string; name: string }) => { setDelTyped(''); setDeleteReason(''); setDelC(x); };
  const [releaseC, setReleaseC] = useState<{ id: string; code: string; name: string } | null>(null);
  const [releaseReason, setReleaseReason] = useState('');
  const release_ = useAction();
  async function confirmRelease() {
    if (!releaseC || releaseReason.trim().length < 10) return;
    const ok = await release_.run(
      async () => {
        await post(`/admin/consoles/${releaseC.id}/release`, { reason: releaseReason.trim() });
        return true;
      },
      `Console ${releaseC.name} liberado.`,
    );
    if (ok) {
      if (detail && detail.id === releaseC.id) void load(releaseC.id);
      setReleaseC(null);
      list.reload();
    }
  }
  const askRelease = (x: { id: string; code: string; name: string }) => { setReleaseReason(''); setReleaseC(x); };
  return (
    <div className="stack">
      <AdminHeader eyebrow="Consoles" title={registration ? "Cadastro de console" : "Consoles e conexão"} subtitle="Cadastro independente de jogos; método de conexão individual por console." />
      {msg}
      {!delC && del_.msg}
      {!releaseC && release_.msg}
      <div><button type="button" className="btn primary" onClick={() => { setCreating(true); setSel(null); setDetail(null); }}>Novo cadastro</button></div>
      <section className="card consoles-grid"><h2>Consoles cadastrados</h2>
        <FilterBar>
          <Field label="Buscar console"><input type="search" placeholder="Nome, modelo ou código" value={find.q} onChange={(e) => setFind({ ...find, q: e.target.value })} /></Field>
          <DateFilter label="Cadastrado a partir de" value={find.from} max={find.to || undefined} onChange={(from) => setFind({ ...find, from })} />
          <DateFilter label="Cadastrado até" value={find.to} min={find.from || undefined} onChange={(to) => setFind({ ...find, to })} />
        </FilterBar>
        <DataTable mobileCards="tablet" sort={sort} onSort={setSort} empty={term || find.from || find.to ? 'Nenhum console encontrado para os filtros.' : undefined} error={list.error?.message} rows={found as unknown as Record<string, unknown>[] | null} cols={[
        ['Nome', (r) => String(r.name), 'name'], ['Modelo', (r) => String(r.model || '—'), 'model'], ['Plataforma', (r) => PLATFORM_NAMES[String(r.platform_code)] ?? String(r.platform_code), 'platform_code'],
        ['Método', (r) => String((r.connection as Conn)?.method_label || '—')], ['Status', (r) => <StatusPill status={String(r.status)} />, 'status'],
        ['Conta PSN', (r) => {
          return (r.connection as Conn)?.psn_account_id ? 'Vinculada' : 'Sem vínculo';
        }], ['PlayStation App', (r) => {
          const cb = r.cloud_binding as CloudBindingSummary | undefined;
          if (r.platform_code !== 'PS5' || !cb || cb.status === 'unsupported') return '—';
          // Célula com o status curto do PlayStation App; o detalhe do vínculo cloud fica na dica.
          return <div className="console-psn-cell">
            <span className={`pill ${cb.psapp_ready ? 'green' : 'amber'}`} title={CLOUD_STATUS_LABEL[cb.status]}>{cb.psapp_ready ? 'Vinculada' : 'Sem vínculo'}</span>
          </div>;
        }], ['Publicado', (r) => (r.is_published ? 'sim' : 'não')], ['Jogos', (r) => <button type="button" className="btn sm console-games" aria-label={`Visualizar jogos cadastrados em ${String(r.name)}`}
          title="Visualizar jogos cadastrados" onClick={() => setGamesOf(r as unknown as AdminConsole)}>Jogos cad.</button>],
        ['Ações', (r) => {
          const actions: DropdownActionItem[] = [

            { id: 'view', label: 'Ver', execute: () => run(async () => setViewing(await get<AdminConsole>(`/admin/consoles/${r.id}`))) },
            { id: 'edit', label: 'Editar', execute: () => openEdit(String(r.id)) },
            ...(isSuperadmin ? [{ id: 'release', label: 'Liberar console', execute: () => askRelease({ id: String(r.id), code: String(r.code), name: String(r.name) }) }] : []),
            // Console de proprietário: só o dono exclui (o servidor também recusa). Órfão (dono excluído ou sem o papel) a equipe exclui.
            ...(r.owner_user_id && r.owner_active !== false ? [] : [{ id: 'delete', label: 'Excluir', execute: () => askDelete({ id: String(r.id), code: String(r.code), name: String(r.name) }) }]),
          ];
          const menu = (cloudAction: DropdownActionItem | null) => <DropdownActions label={`Ações de ${String(r.name)}`} disabled={busy} actions={cloudAction ? [...actions, cloudAction] : actions} />;
          const eligible = isSuperadmin && canHaveCloudSuspension(r as { platform_code?: unknown; connection?: Partial<Conn> | null });
          return <div className="console-actions">{eligible
            ? <CloudSuspension console={{ id: String(r.id), name: String(r.name), configured: true }} onChange={() => { void list.reload(); }}>{menu}</CloudSuspension>
            : menu(null)}</div>;
        }]]} /></section>
      {gamesOf && <Modal title={`Jogos cadastrados em ${gamesOf.name}`} onClose={() => setGamesOf(null)} allowEscape>
        <ConsoleGames console={gamesOf} />
      </Modal>}

      {viewing && <Modal title={viewing.name} onClose={() => setViewing(null)} allowEscape>
        <ConsoleSummary console={viewing} />
      </Modal>}
      {(creating || (detail && detail.id === sel)) && !delC && <Modal title={creating && !detail ? 'Novo cadastro de console' : `${onboarding ? 'Configurar' : 'Editar'} ${detail?.name ?? ''}`}
        onClose={() => { setSel(null); setDetail(null); setCreating(false); }}>
        <AdminConsoleWizard key={detail?.id ?? 'novo'} c={detail && detail.id === sel ? detail : null} onboarding={onboarding} publication={!registration}
          onCreated={(created) => { list.reload(); setOnboarding(true); setSel(created.id); setDetail(created); setCreating(false); }}
          onChange={() => { if (detail) load(detail.id); list.reload(); }} onDelete={detail && !(detail.owner_user_id && detail.owner_active !== false) ? () => askDelete(detail) : undefined} />
      </Modal>}
      {delC && (
        <Modal title="Excluir console" onClose={() => { if (!del_.busy) setDelC(null); }}>
          <div className="stack">
            <p style={{ margin: 0 }}>Excluir <b>{delC.name}</b>? Ele sai da operação e do painel; o histórico é mantido.</p>
            <Field label={`Digite o código do console para confirmar: ${delC.code}`}><input value={delTyped} onChange={(e) => setDelTyped(e.target.value.toUpperCase())} /></Field>
            <Field label="Motivo da exclusão" required><textarea maxLength={500} value={deleteReason} onChange={(e) => setDeleteReason(e.target.value)} /></Field>
            <div className="row"><BusyButton busy={del_.busy} busyLabel="Excluindo…" className="btn danger" disabled={del_.busy || delTyped !== delC.code || deleteReason.trim().length < 3} onClick={confirmDelete}>Excluir console</BusyButton>
              <button type="button" className="btn" disabled={del_.busy} onClick={() => setDelC(null)}>Cancelar</button></div>
            {del_.msg}
          </div>
        </Modal>)}
      {releaseC && (
        <Modal title="Liberar console" onClose={() => { if (!release_.busy) setReleaseC(null); }}>
          <div className="stack">
            <p style={{ margin: 0 }}>Confirmar liberação de conexão e trava operacional de <b>{releaseC.name}</b> ({releaseC.code})? Só prossegue se não houver sessão de jogo em andamento e se o agente confirmar o encerramento.</p>
            <Field label="Motivo da liberação (10 a 500 caracteres)" required>
              <textarea minLength={10} maxLength={500} value={releaseReason} onChange={(e) => setReleaseReason(e.target.value)} />
            </Field>
            <div className="row">
              <BusyButton busy={release_.busy} busyLabel="Liberando…" className="btn primary" disabled={release_.busy || releaseReason.trim().length < 10} onClick={confirmRelease}>Confirmar liberação</BusyButton>
              <button type="button" className="btn" disabled={release_.busy} onClick={() => setReleaseC(null)}>Cancelar</button>
            </div>
            {release_.msg}
          </div>
        </Modal>)}
    </div>
  );
}
