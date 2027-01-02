'use client';
import { useId, useState } from 'react';
import { ChevronDown, ChevronUp, Clipboard } from 'lucide-react';
import { Alert, Field, FieldHelp, Modal, StatusPill, Switch } from '@/components/ui';
import AdminHeader from './AdminHeader';
import { toast } from '@/components/Toaster';
import { ApiError, del, get, patch, post, safeErrorMessage } from '@/lib/api';
import { useApi } from '@/lib/hooks';
import { BusyButton, BusyControl } from '@/components/busy/Busy';
import { useActing } from '@/components/busy/useActing';
import { dateKey, dateTime, shortDateTime, shortDay, shortRange, shortTime } from '@/lib/format';
import { useAuth } from '@/lib/auth';
import { DataTable, DropdownActions, need, NewRecord, useAction, useDelete } from './common';
import styles from './agents.module.css';
import { formatOfferBand, offerTimeline } from '@/lib/agentCapacity';

const AGENT_STATUS: Record<string, string> = { online: 'online', offline: 'offline', degraded: 'instável', unknown: 'aguardando primeiro sinal' };
const AGENT_STATUS_TONE: Record<string, string> = { online: 'green', offline: 'red', degraded: 'amber', unknown: '' };
const MAX_VISIBLE_AGENT_CARDS = 5;

const EMPTY_AGENT = { name: '', host_name: '', endpoint_url: '', location: '', is_simulated: false, max_simultaneous_consoles: '' };
const EMPTY_CAPTURE = { agent_id: '', manufacturer: '', model: '', device_identifier: '', input_port: 'HDMI-1', supports_simultaneous_inputs: false };
const EMPTY_CONTROL = { agent_id: '', adapter_type: 'usb_controller_interface', identifier: '', manufacturer: '', model: '', authorized: false };

type AgentTokens = { agent_token: string; api_to_agent_token: string };
type AgentRow = Record<string, unknown>;
type ConfigTargetFile = { handle: FileSystemFileHandle; directory: string; empty: boolean };
type ConfigPickerWindow = Window & {
  showDirectoryPicker?: (options: { mode: 'readwrite'; id: string }) => Promise<FileSystemDirectoryHandle>;
};

function isLocalAgent(endpoint: string) {
  return /^http:\/\/127\.0\.0\.1(?=[:/]|$)/.test(endpoint);
}

function agentConfig(tokens: AgentTokens, endpoint: string, existing: Record<string, unknown> = {}) {
  return {
    api_url: isLocalAgent(endpoint) ? 'http://127.0.0.1:8000' : `${window.location.origin}/api`,
    listen_host: '127.0.0.1',
    listen_port: 8765,
    ...existing,
    agent_token: tokens.agent_token,
    api_to_agent_token: tokens.api_to_agent_token,
  };
}

async function readConfig(file: FileSystemFileHandle) {
  const text = (await (await file.getFile()).text()).replace(/^\uFEFF/, '');
  if (!text.trim()) return null;
  let data: unknown;
  try { data = JSON.parse(text); }
  catch { throw new Error('O config.json selecionado não contém JSON válido. Confira o arquivo antes de continuar.'); }
  need(data !== null && typeof data === 'object' && !Array.isArray(data), 'O config.json precisa conter um objeto JSON.');
  return data as Record<string, unknown>;
}

async function writeConfig(file: FileSystemFileHandle, config: Record<string, unknown>) {
  await commitConfig(await file.createWritable(), config);
}

async function commitConfig(writable: FileSystemWritableFileStream, config: Record<string, unknown>) {
  try {
    await writable.write(JSON.stringify(config, null, 2) + '\n');
    await writable.close();
  } catch (error) {
    await writable.abort().catch(() => {});
    throw error;
  }
}

function formValues<T extends Record<string, string | boolean>>(initial: T, row: Record<string, unknown>): T {
  return Object.fromEntries(Object.entries(initial).map(([key, value]) => [key,
    typeof value === 'boolean' ? row[key] === true : String(row[key] ?? value),
  ])) as T;
}

const CONFIG_HELP = 'Selecione a pasta que contém o config.json no PC do ConsoleAgent. Na instalação padrão, a pasta é E:\\LocadoraOnline\\locaplay\\agent. Autorize a pasta quando o navegador solicitar. O painel grava somente depois de confirmar a ação.';

type AgentOccupancy = {
  capacity: number;
  peak: number;
  observed_from: string;
  consoles: { id: string; code: string; name: string; unrestricted_hours: boolean }[];
  intervals: { starts_at: string; ends_at: string; consoles: string[] }[];
};

const dayMs = 24 * 60 * 60 * 1000;

function groupByDay<T extends { starts_at: string }>(items: T[]) {
  const groups = new Map<string, { key: string; label: string; items: T[] }>();
  for (const item of items) {
    const key = dateKey(item.starts_at) || item.starts_at;
    const group = groups.get(key);
    if (group) group.items.push(item);
    else groups.set(key, { key, label: shortDay(item.starts_at), items: [item] });
  }
  return Array.from(groups.values());
}

function weekStart(week: number) {
  const local = new Date(Date.now() - 3 * 60 * 60 * 1000);
  const day = Date.UTC(local.getUTCFullYear(), local.getUTCMonth(), local.getUTCDate(), 3);
  return day + (week * 7 - local.getUTCDay()) * dayMs;
}

function usageRange(start: string, end: string) {
  if (dateKey(start) === dateKey(end)) return shortRange(start, end, { omitSameDayDate: true });
  // A data final permanece explícita, inclusive quando o período termina à meia-noite.
  const compactDate = (value: string) => shortDay(value).replace(/^[^,]+, /, '');
  return `${compactDate(start)} ${shortTime(start)}–${compactDate(end)} ${shortTime(end)}`;
}

type CloudOrphanItem = {
  source: 'agent_config' | 'db_binding';
  key: string;
  label: string;
  reason_code: string;
  reason: string;
  has_other_fields: boolean;
  suspension_active: boolean;
};

type CloudOrphansResponse = {
  agent_online: boolean;
  agent_supports_cloud_v1: boolean;
  orphans: CloudOrphanItem[];
  legacy_in_use: CloudOrphanItem[];
};

function AgentCloudOrphans({ agentId, isSimulated }: { agentId: string; isSimulated: boolean }) {
  const [data, setData] = useState<CloudOrphansResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [removing, setRemoving] = useState<CloudOrphanItem | null>(null);
  const [confirmKey, setConfirmKey] = useState('');
  const [reason, setReason] = useState('');
  const [busy, setBusy] = useState(false);
  const [okMsg, setOkMsg] = useState('');

  if (isSimulated) return null;

  async function inspect() {
    setLoading(true);
    setError('');
    setOkMsg('');
    try {
      setData(await get<CloudOrphansResponse>(`/admin/agents/${agentId}/cloud-orphans`));
    } catch (failure) {
      setError(failure instanceof ApiError ? safeErrorMessage(failure) : 'Não foi possível inspecionar as entradas Cloud órfãs.');
    } finally {
      setLoading(false);
    }
  }

  async function confirmRemove() {
    if (!removing || confirmKey !== removing.key || reason.trim().length < 10 || busy) return;
    setBusy(true);
    setError('');
    setOkMsg('');
    try {
      await post(`/admin/agents/${agentId}/cloud-orphans/remove`, {
        source: removing.source,
        key: removing.key,
        confirm_key: confirmKey,
        reason: reason.trim(),
      });
      setRemoving(null);
      setConfirmKey('');
      setReason('');
      setOkMsg('Entrada órfã removida com sucesso.');
      await inspect();
    } catch (failure) {
      setError(failure instanceof ApiError ? safeErrorMessage(failure) : 'Não foi possível remover a entrada órfã.');
    } finally {
      setBusy(false);
    }
  }

  return (
    <details className={styles.capacitySection}>
      <summary>Entradas Cloud órfãs (PS5)</summary>
      <div className="stack" style={{ marginTop: 8 }}>
        <p className="small muted" style={{ margin: 0 }}>
          Inspeciona vínculos Cloud órfãos no banco e entradas legadas em <code>config.json</code>. Nenhuma entrada é removida sem confirmação explícita.
        </p>
        <div>
          <BusyButton className="btn sm" busy={loading} busyLabel="Inspecionando…" disabled={loading || busy} onClick={() => void inspect()}>
            Inspecionar entradas órfãs
          </BusyButton>
        </div>
        {okMsg && <Alert inline kind="ok">{okMsg}</Alert>}
        {error && <Alert inline kind="error">{error}</Alert>}
        {data && (
          <div className="stack" style={{ gap: 8 }}>
            {!data.agent_online && (
              <Alert inline kind="warn">Agente offline: somente órfãos do banco puderam ser verificados.</Alert>
            )}
            {data.agent_online && !data.agent_supports_cloud_v1 && (
              <Alert inline kind="warn">Agente desatualizado: atualize o ConsoleAgent para inspecionar entradas legadas do config.json.</Alert>
            )}
            {!data.orphans.length ? (
              <p role="status" className="small muted" style={{ margin: 0 }}>Nenhuma entrada Cloud órfã encontrada.</p>
            ) : (
              <ul className="stack" style={{ margin: 0, paddingLeft: 18, gap: 6 }}>
                {data.orphans.map((item) => (
                  <li key={`${item.source}:${item.key}`}>
                    <div className="spread" style={{ gap: 8, flexWrap: 'wrap' }}>
                      <div>
                        <strong>{item.label}</strong>
                        <div className="small muted">{item.reason}</div>
                        {item.has_other_fields && (
                          <div className="small muted">Somente <code>ps5_cloud_duid</code> será removido; os demais campos locais serão preservados.</div>
                        )}
                        {item.suspension_active && (
                          <div className="small err">Suspensão Cloud ativa: libere a suspensão antes de remover.</div>
                        )}
                      </div>
                      <button
                        type="button"
                        className="btn sm danger"
                        disabled={busy || item.suspension_active}
                        onClick={() => {
                          setConfirmKey('');
                          setReason('');
                          setRemoving(item);
                        }}
                      >
                        Remover
                      </button>
                    </div>
                  </li>
                ))}
              </ul>
            )}
            {!!data.legacy_in_use.length && (
              <p className="small muted" style={{ margin: 0 }}>
                {data.legacy_in_use.length} entrada(s) manual(is) do <code>config.json</code> ainda em uso como fallback.
              </p>
            )}
          </div>
        )}
        {removing && (
          <div className="stack" style={{ padding: 10, borderRadius: 8, border: '1px solid var(--line)' }}>
            <strong>Confirmar remoção de entrada órfã</strong>
            <p className="small" style={{ margin: 0 }}>
              Entrada: <code>{removing.key}</code> ({removing.label}). {removing.reason}
            </p>
            <Field label={`Digite a chave exatamente para confirmar: ${removing.key}`} required>
              <input value={confirmKey} disabled={busy} onChange={(e) => setConfirmKey(e.target.value)} />
            </Field>
            <Field label="Motivo da remoção (10 a 500 caracteres)" required>
              <textarea minLength={10} maxLength={500} value={reason} disabled={busy} onChange={(e) => setReason(e.target.value)} />
            </Field>
            <div className="row">
              <BusyButton
                busy={busy}
                busyLabel="Removendo…"
                className="btn danger sm"
                disabled={busy || confirmKey !== removing.key || reason.trim().length < 10}
                onClick={() => void confirmRemove()}
              >
                Confirmar remoção
              </BusyButton>
              <button type="button" className="btn sm" disabled={busy} onClick={() => setRemoving(null)}>
                Cancelar
              </button>
            </div>
          </div>
        )}
      </div>
    </details>
  );
}

function AgentCapacity({ value, id, defaultOpen = false }: { value?: AgentOccupancy; id: string; defaultOpen?: boolean }) {
  const { me } = useAuth();
  const [tab, setTab] = useState<'week' | 'recent'>('week');
  const tabsId = useId();
  const [week, setWeek] = useState(0);
  const canReport = me?.roles.some(role => role === 'admin' || role === 'superadmin');
  const usage = useApi<{ starts_at: string; ends_at: string; guaranteed: number; used_consoles: string[] }[]>(
    canReport && tab === 'recent' ? `/admin/agents/${id}/capacity-report` : null,
  );
  if (!value) return null;
  const start = weekStart(week);
  return <details className={styles.capacitySection} open={defaultOpen || undefined}>
    <summary>Vagas por horário · pico de ofertas: {value.peak}/{value.capacity}</summary>
    {value.peak > value.capacity && <p role="status">Há horários com mais ofertas do que a capacidade do agente.</p>}
    <ul>{value.consoles.map(console => <li key={console.id}>
      {console.code} · {console.name}{console.unrestricted_hours && ' · sem restrição semanal'}
    </li>)}</ul>
    <div role="tablist" aria-label="Capacidade do agente" className={`tabs ${styles.capacityTabs}`}>
      {(['week', ...(canReport ? ['recent'] as const : [])] as const).map(key => <button
        key={key} type="button" role="tab" id={`${tabsId}-${key}-tab`} aria-controls={`${tabsId}-${key}-panel`}
        aria-selected={tab === key} tabIndex={tab === key ? 0 : -1} className={tab === key ? 'on' : ''}
        onClick={() => setTab(key)} onKeyDown={event => {
          const tabs = Array.from(event.currentTarget.parentElement!.querySelectorAll<HTMLButtonElement>('[role="tab"]'));
          const index = tabs.indexOf(event.currentTarget);
          const next = event.key === 'Home' ? 0 : event.key === 'End' ? tabs.length - 1
            : event.key === 'ArrowRight' ? (index + 1) % tabs.length
              : event.key === 'ArrowLeft' ? (index + tabs.length - 1) % tabs.length : -1;
          if (next < 0) return;
          event.preventDefault();
          tabs[next].click();
          tabs[next].focus();
        }}>
        {key === 'week' ? 'Vagas por horário' : 'Uso recente'}
      </button>)}
    </div>
    <div role="tabpanel" id={`${tabsId}-week-panel`} aria-labelledby={`${tabsId}-week-tab`} hidden={tab !== 'week'} tabIndex={0}>
      <div className={styles.capacityHeader}>
        <div>
          <h4>Vagas por horário</h4>
          <p className={`small muted ${styles.tzNote}`}>Mostra a oferta de vagas dos consoles vinculados (não são reservas confirmadas). Sessões reais ficam em Uso recente. Horários no fuso de Fortaleza (UTC-3).</p>
        </div>
        <div className="row">
          <button type="button" className="btn sm" disabled={week === 0} onClick={() => setWeek(week - 1)}>Semana anterior</button>
          <button type="button" className="btn sm" onClick={() => setWeek(week + 1)}>Próxima semana</button>
        </div>
      </div>
      <div className={styles.capacityWeek} aria-label="Vagas por horário">
        <div className={styles.timelineLegend} aria-label="Legenda">
          <span><i className={styles.timelineFree} />Vagas livres</span><span><i className={styles.timelineIdle} />Sem console ofertado</span>
          <span><i className={styles.timelineFull} />Lotado</span><span><i className={styles.timelineExcess} />Excesso</span>
        </div>
        {Array.from({ length: 7 }, (_, day) => {
          const startDay = start + day * dayMs;
          const endDay = startDay + dayMs;
          const bands = offerTimeline(value.intervals, value.capacity, startDay, endDay, Date.parse(value.observed_from));
          return <section key={startDay} className={styles.capacityDay}>
            <strong className={styles.capacityDayLabel}>{shortDay(startDay)}</strong>
            {bands.length ? <div className={styles.timelineDay}>
              <div className={styles.timelineTrack} aria-hidden="true">{bands.map(band => {
                const labels = formatOfferBand(band, value.capacity);
                const className = band.kind === 'idle' ? styles.timelineIdle : band.kind === 'excess' ? styles.timelineExcess : band.kind === 'full' ? styles.timelineFull : styles.timelineFree;
                return <span key={band.start} className={className} style={{ flex: `${band.end - band.start} 1 0` }} title={labels.title}>{labels.track}</span>;
              })}</div>
              <ul className={styles.timelineBands}>{bands.map(band => {
                const labels = formatOfferBand(band, value.capacity);
                return <li key={band.start}><b>{shortTime(band.start)}–{band.end === endDay ? '24:00' : shortTime(band.end)}:</b> {labels.detail}</li>;
              })}</ul>
            </div> : <span className={`small muted ${styles.capacityEmpty}`}>Período anterior à consulta ou indisponível</span>}
          </section>;
        })}
      </div>
    </div>
    {canReport && <div role="tabpanel" id={`${tabsId}-recent-panel`} aria-labelledby={`${tabsId}-recent-tab`} hidden={tab !== 'recent'} tabIndex={0}>
      {tab === 'recent' && <>
      <div className={styles.capacityHeader}>
        <div>
          <h4>Uso recente</h4>
          <p className={`small muted ${styles.tzNote}`}>Últimos sete dias · Horários no fuso de Fortaleza (UTC-3).</p>
        </div>
      </div>
      {usage.error?.message ? <Alert inline kind="error">{usage.error.message}</Alert>
        : !usage.data ? <div className="skeleton" role="status" aria-label="Carregando registros" style={{ height: 120 }} />
          : !usage.data.length ? <div className="empty">Nenhum registro encontrado.</div>
            : <div className={`${styles.dayGroups} ${styles.usageGroups}`} aria-label="Uso dos últimos sete dias">
              {groupByDay(usage.data).map((group) => <section key={group.key} className={styles.dayGroup}>
                <strong>{group.label}</strong>
                <ul>{group.items.map((span) => <li key={`${span.starts_at}-${span.ends_at}`}>
                  <span className={styles.usageTime}>{usageRange(span.starts_at, span.ends_at)}</span>
                  <span className={styles.usageGuaranteed}>{span.guaranteed} {span.guaranteed === 1 ? 'oferta' : 'ofertas'}</span>
                  <span className={`muted ${styles.usageConsoleNames}`}>{span.used_consoles.join(', ') || 'Nenhum'}</span>
                  <details className={styles.usageConsoleDetails}>
                    <summary>{span.used_consoles.length} {span.used_consoles.length === 1 ? 'console' : 'consoles'}</summary>
                    <span>{span.used_consoles.join(', ') || 'Nenhum'}</span>
                  </details>
                </li>)}</ul>
              </section>)}
            </div>}
      </>}
    </div>}
  </details>;
}

function AgentFields({ value, onChange }: { value: typeof EMPTY_AGENT; onChange: (value: typeof EMPTY_AGENT) => void }) {
  return <>
    <Field label="Nome" help="Nome exibido no painel."><input value={value.name} onChange={(e) => onChange({ ...value, name: e.target.value })} /></Field>
    <Field label="Consoles simultâneos que este PC suporta" required>
      <input type="number" min={1} step={1} required value={value.max_simultaneous_consoles}
        onChange={e => onChange({ ...value, max_simultaneous_consoles: e.target.value })} />
    </Field>
    <Field label="Host" help="Nome de rede ou IP do computador do agente."><input maxLength={253} value={value.host_name} onChange={(e) => onChange({ ...value, host_name: e.target.value })} /></Field>
    <Field label="Endpoint do agente" help="Endereço que o FastAPI consegue alcançar. Para outro PC, use HTTPS acessível pela rede ou VPN." hint="No mesmo PC do FastAPI em homologação: http://127.0.0.1:8765"><input maxLength={500} value={value.endpoint_url} onChange={(e) => onChange({ ...value, endpoint_url: e.target.value })} placeholder="https://agente-01.vpn.local" /></Field>
    <Field label="Localização" help="Local físico do agente."><input maxLength={120} value={value.location} onChange={(e) => onChange({ ...value, location: e.target.value })} /></Field>
  </>;
}

function agentPayload(value: typeof EMPTY_AGENT) {
  const { is_simulated, ...agent } = value;
  need(agent.name.trim().length >= 2, 'Informe o nome do agente (mínimo 2 caracteres).');
  need(agent.host_name.trim(), 'Informe o host do agente.');
  const endpoint = agent.endpoint_url.trim();
  need(!endpoint || endpoint.startsWith('https://') || isLocalAgent(endpoint), 'Use HTTPS ou o endereço local do FastAPI em homologação.');
  const capacity = Number(agent.max_simultaneous_consoles);
  need(Number.isInteger(capacity) && capacity >= 1, 'Informe uma capacidade inteira de pelo menos 1.');
  return { ...agent, max_simultaneous_consoles: capacity, endpoint_url: endpoint || null };
}

async function chooseConfig() {
  const browser = window as ConfigPickerWindow;
  if (!browser.showDirectoryPicker) return;
  let directory: FileSystemDirectoryHandle;
  try {
    directory = await browser.showDirectoryPicker({ mode: 'readwrite', id: 'consoleagent-config' });
  } catch (error) {
    if (error instanceof DOMException && error.name === 'AbortError') {
      throw new Error('A seleção foi cancelada ou o navegador bloqueou a pasta. Selecione a pasta agent, clique em Selecionar pasta na janela do Windows e, se aparecer um aviso do navegador, clique em Permitir.');
    }
    if (error instanceof DOMException && (error.name === 'SecurityError' || error.name === 'NotAllowedError')) {
      throw new Error('O navegador não autorizou a pasta. Abra o painel em uma aba normal do Chrome ou Edge, no PC do ConsoleAgent, e tente novamente.');
    }
    throw error;
  }
  try {
    const handle = await directory.getFileHandle('config.json');
    const existing = await readConfig(handle);
    return { handle, directory: directory.name, empty: existing === null };
  } catch (error) {
    if (error instanceof DOMException && error.name === 'NotFoundError') {
      throw new Error('A pasta selecionada não contém config.json. Selecione a pasta locaplay\\agent do ConsoleAgent.');
    }
    throw error;
  }
}

function supportsConfigPicker() {
  if (typeof window === 'undefined') return false;
  const browser = window as ConfigPickerWindow;
  return Boolean(browser.showDirectoryPicker);
}

function ConfigTarget({ file, onFile, disabled }: {
  file: ConfigTargetFile | null; onFile: (file: ConfigTargetFile | null) => void; disabled: boolean;
}) {
  const [feedback, setFeedback] = useState('');
  const [selecting, setSelecting] = useState(false);
  const supported = supportsConfigPicker();
  if (!supported) return <p className="small muted">Use Chrome ou Edge para autorizar a gravação no config.json.</p>;
  return <div className="stack">
    <div className="row">
      <button type="button" className="btn sm" disabled={disabled || selecting} onClick={async () => {
        setSelecting(true);
        setFeedback('');
        try {
          const selected = await chooseConfig();
          if (!selected) return;
          onFile(selected);
        } catch (error) {
          setFeedback(error instanceof Error ? error.message : 'Não foi possível selecionar a pasta.');
        } finally { setSelecting(false); }
      }}>{selecting ? 'Aguardando seleção…' : file ? 'Trocar pasta selecionada' : 'Selecionar pasta'}</button>
      <FieldHelp text={CONFIG_HELP} />
    </div>
    {file && <div role="status">
      <strong>Arquivo selecionado</strong> <code>{file.directory}/{file.handle.name}</code>
      {file.empty && <p className="small muted">O arquivo está vazio. Ao confirmar, o painel vai gerar a configuração básica com os tokens do agente.</p>}
    </div>}
    {!file && !feedback && !selecting && <p className="small muted">Nenhuma pasta autorizada. Confirme a seleção na janela do Windows.</p>}
    {feedback && <p className="small" role="alert">{feedback}</p>}
  </div>;
}

const ACTIONS = [
  ['edit', 'Editar agente'],
  ['rotate', 'Rotacionar tokens'],
  ['delete', 'Excluir agente'],
] as const;

const START_AGENT_COMMAND = [
  "Set-Location 'E:\\LocadoraOnline\\locaplay\\agent'",
  '& "$env:LOCALAPPDATA\\Timedefora\\agent-venv\\Scripts\\python.exe" -m consoleagent --config .\\config.json',
].join('\n');

function AgentStartup() {
  return (
    <section className={styles.startup} aria-labelledby="agent-startup-title">
      <div className={styles.startupHeader}>
        <h3 id="agent-startup-title">Iniciar o ConsoleAgent no Windows</h3>
        <button className="btn sm" type="button" onClick={async () => {
          try {
            await navigator.clipboard.writeText(START_AGENT_COMMAND);
            toast('ok', 'Comando copiado.');
          } catch {
            toast('error', 'Não foi possível copiar o comando. Selecione-o e use Ctrl+C.');
          }
        }}><Clipboard size={15} aria-hidden /> Copiar comando</button>
      </div>
      <pre tabIndex={0} aria-label="Comando PowerShell"><code>{START_AGENT_COMMAND}</code></pre>
      <ol className="small">
        <li>Se o agente estiver rodando, encerre-o com <kbd>Ctrl+C</kbd>.</li>
        <li>No PC do agente, abra o PowerShell, cole o comando e pressione <kbd>Enter</kbd>. Mantenha a janela aberta enquanto o agente estiver em uso.</li>
        <li>Aguarde o status <strong>Online</strong>. Depois, abra <a className="link-purple" href="/admin/contas-psn">Contas PSN</a> para vincular a conta.</li>
      </ol>
    </section>
  );
}

function AgentActions({ agent, credentials, onCredentials, onChange, onClose, initialSummary }: {
  agent: AgentRow; credentials?: AgentTokens; onCredentials: (value: AgentTokens | null) => void;
  onChange: (rotated?: boolean) => void; onClose: () => void; initialSummary?: string;
}) {
  const [action, setAction] = useState('');
  const [record, setRecord] = useState(agent);
  const [draft, setDraft] = useState(() => formValues(EMPTY_AGENT, agent));
  const [reason, setReason] = useState('');
  const [password, setPassword] = useState('');
  const [summary, setSummary] = useState(initialSummary ?? '');
  const [error, setError] = useState('');
  const [conflicts, setConflicts] = useState<AgentOccupancy['intervals']>([]);
  const [busy, setBusy] = useState(false);
  const [deleted, setDeleted] = useState(false);
  const endpoint = String(record.endpoint_url ?? '');
  const showCredentials = credentials && !deleted && (action === 'rotate' || (!action && Boolean(initialSummary)));

  async function execute() {
    if (!action || busy || deleted) return;
    setBusy(true);
    setError('');
    setConflicts([]);
    setSummary('');
    try {
      const base = `/admin/agents/${agent.id}`;
      switch (action) {
        case 'edit': {
          const payload = agentPayload(draft);
          await patch(base, payload);
          setRecord({ ...record, ...payload });
          setSummary('Dados do agente atualizados.');
          break;
        }
        case 'rotate': {
          const tokens = await post<AgentTokens>(`${base}/rotate-credentials`);
          onCredentials(tokens);
          setSummary('Novos tokens gerados. Os anteriores foram invalidados.');
          break;
        }
        case 'delete':
          need(reason.trim(), 'Informe o motivo da exclusão.');
          need(password, 'Confirme a senha da sua conta.');
          await del(base, { reason: reason.trim(), password });
          setDeleted(true);
          onCredentials(null);
          setSummary('Agente excluído.');
          break;
      }
      if (action !== 'rotate') setAction('');
      onChange(action === 'rotate');
    } catch (failure) {
      if (failure instanceof ApiError && Array.isArray(failure.data.conflicts)) {
        setConflicts(failure.data.conflicts);
      }
      setError(failure instanceof Error ? failure.message : 'Não foi possível executar a ação.');
    } finally { setPassword(''); setBusy(false); }
  }

  return <Modal title="Ações do agente" onClose={() => { if (!busy) onClose(); }}>
    <div className={`stack ${styles.actionsBody}`}>
      <div className={`${styles.overview} ${action === 'edit' ? styles.overviewEdit : ''}`}>
        {action !== 'edit' && <dl className={`kv ${styles.agentDetails}`}>
          <dt>Nome</dt><dd>{String(record.name)}</dd>
          <dt>Host</dt><dd>{String(record.host_name)}</dd>
          <dt>Endpoint</dt><dd>{endpoint || '—'}</dd>
          <dt>Localização</dt><dd>{String(record.location || '—')}</dd>
          <dt>Status</dt><dd><StatusPill status={String(agent.status)} map={AGENT_STATUS} /></dd>
          <dt>Último heartbeat</dt><dd>{shortDateTime(agent.last_heartbeat_at as string)}</dd>
        </dl>}
        {/* Card #335 (exceção intencional): na tabela de agentes a coluna Ações abre este modal por botão direto.
            Aqui o <select> já exibe imediatamente o formulário ou aviso de confirmação (edição de campos,
            rotação de tokens com invalidação ou exclusão com motivo e senha), e o botão abaixo é o submit
            de confirmação — disparar no onChange removeria a etapa de preenchimento/confirmação. */}
        {!deleted && <form className="stack" onSubmit={(event) => { event.preventDefault(); void execute(); }}>
        <Field label="Ação"><select value={action} disabled={busy} onChange={(event) => {
          setAction(event.target.value);
          setPassword('');
          setSummary('');
          setError('');
        }}>
          <option value="">Selecione uma ação</option>
          {ACTIONS.map(([value, label]) => <option key={value} value={value}>{label}</option>)}
        </select></Field>
        {action === 'edit' && <div className={styles.editFields}><AgentFields value={draft} onChange={setDraft} /></div>}
        {action === 'rotate' && <p className="small muted">Ao executar, os tokens atuais serão invalidados. Copie os novos valores para o config.json e reinicie o ConsoleAgent.</p>}
        {action === 'delete' && <><Field label="Motivo da exclusão" required>
          <textarea value={reason} onChange={(event) => setReason(event.target.value)} maxLength={500} rows={3} />
        </Field><Field label="Senha da sua conta" required>
          <input type="password" autoComplete="current-password" maxLength={1024} value={password} onChange={(event) => setPassword(event.target.value)} />
        </Field></>}
        <BusyButton busy={busy} busyLabel="Executando…" className={`btn ${action === 'delete' ? 'danger' : 'primary'} ${styles.actionSubmit}`} type="submit"
          disabled={!action || busy || (action === 'delete' && (!reason.trim() || !password))}>Executar</BusyButton>
        </form>}
      </div>
      <AgentCapacity value={agent.occupancy as AgentOccupancy | undefined} id={String(agent.id)} />
      <AgentCloudOrphans agentId={String(agent.id)} isSimulated={Boolean(agent.is_simulated)} />
      {summary && <p role="status">{summary}</p>}
      {error && <p role="alert" className="field invalid"><span className="err">{error}</span></p>}
      {!!conflicts.length && <div className={styles.dayGroups} aria-label="Conflitos de horário">
        {groupByDay(conflicts).map((group) => <section key={group.key} className={styles.dayGroup}>
          <strong>{group.label}</strong>
          <ul>{group.items.map((span) => <li key={`${span.starts_at}-${span.ends_at}`}>
            <span>{shortRange(span.starts_at, span.ends_at, { omitSameDayDate: true })}</span>
            <span>{span.consoles.join(', ')}</span>
          </li>)}</ul>
        </section>)}
      </div>}
      {showCredentials && <>
        <section className={styles.startup} aria-labelledby="agent-credentials-title">
          <h3 id="agent-credentials-title">Como aplicar os tokens</h3>
          <ol className="small">
            <li>No computador que executa o ConsoleAgent, abra o <code>config.json</code> usado na inicialização. Por padrão, ele fica na pasta <code>agent</code> do projeto.</li>
            <li>Ao rotacionar, os tokens anteriores perdem a validade. Use os botões <strong>Copiar</strong> para substituir os valores de <code>agent_token</code> e <code>api_to_agent_token</code>. Mantenha as aspas, as vírgulas e as demais configurações.</li>
          </ol>
          {(['agent_token', 'api_to_agent_token'] as const).map((key) => <div key={key} className={styles.tokenRow}>
            <label className="field">
              {key}
              <input readOnly value={credentials[key]} spellCheck={false} autoComplete="off" />
            </label>
            <button className="btn sm" type="button" aria-label={`Copiar ${key}`} onClick={async () => {
              try { await navigator.clipboard.writeText(credentials[key]); toast('ok', 'Token copiado.'); }
              catch { toast('error', 'Não foi possível copiar. Selecione o token e use Ctrl+C.'); }
            }}><Clipboard size={15} aria-hidden /> Copiar</button>
          </div>)}
          <p className="small">Salve o arquivo <code>config.json</code>.</p>
        </section>
        <AgentStartup />
      </>}
    </div>
  </Modal>;
}

function AgentCard({ agent, expanded, onToggle, onManage }: {
  agent: AgentRow; expanded: boolean; onToggle: () => void; onManage: () => void;
}) {
  const bodyId = useId();
  const name = String(agent.name);
  const status = String(agent.status);
  const capacity = Number(agent.max_simultaneous_consoles);
  const linked = Number(agent.linked_consoles ?? 0);
  const activeSessions = Number(agent.active_sessions ?? 0);
  const occupancy = agent.occupancy as AgentOccupancy | undefined;
  const freeConsoles = Math.max(0, capacity - linked);

  return (
    <article className={`card ${styles.agentCard}`} data-expanded={expanded ? 'true' : 'false'}>
      <div className={styles.agentCardHeader}>
        <div className={styles.agentCardTitleGroup}>
          <div className={styles.agentCardHeadingRow}>
            <h3>{name}</h3>
            <StatusPill status={status} map={AGENT_STATUS} tone={AGENT_STATUS_TONE[status]} />
          </div>
          <p className={`small muted ${styles.agentCardSummary}`}>
            {linked}/{capacity} consoles · {activeSessions} {activeSessions === 1 ? 'sessão ativa' : 'sessões ativas'}
            {occupancy ? ` · pico de ofertas ${occupancy.peak}/${occupancy.capacity}` : ''}
          </p>
        </div>
        <div className={styles.agentCardActions}>
          <button type="button" className="btn sm" onClick={onManage}>Gerenciar agente</button>
          <button
            type="button"
            className={`btn sm ${styles.agentToggleBtn}`}
            aria-expanded={expanded}
            aria-controls={bodyId}
            aria-label={`${expanded ? 'Retrair' : 'Expandir'} ${name}`}
            onClick={onToggle}
          >
            {expanded ? <ChevronUp size={15} aria-hidden /> : <ChevronDown size={15} aria-hidden />}
            <span>{expanded ? 'Retrair' : 'Expandir'}</span>
          </button>
        </div>
      </div>
      {expanded && (
        <div id={bodyId} className={`stack ${styles.agentCardBody}`}>
          <dl className={styles.timelineFacts}>
            <div><dt>Capacidade</dt><dd>{String(agent.max_simultaneous_consoles)} simultâneos</dd></div>
            <div><dt>Consoles vinculados ativos</dt><dd>{String(agent.linked_consoles ?? '—')}</dd></div>
            <div><dt>Vaga de console</dt><dd>{freeConsoles} vaga(s)
              {linked > capacity && ` · ${linked - capacity} além da capacidade`}</dd></div>
            <div><dt>Sessões ativas agora</dt><dd>{activeSessions}</dd></div>
          </dl>
          {linked < capacity && (
            <p role="status" className="small" style={{ margin: 0 }}>
              Até {capacity - linked} vaga(s) podem ficar sem console ofertado (ociosas) por falta de consoles vinculados.
            </p>
          )}
          <AgentCapacity id={String(agent.id)} value={occupancy} defaultOpen />
        </div>
      )}
    </article>
  );
}

export default function Agents() {
  const agents = useApi<Record<string, unknown>[]>('/admin/agents', 15000);
  const caps = useApi<Record<string, unknown>[]>('/admin/capture-devices');
  const ctls = useApi<Record<string, unknown>[]>('/admin/control-adapters');
  const [a, setA] = useState(EMPTY_AGENT);
  const [c, setC] = useState(EMPTY_CAPTURE);
  const [k, setK] = useState(EMPTY_CONTROL);
  const [cId, setCId] = useState('');
  const [kId, setKId] = useState('');
  const [credentialsByAgent, setCredentialsByAgent] = useState<Record<string, AgentTokens>>({});
  const [selectedAgent, setSelectedAgent] = useState<{ row: AgentRow; summary?: string } | null>(null);
  const [expandedAgents, setExpandedAgents] = useState<Record<string, boolean>>({});
  const [configFile, setConfigFile] = useState<ConfigTargetFile | null>(null);
  const { run, msg, busy } = useAction();
  const { isActing, act } = useActing();
  const deletion = useDelete();
  const agentOpts = agents.data?.filter((x) => !x.is_simulated).map((x) => <option key={String(x.id)} value={String(x.id)}>{String(x.name)}</option>);
  const hasExpandedAgent = Boolean(agents.data?.some((agent) => expandedAgents[String(agent.id)]));

  function saveCredentials(id: string, value: AgentTokens | null) {
    setCredentialsByAgent((current) => {
      const next = { ...current };
      if (value) next[id] = value;
      else delete next[id];
      return next;
    });
  }

  return (
    <div className="stack">
      <AdminHeader eyebrow="Consoles" title="Agentes locais e dispositivos" subtitle="PC ao lado dos consoles: captura, encode, stream e interfaces de controle." />
      {agents.data && <div className="grid3">
        <div className="card"><span className="small muted">Capacidade total · agentes online</span><h2>{agents.data.filter(a => a.status === 'online').reduce((sum, a) => sum + Number(a.max_simultaneous_consoles), 0)}</h2></div>
        <div className="card"><span className="small muted">Sessões em uso agora</span><h2>{agents.data.reduce((sum, a) => sum + Number(a.active_sessions ?? 0), 0)}</h2></div>
        <div className="card"><span className="small muted">Consoles vinculados ativos</span><h2>{agents.data.reduce((sum, a) => sum + Number(a.linked_consoles ?? 0), 0)}</h2></div>
      </div>}
      {msg}
      {deletion.dialog}
      {selectedAgent && <AgentActions key={String(selectedAgent.row.id)} agent={agents.data?.find((agent) => agent.id === selectedAgent.row.id) ?? selectedAgent.row}
        credentials={credentialsByAgent[String(selectedAgent.row.id)]}
        onCredentials={(value) => saveCredentials(String(selectedAgent.row.id), value)}
        initialSummary={selectedAgent.summary} onChange={(rotated) => {
          if (rotated) {
            const resetHeartbeat = (agent: AgentRow) => ({ ...agent, status: 'unknown', last_heartbeat_at: null });
            agents.setData((rows) => rows?.map((agent) => agent.id === selectedAgent.row.id ? resetHeartbeat(agent) : agent) ?? null);
            setSelectedAgent({ ...selectedAgent, row: resetHeartbeat(selectedAgent.row) });
          }
          void agents.reload();
        }} onClose={() => setSelectedAgent(null)} />}
      <section className="card stack"><h2>Agentes</h2>
        <NewRecord title="Novo agente" onClose={() => { setA(EMPTY_AGENT); setConfigFile(null); }}>{(close) => <>
          <div className="grid3 agent-new-fields">
            <AgentFields value={a} onChange={setA} />
            <Switch label="Agente SIMULADO (desenvolvimento)" help="Agente de desenvolvimento que opera sem console físico." checked={a.is_simulated} onChange={(is_simulated) => setA({ ...a, is_simulated })} />
          </div>
          {!a.is_simulated && <ConfigTarget file={configFile} onFile={setConfigFile} disabled={busy} />}
          <BusyButton shared className="btn primary" busy={busy} busyLabel="Salvando…" disabled={busy} onClick={() => run(async () => {
            const payload = agentPayload(a);
            const file = a.is_simulated ? null : configFile;
            const existing = file ? (await readConfig(file.handle)) ?? undefined : undefined;
            const result = await post<AgentTokens & { id: string }>('/admin/agents', { ...payload, is_simulated: a.is_simulated });
            let summary = 'Agente cadastrado. Aguardando o primeiro sinal.';
            if (!a.is_simulated) {
              const config = agentConfig(result, payload.endpoint_url ?? '', existing);
              saveCredentials(result.id, { agent_token: result.agent_token, api_to_agent_token: result.api_to_agent_token });
              if (file) {
                try {
                  await writeConfig(file.handle, config);
                  summary = 'Agente cadastrado e tokens gravados no config.json. Inicie ou reinicie o ConsoleAgent.';
                } catch {
                  summary = 'Agente cadastrado. A gravação falhou. Aplique os tokens seguindo as instruções abaixo.';
                }
              } else {
                summary = 'Agente cadastrado. Aplique os tokens seguindo as instruções abaixo.';
              }
            }
            agents.reload();
            close();
            setSelectedAgent({ row: { ...payload, id: result.id, status: 'unknown' }, summary });
          })}>{!a.is_simulated && configFile ? 'Cadastrar e atualizar config.json' : 'Cadastrar'}</BusyButton>
        </>}</NewRecord>
        <DataTable rows={agents.data} error={agents.error?.message} cols={[['Nome', (r) => String(r.name)], ['Host', (r) => String(r.host_name)], ['Status', (r) => <StatusPill status={String(r.status)} map={AGENT_STATUS} tone={({ online: 'green', offline: 'red', degraded: 'amber', unknown: '' } as Record<string, string>)[String(r.status)]} />], ['Simulado', (r) => (r.is_simulated ? 'sim' : 'não')],
          ['Proprietários', (r) => (r.is_simulated ? '—' : <BusyControl busy={isActing(`agent:${r.id}`)} label="Salvando…">{(working) => <Switch title="Proprietários podem escolher este agente ao cadastrar o console" label="Liberado"
            checked={Boolean(r.available_to_owners)} disabled={working} onChange={(on) => void act(`agent:${r.id}`, () => run(async () => {
              await patch(`/admin/agents/${r.id}`, { available_to_owners: on }); await agents.reload();
            }, on ? 'Agente liberado para proprietários.' : 'Agente retirado da lista dos proprietários.'))} />}</BusyControl>)],
          ['Pico de ofertas', r => {
            const occupancy = r.occupancy as AgentOccupancy | undefined;
            return occupancy ? `${occupancy.peak}/${occupancy.capacity}` : '—';
          }],
          ['Consoles vinculados', r => String(r.linked_consoles ?? '—')],
          ['Vaga de console', r => {
            const available = Number(r.max_simultaneous_consoles) - Number(r.linked_consoles ?? 0);
            return available > 0 ? `${available} vaga(s)` : available === 0 ? 'Nenhuma' : `Nenhuma; ${-available} além da capacidade`;
          }],
          ['Último heartbeat', (r) => dateTime(r.last_heartbeat_at as string)], ['Ações', (r) => <DropdownActions label={`Ações de ${String(r.name)}`} actions={[{ id: 'manage', label: 'Gerenciar agente', execute: () => setSelectedAgent({ row: r }) }]} />]]} />
        <p className="small muted">Vaga de console é a capacidade menos consoles vinculados ativos. Em Vagas por horário, cada faixa mostra a oferta dos consoles (não reservas confirmadas).</p>
        {agents.data && agents.data.length > 0 && (
          <div className={styles.agentCardsWrap}>
            {agents.data.length > MAX_VISIBLE_AGENT_CARDS && (
              <p className={`small muted ${styles.agentCardsHint}`}>
                Mostrando até {MAX_VISIBLE_AGENT_CARDS} cards por vez ({agents.data.length} agentes cadastrados). Role a lista para ver os demais.
              </p>
            )}
            <div
              className={[
                styles.agentCardsList,
                agents.data.length > MAX_VISIBLE_AGENT_CARDS ? styles.agentCardsScrollable : '',
                hasExpandedAgent ? styles.agentCardsHasExpanded : '',
              ].filter(Boolean).join(' ')}
              data-testid="agent-cards-list"
              role="region"
              aria-label="Cards dos agentes"
            >
              {agents.data.map(agent => {
                const agentId = String(agent.id);
                return (
                  <AgentCard
                    key={agentId}
                    agent={agent}
                    expanded={Boolean(expandedAgents[agentId])}
                    onToggle={() => setExpandedAgents(prev => ({ ...prev, [agentId]: !prev[agentId] }))}
                    onManage={() => setSelectedAgent({ row: agent })}
                  />
                );
              })}
            </div>
          </div>
        )}
      </section>
      <section className={`card stack ${styles.captureCard}`}>
        <div className={styles.captureHead}>
          <h2>Capturadoras HDMI</h2>
          <p className="small muted">Cada console precisa de uma entrada de captura independente. Saída HDMI de notebook não é capturadora. Respeite HDCP/DRM.</p>
        </div>
        <NewRecord title="Nova capturadora" editingTitle={cId ? "Editar capturadora" : undefined} onClose={() => { setCId(''); setC(EMPTY_CAPTURE); }}>{(close) => <><div className="grid3"><Field label="Agente" help="Computador que controla o dispositivo."><select value={c.agent_id} onChange={(e) => setC({ ...c, agent_id: e.target.value })}><option value="">Selecione</option>{agentOpts}</select></Field>
          <Field label="Fabricante" help="Empresa responsável pelo equipamento."><input value={c.manufacturer} onChange={(e) => setC({ ...c, manufacturer: e.target.value })} /></Field>
          <Field label="Modelo" help="Modelo do equipamento."><input value={c.model} onChange={(e) => setC({ ...c, model: e.target.value })} /></Field>
          <Field label="Device ID" help="Identificador da capturadora no sistema operacional."><input value={c.device_identifier} onChange={(e) => setC({ ...c, device_identifier: e.target.value })} /></Field>
          <Field label="Entrada" help="Porta física que recebe o sinal HDMI."><input value={c.input_port} onChange={(e) => setC({ ...c, input_port: e.target.value })} /></Field>
          <Switch label="Captura entradas simultaneamente" help="O dispositivo consegue transmitir várias entradas ao mesmo tempo." checked={c.supports_simultaneous_inputs} onChange={(supports_simultaneous_inputs) => setC({ ...c, supports_simultaneous_inputs })} /></div>
        <BusyButton shared className="btn primary" busy={busy} busyLabel="Salvando…" disabled={busy} onClick={() => run(async () => {
          need(c.agent_id, 'Selecione o agente da capturadora.');
          need(c.manufacturer.trim() && c.model.trim(), 'Informe fabricante e modelo da capturadora.');
          need(c.device_identifier.trim(), 'Informe o Device ID da capturadora.');
          need(c.input_port.trim(), 'Informe a entrada (ex.: HDMI-1).');
          if (cId) await patch(`/admin/capture-devices/${cId}`, c);
          else await post('/admin/capture-devices', c); caps.reload(); close(); }, cId ? 'Capturadora atualizada.' : 'Capturadora cadastrada.')}>{cId ? 'Salvar' : 'Cadastrar'}</BusyButton></>}</NewRecord>
        <DataTable rows={caps.data} error={caps.error?.message} cols={[['Agente', (r) => String(r.agent_name)], ['Dispositivo', (r) => `${r.manufacturer} ${r.model}`], ['ID / entrada', (r) => `${r.device_identifier} · ${r.input_port}`],
          ['Em uso', (r) => (r.used_by_console ? 'sim' : 'não')], ['Ações', (r) => <DropdownActions label={`Ações da capturadora ${String(r.model)}`} actions={[
            { id: 'edit', label: 'Editar', execute: () => { setC(formValues(EMPTY_CAPTURE, r)); setCId(String(r.id)); } },
            { id: 'delete', label: 'Excluir', execute: () => deletion.remove(`/admin/capture-devices/${r.id}`, 'Excluir capturadora?', (request) => run(async () => { await request(); caps.reload(); }, 'Exclusão concluída.')) },
          ]} />]]} />
      </section>
      <section className="card stack"><h2>Adaptadores de controle</h2>
        <NewRecord title="Novo adaptador" editingTitle={kId ? "Editar adaptador" : undefined} onClose={() => { setKId(''); setK(EMPTY_CONTROL); }}>{(close) => <><div className="grid3"><Field label="Agente" help="Computador que controla o dispositivo."><select value={k.agent_id} onChange={(e) => setK({ ...k, agent_id: e.target.value })}><option value="">Selecione</option>{agentOpts}</select></Field>
          <Field label="Tipo" help="Interface usada para enviar comandos."><select value={k.adapter_type} onChange={(e) => setK({ ...k, adapter_type: e.target.value })}><option value="usb_controller_interface">Interface USB</option><option value="bluetooth_controller_interface">Interface Bluetooth</option><option value="remote_play_input">Entrada via Remote Play</option><option value="other">Outro</option></select></Field>
          <Field label="Identificador" help="Identificador usado pelo agente para localizar o adaptador."><input value={k.identifier} onChange={(e) => setK({ ...k, identifier: e.target.value })} /></Field>
          <Switch label="Compatível e autorizado (verificado)" help="Autoriza o uso deste adaptador após verificar a compatibilidade." checked={k.authorized} onChange={(authorized) => setK({ ...k, authorized })} /></div>
        <BusyButton shared className="btn primary" busy={busy} busyLabel="Salvando…" disabled={busy} onClick={() => run(async () => {
          need(k.agent_id, 'Selecione o agente do adaptador de controle.');
          need(k.identifier.trim(), 'Informe o identificador do adaptador.');
          if (kId) await patch(`/admin/control-adapters/${kId}`, k);
          else await post('/admin/control-adapters', k); ctls.reload(); close(); }, kId ? 'Adaptador atualizado.' : 'Adaptador cadastrado.')}>{kId ? 'Salvar' : 'Cadastrar'}</BusyButton></>}</NewRecord>
        <DataTable rows={ctls.data} error={ctls.error?.message} cols={[['Agente', (r) => String(r.agent_name)], ['Tipo', (r) => String(r.adapter_type)], ['Identificador', (r) => String(r.identifier)],
          ['Autorizado', (r) => (r.authorized ? 'sim' : 'não')], ['Em uso', (r) => (r.used_by_console ? 'sim' : 'não')],
          ['Ações', (r) => <DropdownActions label={`Ações do adaptador ${String(r.identifier)}`} actions={[
            { id: 'edit', label: 'Editar', execute: () => { setK(formValues(EMPTY_CONTROL, r)); setKId(String(r.id)); } },
            { id: 'delete', label: 'Excluir', execute: () => deletion.remove(`/admin/control-adapters/${r.id}`, 'Excluir adaptador?', (request) => run(async () => { await request(); ctls.reload(); }, 'Exclusão concluída.')) },
          ]} />]]} />
      </section>
    </div>
  );
}
