'use client';
import NativeConnection, { nativePayload, useNativeSelection } from '@/components/NativeConnection';
import Ps5CloudBinding from '@/components/Ps5CloudBinding';
import { unifiedCloudFields, type CloudBindingSummary } from '@/lib/ps5Cloud';
import { useFeaturesState } from '@/lib/features';
import { useEffect, useMemo, useState } from 'react';
import { ArrowRight, CheckCircle2, Wifi } from 'lucide-react';
import { Alert, Field } from '@/components/ui';
import { post, put } from '@/lib/api';
import { ps5DeviceSupportHint } from '@/lib/ps5SelectionErrors';
import { useApi } from '@/lib/hooks';
import { useAction } from '@/components/admin/common';
import switchStyles from '@/app/configuracoes/settings.module.css';
import type { OwnerConsole } from './shared';
import { useDraftValue } from './registrationDraft';
import AgentNotice from './AgentNotice';
import { BusyOverlay } from '@/components/busy/Busy';

type Settings = { method: 'remote_play_native' | 'remote_play_chiaki'; network_route: 'lan' | 'internet_psn' | 'internet_port_forward';
  console_identifier: string; internal_host: string; public_host: string; public_port: number | null; resolution: '720p' | '1080p';
  fps: 30 | 60; bitrate_kbps: number; standby_after_session: boolean; keep_awake_minutes: number; version?: number;
  ps5_selection_id?: string; ps5_display_name?: string | null };
export type ConnectionSettings = Partial<Omit<Settings, 'method' | 'network_route' | 'resolution' | 'fps'>> & {
  method?: string; network_route?: string; resolution?: string; fps?: number;
};
const DEFAULT: Settings = { method: 'remote_play_native', network_route: 'internet_psn', console_identifier: '', internal_host: '', public_host: '',
  public_port: null, resolution: '720p', fps: 30, bitrate_kbps: 6000, standby_after_session: true, keep_awake_minutes: 15 };

function formatRoute(s?: ConnectionSettings | null) {
  if (!s || s.method === 'unconfigured') return 'Não configurado';
  if (s.method === 'remote_play_native' && s.network_route === 'internet_psn') return 'Remote Play (PSN)';
  if (s.method === 'remote_play_chiaki') return 'Remote Play (Chiaki)';
  return s.method || '—';
}

export function connectionDiffs(current: ConnectionSettings | null | undefined, pending: ConnectionSettings | null | undefined) {
  if (!pending || !current || current.method === 'unconfigured') return [];
  const fields: { label: string; format: (s: ConnectionSettings) => string }[] = [
    { label: 'Conexão', format: (s) => formatRoute(s) },
    { label: 'Identificação', format: (s) => (s.console_identifier ?? '').trim() || '—' },
    { label: 'Resolução', format: (s) => s.resolution || '—' },
    { label: 'FPS', format: (s) => (s.fps != null ? `${s.fps} fps` : '—') },
    { label: 'Taxa de vídeo', format: (s) => (s.bitrate_kbps != null ? `${s.bitrate_kbps} kbps` : '—') },
    { label: 'Manter ligado', format: (s) => (s.keep_awake_minutes != null ? `${s.keep_awake_minutes} min` : '—') },
    { label: 'Repouso após sessão', format: (s) => (s.standby_after_session == null ? '—' : s.standby_after_session ? 'Sim' : 'Não') },
  ];
  return fields
    .map(({ label, format }) => ({ label, current: format(current), pending: format(pending) }))
    .filter((item) => item.current !== item.pending);
}

/** Aviso sobre alteração de conexão pendente de aprovação ou de aplicação nos testes. */
export function ConnectionPendingNotice({ pending, current, reviewStatus, onGoToTest, consoleName }: {
  pending: ConnectionSettings | null | undefined;
  current?: ConnectionSettings | null;
  reviewStatus?: string | null;
  onGoToTest?: () => void;
  consoleName?: string;
}) {
  if (!pending) return null;
  const approved = reviewStatus === 'approved';
  const diffs = connectionDiffs(current, pending);
  // Aprovada, o aviso só mostra o que muda (card 525): sem diferença, a caixa ficaria sem texto.
  if (approved && !diffs.length) return null;
  const notApprovedMsg = reviewStatus === 'submitted'
    ? 'Alteração de conexão em análise pela equipe. Ela precisa ser aprovada antes; depois, será necessário clicar em "Aplicar configuração e testar" na etapa Teste de conexão com o console.'
    : reviewStatus === 'changes_pending'
      ? 'Alteração de conexão salva, mas ainda não enviada. Envie para análise e aguarde a aprovação antes; depois, será necessário clicar em "Aplicar configuração e testar" na etapa Teste de conexão com o console.'
      : 'Configuração de conexão salva. Ela precisa da aprovação da equipe antes; depois, será necessário clicar em "Aplicar configuração e testar" na etapa Teste de conexão com o console.';

  return <Alert inline kind={approved ? 'warn' : 'info'}>
    <div className="stack" style={{ gap: 8 }}>
      {consoleName && <strong>{consoleName}</strong>}
      {!approved && <p style={{ margin: 0 }}>{notApprovedMsg}</p>}
      {diffs.length > 0 && (
        <ul className="stack" style={{ margin: 0, paddingLeft: 18, gap: 4 }}>
          {diffs.map((d) => (
            <li key={d.label} style={{ overflowWrap: 'anywhere' }}>
              <strong>{d.label}:</strong> Em uso: <span>{d.current}</span> → Pendente: <strong>{d.pending}</strong>
            </li>
          ))}
        </ul>
      )}
      {approved && onGoToTest && (
        <div className="row"><button type="button" className="btn sm" onClick={onGoToTest}>Ir para os testes</button></div>
      )}
    </div>
  </Alert>;
}

/** Método de conexão e qualidade da transmissão propostos pelo proprietário (a equipe aplica com o agente). */
export default function OwnerConnection({ console: c, onSaved, wizard = false, onGoToTest }: {
  console: OwnerConsole; onSaved: () => void; wizard?: boolean; onGoToTest?: () => void;
}) {
  const features = useFeaturesState();
  const enabled = features.data?.ps5_psn_enabled === true;
  const data = useApi<{ current: (Omit<Partial<Settings>, 'method'> & { method: string }) | null; pending: Settings | null; cloud_binding?: CloudBindingSummary }>(`/owner/consoles/${c.id}/connection-settings`);
  const [stored, setS, cached] = useDraftValue<Settings>('connection', DEFAULT);
  const s = { ...DEFAULT, ...stored };
  const { run, msg, busy } = useAction();
  const [linking, setLinking] = useState(false);
  const [deviceCode, setDeviceCode] = useState('');
  useEffect(() => {
    const src = data.data?.pending ?? (data.data?.current && data.data.current.method !== 'unconfigured' ? data.data.current : null);
    if (src && !cached) setS({ ...DEFAULT, ...src, console_identifier: src.console_identifier ?? '', internal_host: src.internal_host ?? '', public_host: src.public_host ?? '' } as Settings);
  }, [data.data, cached]);
  const set = (k: string, v: unknown) => setS((x) => ({ ...DEFAULT, ...x, [k]: v }));
  const locked = c.review_status === 'submitted';
  const isPs4 = c.platform_code === 'PS4';
  const accountId = c.owner_requested_psn_account_id ?? c.psn_account_id ?? '';
  // Vincula os metadados à resposta autorizada, nunca ao rascunho local.
  const saved = useMemo(() => {
    const src = data.data?.pending ?? data.data?.current;
    return { id: src?.ps5_selection_id || '', name: src?.ps5_display_name,
      context: `${c.id}/${c.platform_code}/${src?.method}/${src?.network_route}/${accountId}/${c.agent_id}` };
  }, [data.data]);
  const selectionContext = `${c.id}/${c.platform_code}/${s.method}/${s.network_route}/${accountId}/${c.agent_id}`;
  const [optionId, selectOption, savedSelection] = useNativeSelection(selectionContext, saved.id, saved.context);
  const [cloudOptionId, setCloudOptionId] = useState('');
  const [cloudConfirmed, setCloudConfirmed] = useState(false);
  const [discovering, setDiscovering] = useState(false);
  useEffect(() => { setCloudOptionId(''); setCloudConfirmed(false); setDeviceCode(''); }, [selectionContext]);
  // O hint acompanha a mensagem de erro: ambos somem juntos (useAction limpa msg em 12s).
  useEffect(() => {
    if (!deviceCode) return;
    const timer = window.setTimeout(() => setDeviceCode(''), 12000);
    return () => window.clearTimeout(timer);
  }, [deviceCode]);
  const cloudSummary = data.data?.cloud_binding ?? c.cloud_binding;
  const needsOption = enabled && c.platform_code === 'PS5' && s.network_route === 'internet_psn';
  const connectionSaved = Boolean(data.data?.current && data.data.current.method !== 'unconfigured');
  // O contrato do proprietário não aceita Chiaki nem redirecionamento de portas.
  // Preserve essas configurações até que a troca para PSN seja escolhida explicitamente.
  const unsupportedLegacy = s.method !== 'remote_play_native' || s.network_route !== 'internet_psn' && (!enabled || s.network_route !== 'lan');

  // Card 504: o cartão do vínculo Cloud aparece ao escolher o console; o vínculo é gravado junto com o Salvar.
  const hasCloudBinding = !!cloudSummary && ['active', 'proposed', 'approved_pending_apply'].includes(cloudSummary.status);
  const cloudCard = (preview?: React.ReactNode) => c.platform_code === 'PS5' && (
      <Ps5CloudBinding
        statusOnly
        id="ps5-cloud-binding"
        consoleId={c.id}
        scope="owner"
        accountId={accountId}
        agentId={c.agent_id}
        summary={cloudSummary}
        disabled={locked || busy}
        unifiedInForm={needsOption}
        connectionSaved={connectionSaved}
        onChanged={() => {
          data.reload();
          onSaved();
        }}
      >{preview || undefined}</Ps5CloudBinding>
  );
  const saveButton = <div><button type="button" className="btn primary" disabled={busy || discovering || locked || !features.data || unsupportedLegacy || (!enabled && !isPs4) || needsOption && !optionId && !savedSelection} onClick={() => run(async () => { setLinking(true); try {
    setDeviceCode('');
    const body = { method: 'remote_play_native', network_route: 'internet_psn',
      console_identifier: s.console_identifier || null, resolution: s.resolution, fps: s.fps, bitrate_kbps: s.bitrate_kbps,
      standby_after_session: s.standby_after_session, keep_awake_minutes: s.keep_awake_minutes };
    const payload = enabled ? nativePayload(c.platform_code, { ...body, network_route: s.network_route, internal_host: s.internal_host || null, ps5_selection_id: savedSelection }, optionId) : body;
    Object.assign(payload, unifiedCloudFields({ optionId: cloudOptionId, confirmed: cloudConfirmed }));
    if (enabled && data.data?.current?.version) (payload as Record<string, unknown>).expected_version = data.data.current.version;
    // O endpoint do proprietário não aceita codec nem campos administrativos.
    delete (payload as Record<string, unknown>).codec;
    try {
      await put(`/owner/consoles/${c.id}/connection-settings`, payload);
      // Card 525: salvou sem o vínculo Cloud (consulta falhou ou não casou na hora): o servidor tenta completar.
      if (c.platform_code === 'PS5' && needsOption && !('ps5_cloud_option_id' in payload)) {
        await post(`/owner/consoles/${c.id}/ps5-cloud-sync`).catch(() => undefined);
      }
    } catch (error) {
      setDeviceCode(String((error as { code?: unknown })?.code ?? ''));
      if (needsOption) selectOption('');
      setCloudOptionId('');
      setCloudConfirmed(false);
      throw error;
    }
    setDeviceCode('');
    setCloudOptionId('');
    setCloudConfirmed(false);
    data.reload(); onSaved();
  } finally { setLinking(false); } }, 'Configuração de conexão salva.')}>{discovering ? 'Aguardando consulta PS5…' : wizard ? <>Salvar e continuar <ArrowRight size={16} aria-hidden /></> : 'Salvar conexão e transmissão'}</button></div>;
  // Card 525: no PS5 pela internet o botão fica no fim da coluna do fluxo de conexão.
  const inColumn = enabled && c.platform_code === 'PS5' && s.network_route === 'internet_psn';
  return <div className="card stack">
    {!wizard && <h2 style={{ margin: 0 }}>Conexão e transmissão</h2>}
    {!wizard && <p className="small muted" style={{ margin: 0 }}>Defina como o agente se conecta ao console e a qualidade da imagem enviada ao jogador.</p>}
    {msg}
    {ps5DeviceSupportHint(deviceCode) && <Alert inline kind="warn"><span role="note">{ps5DeviceSupportHint(deviceCode)}</span></Alert>}
    {wizard && <AgentNotice consoleId={c.id} state={c.agent_state} locked={locked || !!c.approved_at} onChanged={() => { void data.reload(); }} />}
    <ConnectionPendingNotice pending={data.data?.pending} current={data.data?.current} reviewStatus={c.review_status} onGoToTest={onGoToTest} />
    {features.data && unsupportedLegacy && <Alert inline kind="warn">Esta configuração antiga continua preservada. {enabled ? 'Para salvar alterações por aqui, escolha Outra rede (PSN) ou procure a equipe.' : 'Para alterar essa configuração, procure a equipe.'}</Alert>}
    {!features.data ? <p className="small muted" role="status">{features.loading ? 'Carregando opções de conexão…' : 'Não foi possível carregar as opções de conexão. Tente novamente.'}{!features.loading && <button type="button" className="btn sm" onClick={() => void features.reload()}>Tentar novamente</button>}</p> : enabled ? <NativeConnection platform={c.platform_code} consoleId={c.id} scope="owner" value={{ ...s, agent_id: c.agent_id, ps5_selection_id: savedSelection, ps5_display_name: saved.name }} set={set}
      accountId={accountId} optionId={optionId} onSelect={selectOption}
      cloudOptionId={cloudOptionId} onSelectCloud={setCloudOptionId} cloudConfirmed={cloudConfirmed} onConfirmCloud={setCloudConfirmed}
      onDiscoveringChange={setDiscovering}
      renderCloudCard={(preview) => cloudCard(preview)}
      footer={inColumn ? saveButton : undefined}
      disabled={locked || busy} /> : <>
    {!isPs4 && <Alert inline kind="warn">Por enquanto o aluguel pela internet (PSN) funciona só com PS4. Este console ainda não pode ser configurado.</Alert>}
    <div className="stack" style={{ gap: 6 }}>
      <span className="small muted">Tipo de conexão</span>
      <div className="owner-wizard-method"><Wifi size={21} aria-hidden /><strong>Remote Play (PSN)</strong><CheckCircle2 size={18} aria-hidden /></div>
    </div>
    <div className="grid2">
      <Field label="Identificação do console" help="Nome que o console tem na PSN." hint="Nome do console na PSN (Configurações › Sistema › Informações do sistema)">
        <input maxLength={80} disabled={locked} value={s.console_identifier} onChange={(e) => set('console_identifier', e.target.value)} /></Field>
      <Field label="Resolução" help="Tamanho da imagem enviada ao jogador."><select value={s.resolution} disabled={locked} onChange={(e) => set('resolution', e.target.value as Settings['resolution'])}>
        <option value="720p">720p (recomendado)</option><option value="1080p">1080p (PS4 Pro/PS5)</option></select></Field>
      <Field label="Quadros por segundo" help="Quadros por segundo da imagem." hint="Aplicado na próxima conexão. Até 60 FPS quando console e codec suportarem; captura via chiaki-ng limitada a 30 FPS."><select value={s.fps} disabled={locked} onChange={(e) => set('fps', Number(e.target.value) as Settings['fps'])}>
        <option value={30}>30 fps</option><option value={60}>Até 60 fps</option></select></Field>
      <Field label="Taxa de vídeo (kbps)" help="Quanto maior, melhor a imagem e mais internet consome." hint="6000 é o padrão; internet do local mais fraca: 3000"><input type="number" min={1500} max={15000} disabled={locked}
        value={s.bitrate_kbps} onChange={(e) => set('bitrate_kbps', Number(e.target.value))} /></Field>
      <div className="owner-keep-row">
      <Field label="Manter ligado se houver reserva em (min)" help="Se houver reserva dentro desse prazo, o console não entra em repouso."><input type="number" min={0} max={240} disabled={locked}
        value={s.keep_awake_minutes} onChange={(e) => set('keep_awake_minutes', Number(e.target.value))} /></Field>
    <label className={`${switchStyles.switchRow} owner-switch-row`}>
      <input type="checkbox" role="switch" className={`switch ${switchStyles.toggle}`} disabled={locked} checked={s.standby_after_session}
        onChange={(e) => set('standby_after_session', e.target.checked)} />
      Colocar o console em repouso quando ninguém for usar</label>
      </div>
    </div>
    </>}
    <BusyOverlay active={linking} level={3} title="Conectando console" message="Salvando a conexão do console…" stalledHref={null}
      stalledMessage="O pedido continua em andamento. Recarregue a página e confira a conexão antes de tentar de novo." />
    {!inColumn && saveButton}
    {!enabled && c.platform_code === 'PS5' && cloudCard()}
  </div>;
}
