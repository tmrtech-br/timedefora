'use client';

import { useEffect, useRef, useState } from 'react';
import { Link2, Lock, Minus, Plus, Search, UserRound } from 'lucide-react';
import switchStyles from '@/app/configuracoes/settings.module.css';
import { BusyButton } from '@/components/busy/Busy';
import { Alert, Field, Modal, FieldHelp } from '@/components/ui';
import VideoQualityPanel from '@/components/VideoQualityPanel';
import { OwnerActionRecovery } from '@/components/owner/OwnerActionRecovery';
import { ApiError, post, safeErrorMessage } from '@/lib/api';
import { nextCloudSelection, normalizeConsoleName, type CloudSelectionEvent, type CloudOption } from '@/lib/ps5Cloud';
import { BusyButton } from '@/components/busy/Busy';

type Values = Record<string, unknown>;
type Option = { name: string; platform: string; remoteplay_enabled: boolean; option_id: string | null; reason?: string };

/** Opções expiram em memória; referências salvas só valem no contexto carregado. */
export function useNativeSelection(context: string, savedId = '', savedContext = context) {
  const [selection, setSelection] = useState({ context, savedId, savedContext, option: '', invalidated: context !== savedContext });
  if (selection.savedId !== savedId || selection.savedContext !== savedContext) {
    setSelection({ context, savedId, savedContext, option: '', invalidated: context !== savedContext });
  } else if (selection.context !== context) {
    setSelection({ ...selection, context, option: '', invalidated: true });
  }
  const current = selection.context === context && selection.savedId === savedId && selection.savedContext === savedContext;
  return [current ? selection.option : '',
    (option: string) => setSelection(previous => ({ ...previous, context, option })),
    current && !selection.invalidated && context === savedContext ? savedId : ''] as const;
}

export function nativePayload(platform: string, values: Values, option: string) {
  const ps5 = platform === 'PS5' && values.network_route === 'internet_psn';
  const { psn_device_uid: _uid, ps5_option_id: _option, ps5_selection_id: selection, ps5_display_name: _name, ...safe } = values;
  return ps5 ? { ...safe, ...(option ? { ps5_option_id: option } : { ps5_selection_id: selection || undefined }), resolution: '720p', fps: 30, codec: 'h264', bitrate_kbps: 6000 }
    : safe;
}

/** Formulário comum; autorização, proposta e aplicação pertencem aos adaptadores. */
export default function NativeConnection({ platform, consoleId, scope, value, set, accountId, accounts,
  optionId, onSelect, disabled = false, lanPicker, toggles,
  cloudOptionId = '', onSelectCloud, cloudConfirmed = false, onConfirmCloud,
  onDiscoveringChange, renderCloudCard, footer }: {
  platform: string; consoleId: string; scope: 'admin' | 'owner'; value: Values;
  set: (key: string, value: unknown) => void; accountId: string;
  accounts?: { id: string; label?: string }[]; optionId: string; onSelect: (id: string) => void;
  disabled?: boolean; lanPicker?: React.ReactNode;
  /** Outras chaves exibidas na mesma linha do repouso. */
  toggles?: React.ReactNode;
  cloudOptionId?: string;
  onSelectCloud?: (id: string) => void;
  cloudConfirmed?: boolean;
  onConfirmCloud?: (confirmed: boolean) => void;
  /** Notifica o formulário pai enquanto a consulta Remote Play + Cloud está em andamento. */
  onDiscoveringChange?: (discovering: boolean) => void;
  /** Cartão do vínculo Cloud montado pelo chamador; recebe a prévia do que o Salvar vai gravar. */
  renderCloudCard?: (preview: React.ReactNode) => React.ReactNode;
  /** Ação principal do proprietário PS5: fica no fim da coluna do fluxo de conexão. */
  footer?: React.ReactNode;
}) {
  const psn = value.network_route === 'internet_psn';
  const ps5 = platform === 'PS5' && psn;
  // Ao persistir a seleção, descarta a consulta anterior; o resumo salvo passa a mostrar o estado.
  const context = `${consoleId}/${platform}/${value.network_route}/${accountId}/${value.agent_id ?? ''}/${value.ps5_selection_id ?? ''}`;
  const generation = useRef(0);
  const [result, setResult] = useState<{ context: string; options: Option[] }>();
  const [cloudResult, setCloudResult] = useState<{ context: string; onlineId: string | null; options: CloudOption[] }>();
  const [cloudError, setCloudError] = useState('');
  const [cloudErrorCode, setCloudErrorCode] = useState('');
  const [cloudLoading, setCloudLoading] = useState(false);
  // Card #350: vínculo Cloud inferido do console Remote Play escolhido (confirmação implícita; sem 2º pedido).
  const [cloudAuto, setCloudAuto] = useState(false);
  const [cloudManual, setCloudManual] = useState(false);
  // Card #362: tela própria "Usar outro console Cloud" (uma única escolha de vínculo; Cancelar / Usar este).
  const [cloudDialog, setCloudDialog] = useState(false);
  const [cloudDraft, setCloudDraft] = useState('');
  const cloudStateRef = useRef({ optionId: cloudOptionId, confirmed: cloudConfirmed, auto: cloudAuto, manual: cloudManual });
  cloudStateRef.current = { optionId: cloudOptionId, confirmed: cloudConfirmed, auto: cloudAuto, manual: cloudManual };
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [errorCode, setErrorCode] = useState('');
  const latestRemoteRef = useRef<Option[]>([]);
  const latestCloudRef = useRef<CloudOption[]>([]);
  const selectedRemoteRef = useRef(optionId);
  selectedRemoteRef.current = optionId;
  const onDiscoveringChangeRef = useRef(onDiscoveringChange);
  onDiscoveringChangeRef.current = onDiscoveringChange;

  useEffect(() => {
    generation.current++;
    latestRemoteRef.current = [];
    latestCloudRef.current = [];
    applyCloud({ type: 'reset' });
    setResult(undefined); setCloudResult(undefined); setCloudError(''); setCloudErrorCode(''); setErrorCode(''); setCloudLoading(false); setCloudAuto(false); setCloudManual(false); setCloudDialog(false); setCloudDraft(''); setLoading(false); setError('');
    return () => { generation.current++; };
  }, [context]);

  useEffect(() => {
    onDiscoveringChangeRef.current?.(loading);
    return () => { onDiscoveringChangeRef.current?.(false); };
  }, [loading]);

  const options = result?.context === context ? result.options : [];
  const cloudOptions = cloudResult?.context === context ? cloudResult.options : [];
  const selectedCloudOption = cloudOptions.find((item) => item.option_id && item.option_id === cloudOptionId);
  const selectedRemoteOption = options.find((item) => item.option_id && item.option_id === optionId);
  const sameNameAsRemote = Boolean(selectedCloudOption && selectedRemoteOption
    && normalizeConsoleName(selectedCloudOption.name) === normalizeConsoleName(selectedRemoteOption.name));

  /** Aplica a transição pura (`nextCloudSelection`) à seleção Cloud, à confirmação e aos indicadores locais. */
  function applyCloud(event: CloudSelectionEvent) {
    if (!onSelectCloud) return;
    // O ref evita estado velho em callbacks assíncronos (consulta Cloud que termina depois de um reset).
    const next = nextCloudSelection(cloudStateRef.current, event);
    cloudStateRef.current = next;
    onSelectCloud(next.optionId);
    if (onConfirmCloud) onConfirmCloud(next.confirmed);
    setCloudAuto(next.auto);
    setCloudManual(next.manual);
    if (event.type !== 'manual_select') { setCloudDialog(false); setCloudDraft(''); }
  }

  function openCloudDialog() {
    setCloudDraft(selectedCloudOption && cloudManual ? cloudOptionId : '');
    setCloudDialog(true);
  }

  function useCloudDraft() {
    if (!cloudDraft) return;
    applyCloud({ type: 'manual_select', optionId: cloudDraft });
    setCloudDialog(false);
  }

  function autoMatchCloud(remoteList: Option[], cloudList: CloudOption[], currentRemoteOptionId: string) {
    if (!onSelectCloud || !cloudList.length) return;
    const chosenRemote = remoteList.find((o) => o.option_id && o.option_id === currentRemoteOptionId);
    const selectableRemote = remoteList.filter((o) => Boolean(o.option_id) && o.remoteplay_enabled);
    const referenceName = chosenRemote?.name ?? (selectableRemote.length === 1 ? selectableRemote[0].name : null);
    applyCloud({ type: 'remote', remoteName: referenceName, explicit: Boolean(chosenRemote), options: cloudList });
  }

  function startCloudDiscovery(request: number) {
    if (!onSelectCloud) return null;
    latestCloudRef.current = [];
    setCloudResult(undefined);
    setCloudError('');
    setCloudErrorCode('');
    applyCloud({ type: 'reset' });
    if (!accountId || !value.agent_id) return null;
    // Card #356: não bloqueia no cliente por estado salvo de PS App; o backend valida psapp_links em tempo real para o accountId selecionado.
    setCloudLoading(true);
    return post<{ online_id: string | null; options: CloudOption[] }>(
      `/${scope}/consoles/${consoleId}/ps5-cloud-options`,
      { account_id: accountId, agent_id: value.agent_id || undefined },
    ).then((cloudRes) => {
      if (generation.current !== request) return;
      latestCloudRef.current = cloudRes.options;
      setCloudResult({ context, onlineId: cloudRes.online_id, options: cloudRes.options });
      autoMatchCloud(latestRemoteRef.current, cloudRes.options, selectedRemoteRef.current);
    }).catch((failure) => {
      if (generation.current !== request) return;
      setCloudErrorCode(failure instanceof ApiError ? failure.code : '');
      setCloudError(
        failure instanceof ApiError
          ? safeErrorMessage(failure)
          : 'Não foi possível consultar o PS5 Cloud no PlayStation App. Você ainda pode salvar a conexão Remote Play.',
      );
    }).finally(() => {
      if (generation.current === request) setCloudLoading(false);
    });
  }

  function onRemoteOptionsLoaded(remoteOpts: Option[], request: number) {
    if (generation.current !== request) return;
    latestRemoteRef.current = remoteOpts;
    if (latestCloudRef.current.length) {
      autoMatchCloud(remoteOpts, latestCloudRef.current, selectedRemoteRef.current);
    }
  }

  function handleSelectRemote(nextOptionId: string) {
    applyCloud({ type: 'reset' });
    selectedRemoteRef.current = nextOptionId;
    onSelect(nextOptionId);
    if (onSelectCloud && cloudOptions.length) {
      const chosen = options.find((o) => o.option_id && o.option_id === nextOptionId);
      applyCloud({ type: 'remote', remoteName: chosen?.name, explicit: Boolean(chosen), options: cloudOptions });
    }
  }

  // Card 504: no portal do proprietário, rota, consulta e console ficam lado a lado.
  const ownerPs5 = scope === 'owner' && ps5;
  const routeField = <Field label="Rota de rede" help="Como o agente alcança o console: na mesma rede ou pela PSN.">{scope === 'owner' && (!psn || value.method !== 'remote_play_native') ? <div className="stack" style={{ gap: 8 }}>
      <span role="status">A rota anterior está preservada. Para usar Outra rede (PSN), confirme a alteração.</span>
      <button type="button" className="btn" onClick={() => { onSelect(''); applyCloud({ type: 'reset' }); set('network_route', 'internet_psn'); set('method', 'remote_play_native'); }}>Usar Outra rede (PSN)</button>
    </div> : <select value={String(value.network_route || 'lan')} onChange={e => { onSelect(''); applyCloud({ type: 'reset' }); set('network_route', e.target.value); }}>
      {scope === 'admin' && <option value="lan">Mesma rede (LAN)</option>}<option value="internet_psn">Outra rede (PSN)</option>
    </select>}</Field>;
  const queryButton = <BusyButton className="btn" busy={loading} busyLabel="Consultando consoles…" disabled={disabled || loading || !accountId} onClick={() => void discover()}>Consultar consoles PS5</BusyButton>;
  const consoleField = !!options.length && <Field label="Console PS5 da conta" help="O PS5 desta conta que corresponde a este cadastro." hint="Ao escolher este console, confirmo que ele pertence a este cadastro e autorizo o vínculo Cloud correspondente ao salvar a configuração."><select value={optionId} onChange={e => handleSelectRemote(e.target.value)}>
        <option value="">Selecione o console</option>
        {options.map((o, i) => {
          const duplicate = options.filter(other => other.name === o.name).length > 1;
          return <option key={i} value={o.option_id ?? `unavailable-${i}`} disabled={!o.option_id || !o.remoteplay_enabled || duplicate}>
            {o.name}{duplicate ? ' — nomes repetidos; solicite conferência da equipe' : o.reason ? ` — ${o.reason}` : ''}
          </option>;
        })}
      </select></Field>;
  const cloudPreview = !!onSelectCloud && !!optionId;
  const cloudBody = <>
      {cloudLoading && (
        <p role="status" className="small muted" style={{ margin: 0 }}>
          Consultando vínculo Cloud do PS5 no PlayStation App… aguarde concluir antes de salvar.
        </p>
      )}
      {cloudError && !(scope === 'owner' && cloudErrorCode === 'owner_terms_outdated') && <Alert inline kind="warn">{cloudError}</Alert>}
      {cloudResult?.context === context && !cloudOptions.length && !cloudError && (
        <p role="status" className="small muted" style={{ margin: 0 }}>
          Nenhum console PS5 encontrado no PlayStation App desta conta.
        </p>
      )}
      {cloudOptions.length > 0 && cloudAuto && selectedCloudOption && (
        <p role="status" className="small" style={{ margin: 0 }}>
          {selectedCloudOption.previously_linked_on_hardware && !sameNameAsRemote ? (
            <>Vínculo Cloud: <strong>{selectedCloudOption.name}</strong> — vínculo anterior deste aparelho; será restaurado
            automaticamente ao salvar{scope === 'owner' ? ' (a equipe aprova junto com a conexão)' : ''}.</>
          ) : (
            <>Vínculo Cloud: <strong>{selectedCloudOption.name}</strong> — é o mesmo console escolhido acima, então o vínculo será feito
            automaticamente ao salvar{scope === 'owner' ? ' (a equipe aprova junto com a conexão)' : ''}.
            {selectedCloudOption.previously_linked_on_hardware ? ' O vínculo anterior deste aparelho será restaurado automaticamente.' : ''}</>
          )}
        </p>
      )}
      {cloudOptions.length > 0 && !cloudAuto && cloudManual && selectedCloudOption && (
        <>
          <p role="status" className="small" style={{ margin: 0 }}>
            Vínculo Cloud: <strong>{selectedCloudOption.name}</strong> — outro console, escolhido por você; o vínculo será feito
            ao salvar{scope === 'owner' ? ' (a equipe aprova junto com a conexão)' : ''}.
          </p>
          <div>
            <button type="button" className="btn sm" disabled={disabled} onClick={openCloudDialog}>Usar outro console Cloud</button>
          </div>
        </>
      )}
      {cloudOptions.length > 0 && !cloudAuto && !(cloudManual && selectedCloudOption) && (
        <>
          <p className="small muted" style={{ margin: 0 }}>
            Nenhum console Cloud corresponde ao console escolhido acima. Sem escolher outro, o vínculo Cloud não é alterado.
          </p>
          <div>
            <button type="button" className="btn sm" disabled={disabled || cloudLoading} onClick={openCloudDialog}>Usar outro console Cloud</button>
          </div>
        </>
      )}
  </>;
  const savedConsole = !!value.ps5_selection_id && !optionId && <p role="status">Console PS5 salvo: {String(value.ps5_display_name || 'nome indisponível (registro antigo). O vínculo está preservado; consulte os consoles para conferir o nome.')}</p>;
  const errors = <>
    {error && <Alert inline kind="error"><div className="stack"><span>{error}</span>{scope === 'owner' && <OwnerActionRecovery code={errorCode} />}</div></Alert>}
    {scope === 'owner' && cloudError && cloudErrorCode === 'owner_terms_outdated' &&
      <Alert inline kind="error"><div className="stack"><span>{cloudError}</span><OwnerActionRecovery code={cloudErrorCode} /></div></Alert>}
    {result?.context === context && !options.length && <p role="status">Nenhum console PS5 disponível nesta conta.</p>}
  </>;
  const cloudDialogView = cloudDialog && (
    <Modal title="Usar outro console Cloud" onClose={() => setCloudDialog(false)} allowEscape>
      <div className="stack">
        <Field label="Console PS5 no PlayStation App (Cloud)" help="O mesmo PS5 como aparece no PlayStation App." hint="Ao usar este console, confirmo que ele é o mesmo PS5 deste cadastro e autorizo o vínculo Cloud ao salvar a configuração.">
          <select value={cloudDraft} onChange={(e) => setCloudDraft(e.target.value)}>
            <option value="">Selecione o console Cloud</option>
            {cloudOptions.map((opt, idx) => (
              <option
                key={idx}
                value={opt.option_id ?? `cloud-unavailable-${idx}`}
                disabled={!opt.option_id || opt.duplicate_name}
              >
                {opt.name}
                {opt.previously_linked_on_hardware ? ' (vínculo anterior deste aparelho)' : ''}
                {opt.reason ? ` — ${opt.reason}` : ''}
              </option>
            ))}
          </select>
        </Field>
        <div className="row">
          <button type="button" className="btn" onClick={() => setCloudDialog(false)}>Cancelar</button>
          <button type="button" className="btn primary" disabled={!cloudDraft} onClick={useCloudDraft}>Usar este</button>
        </div>
      </div>
    </Modal>
  );
  const cloudCardView = renderCloudCard ? renderCloudCard(cloudPreview && <>
    {cloudResult?.onlineId && <p className="small muted" style={{ margin: 0 }}>Conta PS App: <strong>{cloudResult.onlineId}</strong></p>}
    {cloudBody}
    {!cloudLoading && !cloudError && cloudResult?.context !== context && <p className="small muted" style={{ margin: 0 }}>
      O vínculo Cloud deste console ainda não pôde ser consultado; ele não será alterado ao salvar.</p>}
  </>) : cloudPreview && (cloudLoading || cloudResult?.context === context || cloudError) && (
    <div
      className="stack"
      style={{
        gap: 8,
        padding: 10,
        borderRadius: 10,
        border: '1px solid var(--line)',
        background: 'rgba(255, 255, 255, .02)',
      }}
    >
      <div className="spread" style={{ gap: 8, flexWrap: 'wrap' }}>
        <strong className="small">Vínculo Cloud do PS5 — feito junto ao salvar</strong>
        {cloudResult?.onlineId && (
          <span className="small muted">Conta PS App: <strong>{cloudResult.onlineId}</strong></span>
        )}
      </div>
      {cloudBody}
    </div>
  );
  const fieldsetProps = { id: 'ps5-connection-selection', disabled, style: { border: 0, padding: 0, margin: 0, minWidth: 0, gridColumn: '1 / -1' } };
  // Card 525: fluxo de conexão à esquerda; preferências e vínculo Cloud à direita.
  // Só a escolha (nova ou já salva) libera as preferências; consultar não basta.
  const chosen = !!(optionId || value.ps5_selection_id);
  const ownerLayout = ownerPs5 && <>
      <div className="stack owner-conn-flow">
        {value.method !== 'remote_play_native' ? routeField
          : <Field label="Rota de rede" help="Como o agente alcança o console: na mesma rede ou pela PSN."><LockedRoute /></Field>}
        <div className="stack owner-conn-query">
          <BusyButton className="btn primary" busy={loading} busyLabel="Consultando consoles…" disabled={disabled || !accountId} onClick={() => void discover()}>
            <Search size={18} aria-hidden /> Consultar consoles PS5</BusyButton>
          <p className="small muted">Clique para buscar os consoles na conta</p>
        </div>
        <Field label="Console PS5 da conta" help="O PS5 desta conta que corresponde a este cadastro." hint="Ao escolher este console, confirmo que ele pertence a este cadastro e autorizo o vínculo Cloud correspondente ao salvar a configuração.">
          <select value={optionId} disabled={!options.length} onChange={e => handleSelectRemote(e.target.value)}>
            <option value="">{!options.length && value.ps5_display_name ? String(value.ps5_display_name) : 'Selecione o console'}</option>
            {options.map((o, i) => {
              const duplicate = options.filter(other => other.name === o.name).length > 1;
              return <option key={i} value={o.option_id ?? `unavailable-${i}`} disabled={!o.option_id || !o.remoteplay_enabled || duplicate}>
                {o.name}{duplicate ? ' — nomes repetidos; solicite conferência da equipe' : o.reason ? ` — ${o.reason}` : ''}
              </option>;
            })}
          </select></Field>
        {savedConsole}
        {errors}
        {footer}
      </div>
      <div className="stack owner-conn-side">
        <div className="owner-conn-prefs">
          <Field label="Manter ligado se houver reserva em (min)" help="Se houver reserva dentro desse prazo, o console não entra em repouso.">
            <Minutes disabled={!chosen} value={Number(value.keep_awake_minutes ?? 15)} onValue={(minutes) => set('keep_awake_minutes', minutes)} /></Field>
          <div className="console-toggle">
            <label className={switchStyles.switchRow}>
              <input type="checkbox" role="switch" className={`switch ${switchStyles.toggle}`} disabled={!chosen} checked={value.standby_after_session !== false} onChange={e => set('standby_after_session', e.target.checked)} />
              Colocar o console em repouso quando ninguém for usar
            </label>
            <FieldHelp text="Desligado, o console continua ligado depois de cada sessão." />
          </div>
        </div>
        <div className="owner-conn-cloud" aria-disabled={!chosen || undefined}>
          {renderCloudCard ? renderCloudCard(cloudPreview && <>
            {cloudResult?.onlineId && <p className="owner-cloud-row"><UserRound size={18} aria-hidden /><span>Conta PS App: <strong>{cloudResult.onlineId}</strong></span></p>}
            <div className="owner-cloud-row"><Link2 size={18} aria-hidden /><div className="stack">
              {cloudBody}
              {!cloudLoading && !cloudError && cloudResult?.context !== context && <p className="small muted" style={{ margin: 0 }}>
                O vínculo Cloud deste console ainda não pôde ser consultado; ele não será alterado ao salvar.</p>}
            </div></div>
          </>) : <>
            {onSelectCloud && !optionId && options.length > 0 && <p className="small muted" style={{ margin: 0 }}>O vínculo Cloud é feito junto ao salvar, depois de escolher o console acima.</p>}
            {cloudCardView}
          </>}
        </div>
      </div>
      {cloudDialogView}
  </>;
  async function discover() {
    const request = ++generation.current;
    onSelect(''); setResult(undefined); setLoading(true); setError(''); setErrorCode('');
    const cloudPromise = typeof startCloudDiscovery === 'function' ? startCloudDiscovery(request) : null;
    try {
      const response = await post<{ options: Option[] }>(`/${scope}/consoles/${consoleId}/ps5-options`, { account_id: accountId, agent_id: value.agent_id || undefined });
      if (generation.current === request) {
        setResult({ context, options: response.options });
        if (typeof onRemoteOptionsLoaded === 'function') onRemoteOptionsLoaded(response.options, request);
      }
    } catch (error) {
      if (generation.current === request) {
        setErrorCode(error instanceof ApiError ? error.code : '');
        setError(error instanceof ApiError ? safeErrorMessage(error) : 'Não foi possível consultar os consoles. Confira a conta e tente novamente.');
      }
    } finally {
      if (cloudPromise) await cloudPromise;
      if (generation.current === request) setLoading(false);
    }
  }
  return <fieldset {...fieldsetProps} className={ownerPs5 ? 'owner-conn' : 'stack'}>
    {ownerPs5 ? ownerLayout : <>
      <div className="grid2">{routeField}
      {accounts && <Field label={psn ? 'Conta PSN vinculada' : 'Conta PSN do console'} help="Conta usada para conectar ao console.">
        <select value={accountId} onChange={e => { onSelect(''); applyCloud({ type: 'reset' }); set('psn_account_id', e.target.value); }}>
          <option value="">{psn ? 'Selecione uma conta' : 'Seleção automática (comportamento atual)'}</option>
          {accounts.map(a => <option key={a.id} value={a.id}>{a.label ?? 'Conta PSN vinculada'}</option>)}
        </select></Field>}</div>
      {!psn && (lanPicker ?? <Field label="IP / hostname LAN do console" help="Endereço do console na rede local."><input maxLength={120} value={String(value.internal_host || '')} onChange={e => set('internal_host', e.target.value)} /></Field>)}
      {!ps5 && <Field label="Identificação do console" help="Nome do console em Configurações, Sistema." hint={psn ? 'O PS4 utiliza o console principal da conta.' : undefined}>
        <input maxLength={80} value={String(value.console_identifier || '')} onChange={e => set('console_identifier', e.target.value)} /></Field>}
      {ps5 && <>
        {scope === 'admin' && !value.ps5_selection_id && !optionId && <p className="small muted">Você pode salvar agente, rota e conta agora. A conexão só poderá ser validada depois de escolher um console PS5.</p>}
        {savedConsole}
        <div className="stack" style={{ gap: 6 }}>
          <p className="small muted" style={{ margin: 0 }}>Vincule a conta e conclua o login Sony antes de escolher o console pelo nome.</p>
          <div>{queryButton}</div>
        </div>
        {errors}
        {consoleField}
        {onSelectCloud && !optionId && options.length > 0 && (
          <p className="small muted" style={{ margin: 0 }}>O vínculo Cloud é feito junto ao salvar, depois de escolher o console acima.</p>
        )}
        {cloudCardView}
        {cloudDialogView}
        {scope === 'admin' && <VideoQualityPanel consoleId={consoleId} scope={scope} agentId={String(value.agent_id || '') || undefined} disabled={disabled} />}
      </>}
      {!ps5 && <div className="grid2">
        <Field label="Resolução" help="Tamanho da imagem enviada ao jogador."><select value={String(value.resolution || '720p')} onChange={e => set('resolution', e.target.value)}><option>720p</option><option>1080p</option></select></Field>
        <Field label="FPS" help="Quadros por segundo da imagem."><select value={Number(value.fps || 30)} onChange={e => set('fps', Number(e.target.value))}><option value={30}>30 fps</option><option value={60}>Até 60 fps</option></select></Field>
        {scope === 'admin' && <Field label="Codec"><select value={String(value.codec || 'h264')} onChange={e => set('codec', e.target.value)}><option value="h264">H.264</option><option value="h265">H.265</option></select></Field>}
        <Field label="Taxa de vídeo (kbps)" help="Quanto maior, melhor a imagem e mais internet consome."><input type="number" min={1500} max={15000} value={Number(value.bitrate_kbps || 6000)} onChange={e => set('bitrate_kbps', Number(e.target.value))} /></Field>
      </div>}
      <div className={scope === 'owner' ? 'owner-keep-row' : 'owner-keep-row-off'}>
      <div className="short-field"><Field label="Manter ligado se houver reserva em (min)" help="Se houver reserva dentro desse prazo, o console não entra em repouso."><input type="number" min={0} max={240} value={Number(value.keep_awake_minutes ?? 15)} onChange={e => set('keep_awake_minutes', Number(e.target.value))} /></Field></div>
      <div className="console-toggle-row">
        <div className="console-toggle">
          <label className={switchStyles.switchRow}>
            <input type="checkbox" role="switch" className={`switch ${switchStyles.toggle}`} checked={value.standby_after_session !== false} onChange={e => set('standby_after_session', e.target.checked)} />
            Colocar o console em repouso quando ninguém for usar
          </label>
          <FieldHelp text="Desligado, o console continua ligado depois de cada sessão." />
        </div>
        {toggles}
      </div>
      </div>
    </>}
  </fieldset>;
}

/** Card 525: rota única do proprietário, mostrada como dado (sem clique nem escolha). */
function LockedRoute(props: React.InputHTMLAttributes<HTMLInputElement>) {
  return <div className="owner-locked-field">
    <input {...props} disabled readOnly value="Outra rede (PSN)" />
    <span className="owner-locked-badge"><Lock size={14} aria-hidden /> Única opção / Somente leitura</span>
  </div>;
}

/** Card 525: número curto com − e +; o que o Field injeta (id, aria) vai para o campo. */
function Minutes({ value, onValue, ...props }: Omit<React.InputHTMLAttributes<HTMLInputElement>, 'value'> & { value: number; onValue: (value: number) => void }) {
  const step = (delta: number) => onValue(Math.min(240, Math.max(0, value + delta)));
  return <div className="owner-stepper">
    <button type="button" aria-label="Diminuir minutos" disabled={props.disabled || value <= 0} onClick={() => step(-1)}><Minus size={16} aria-hidden /></button>
    <input {...props} type="number" min={0} max={240} value={value} onChange={(e) => onValue(Number(e.target.value))} />
    <button type="button" aria-label="Aumentar minutos" disabled={props.disabled || value >= 240} onClick={() => step(1)}><Plus size={16} aria-hidden /></button>
  </div>;
}
