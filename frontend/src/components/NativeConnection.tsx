'use client';

import { useEffect, useRef, useState } from 'react';
import switchStyles from '@/app/configuracoes/settings.module.css';
import { Alert, Field } from '@/components/ui';
import { ApiError, post, safeErrorMessage } from '@/lib/api';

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
  optionId, onSelect, disabled = false, lanPicker, toggles }: {
  platform: string; consoleId: string; scope: 'admin' | 'owner'; value: Values;
  set: (key: string, value: unknown) => void; accountId: string;
  accounts?: { id: string; label?: string }[]; optionId: string; onSelect: (id: string) => void;
  disabled?: boolean; lanPicker?: React.ReactNode;
  /** Outras chaves exibidas na mesma linha do repouso. */
  toggles?: React.ReactNode;
}) {
  const psn = value.network_route === 'internet_psn';
  const ps5 = platform === 'PS5' && psn;
  const context = `${consoleId}/${platform}/${value.network_route}/${accountId}/${value.agent_id ?? ''}`;
  const generation = useRef(0);
  const [result, setResult] = useState<{ context: string; options: Option[] }>();
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  useEffect(() => {
    generation.current++;
    setResult(undefined); setLoading(false); setError('');
    return () => { generation.current++; };
  }, [context]);
  const options = result?.context === context ? result.options : [];
  async function discover() {
    const request = ++generation.current;
    onSelect(''); setResult(undefined); setLoading(true); setError('');
    try {
      const response = await post<{ options: Option[] }>(`/${scope}/consoles/${consoleId}/ps5-options`, { account_id: accountId, agent_id: value.agent_id || undefined });
      if (generation.current === request) setResult({ context, options: response.options });
    } catch (error) {
      if (generation.current === request) setError(error instanceof ApiError ? safeErrorMessage(error) : 'Não foi possível consultar os consoles. Confira a conta e tente novamente.');
    } finally {
      if (generation.current === request) setLoading(false);
    }
  }
  return <fieldset className="stack" disabled={disabled} style={{ border: 0, padding: 0, margin: 0, minWidth: 0, gridColumn: '1 / -1' }}>
    <div className="grid2"><Field label="Rota de rede"><select value={String(value.network_route || 'lan')} onChange={e => { onSelect(''); set('network_route', e.target.value); }}>
      <option value="lan">Mesma rede (LAN)</option><option value="internet_psn">Outra rede (PSN)</option>
    </select></Field>
    {accounts && <Field label={psn ? 'Conta PSN vinculada' : 'Conta PSN do console'}>
      <select value={accountId} onChange={e => { onSelect(''); set('psn_account_id', e.target.value); }}>
        <option value="">{psn ? 'Selecione uma conta' : 'Seleção automática (comportamento atual)'}</option>
        {accounts.map(a => <option key={a.id} value={a.id}>{a.label ?? 'Conta PSN vinculada'}</option>)}
      </select></Field>}</div>
    {!psn && (lanPicker ?? <Field label="IP / hostname LAN do console"><input maxLength={120} value={String(value.internal_host || '')} onChange={e => set('internal_host', e.target.value)} /></Field>)}
    {!ps5 && <Field label="Identificação do console" hint={psn ? 'O PS4 utiliza o console principal da conta.' : undefined}>
      <input maxLength={80} value={String(value.console_identifier || '')} onChange={e => set('console_identifier', e.target.value)} /></Field>}
    {ps5 && <>
      {scope === 'admin' && !value.ps5_selection_id && !optionId && <p className="small muted">Você pode salvar agente, rota e conta agora. A conexão só poderá ser validada depois de escolher um console PS5.</p>}
      {!!value.ps5_selection_id && !optionId && <p role="status">Console PS5 salvo: {String(value.ps5_display_name || 'nome indisponível (registro antigo). O vínculo está preservado; consulte os consoles para conferir o nome.')}</p>}
      <div className="stack" style={{ gap: 6 }}>
        <p className="small muted" style={{ margin: 0 }}>Vincule a conta e conclua o login Sony antes de escolher o console pelo nome.</p>
        <div><button type="button" className="btn" disabled={disabled || loading || !accountId} onClick={() => void discover()}>{loading ? 'Consultando consoles…' : 'Consultar consoles PS5'}</button></div>
      </div>
      {error && <Alert inline kind="error">{error}</Alert>}
      {result?.context === context && !options.length && <p role="status">Nenhum console PS5 disponível nesta conta.</p>}
      {!!options.length && <Field label="Console PS5 da conta"><select value={optionId} onChange={e => onSelect(e.target.value)}>
        <option value="">Selecione o console</option>
        {options.map((o, i) => {
          const duplicate = options.filter(other => other.name === o.name).length > 1;
          return <option key={i} value={o.option_id ?? `unavailable-${i}`} disabled={!o.option_id || !o.remoteplay_enabled || duplicate}>
            {o.name}{duplicate ? ' — nomes repetidos; solicite conferência da equipe' : o.reason ? ` — ${o.reason}` : ''}
          </option>;
        })}
      </select></Field>}
      <Alert inline kind="info">Qualidade efetiva: H.264 · 720p · 30 fps · 6000 kbps (console → agente). O teto WebRTC ao jogador é separado. Sem vibração, gatilhos adaptativos e microfone.</Alert>
    </>}
    {!ps5 && <div className="grid2">
      <Field label="Resolução"><select value={String(value.resolution || '720p')} onChange={e => set('resolution', e.target.value)}><option>720p</option><option>1080p</option></select></Field>
      <Field label="FPS"><select value={Number(value.fps || 30)} onChange={e => set('fps', Number(e.target.value))}><option value={30}>30 fps</option><option value={60}>Até 60 fps</option></select></Field>
      {scope === 'admin' && <Field label="Codec"><select value={String(value.codec || 'h264')} onChange={e => set('codec', e.target.value)}><option value="h264">H.264</option><option value="h265">H.265</option></select></Field>}
      <Field label="Taxa de vídeo (kbps)"><input type="number" min={1500} max={15000} value={Number(value.bitrate_kbps || 6000)} onChange={e => set('bitrate_kbps', Number(e.target.value))} /></Field>
    </div>}
    <div className="short-field"><Field label="Manter ligado se houver reserva em (min)"><input type="number" min={0} max={240} value={Number(value.keep_awake_minutes ?? 15)} onChange={e => set('keep_awake_minutes', Number(e.target.value))} /></Field></div>
    <div className="console-toggle-row">
      <div className="console-toggle">
        <label className={switchStyles.switchRow}>
          <input type="checkbox" role="switch" className={`switch ${switchStyles.toggle}`} checked={value.standby_after_session !== false} onChange={e => set('standby_after_session', e.target.checked)} />
          Colocar o console em repouso quando ninguém for usar
        </label>
      </div>
      {toggles}
    </div>
  </fieldset>;
}
