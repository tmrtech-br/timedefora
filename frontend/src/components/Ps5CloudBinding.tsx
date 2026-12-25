'use client';

import { useEffect, useRef, useState } from 'react';
import { Cloud } from 'lucide-react';
import { Alert, Field, Modal, StatusPill } from '@/components/ui';
import { ApiError, del, post, put, safeErrorMessage } from '@/lib/api';
import { useFeatures } from '@/lib/features';
import { dateTime } from '@/lib/format';
import { OwnerActionRecovery } from '@/components/owner/OwnerActionRecovery';
import { BusyButton, BusyOverlay } from '@/components/busy/Busy';
import {
  CLOUD_STATUS_LABEL,
  CLOUD_STATUS_TONE,
  cloudBindingNotice,
  cloudBindingPayload,
  type CloudBindingSummary,
  type CloudOption,
} from '@/lib/ps5Cloud';

export default function Ps5CloudBinding({
  id,
  consoleId,
  scope,
  accountId,
  agentId,
  summary,
  disabled = false,
  requiresSavedConnection = false,
  unifiedInForm = false,
  connectionSaved = false,
  statusOnly = false,
  forceExpandKey = 0,
  onChanged,
  children,
}: {
  id?: string;
  consoleId: string;
  scope: 'admin' | 'owner';
  accountId: string;
  agentId?: string | null;
  summary?: CloudBindingSummary | null;
  disabled?: boolean;
  requiresSavedConnection?: boolean;
  unifiedInForm?: boolean;
  /** Quando true e o vínculo Cloud ainda falta, abre a seção pronta para confirmar sem refazer testes. */
  connectionSaved?: boolean;
  /** O fluxo de conexão é o único ponto de confirmação. */
  statusOnly?: boolean;
  /** Incrementado pelo pai ao clicar no botão direto do banner/Publicação para abrir e rolar até aqui. */
  forceExpandKey?: number;
  onChanged: () => void;
  /** No modo `statusOnly`, substitui o texto padrão pelo que o "Salvar" vai gravar. */
  children?: React.ReactNode;
}) {
  const psappLinkEnabled = useFeatures()?.psapp_link_enabled === true;
  const context = `${consoleId}/${scope}/${accountId}/${agentId ?? ''}`;
  const generation = useRef(0);
  const sectionRef = useRef<HTMLElement | null>(null);
  const [discovery, setDiscovery] = useState<{ context: string; onlineId: string | null; options: CloudOption[] }>();
  const [optionId, setOptionId] = useState('');
  const [loading, setLoading] = useState(false);
  // Qual gravação está em curso (card 506): cada botão gira só na sua ação.
  const [pending, setPending] = useState<'' | 'save' | 'remove'>('');
  const saving = pending !== '';
  const [error, setError] = useState('');
  const [errorCode, setErrorCode] = useState('');
  const [okMsg, setOkMsg] = useState('');
  const [removing, setRemoving] = useState(false);
  const [removeReason, setRemoveReason] = useState('');
  const [expanded, setExpanded] = useState(false);

  useEffect(() => {
    generation.current++;
    setDiscovery(undefined);
    setOptionId('');
    setLoading(false);
    setError('');
    setErrorCode('');
    setOkMsg('');
    setExpanded(false);
    return () => {
      generation.current++;
    };
  }, [context]);

  useEffect(() => {
    if (!forceExpandKey) return;
    if (statusOnly) {
      document.getElementById('ps5-connection-selection')?.scrollIntoView?.({ behavior: 'smooth', block: 'center' });
      return;
    }
    setExpanded(true);
    sectionRef.current?.scrollIntoView?.({ behavior: 'smooth', block: 'center' });
  }, [forceExpandKey, statusOnly]);

  const status = summary?.status ?? 'missing';
  useEffect(() => {
    if (status === 'active') setExpanded(false);
  }, [status]);
  if (status === 'unsupported') return null;

  const options = discovery?.context === context ? discovery.options : [];
  const selectedOption = options.find((item) => item.option_id && item.option_id === optionId);
  const notice = cloudBindingNotice(summary, {
    scope,
    psappLinkEnabled,
    hasAgent: Boolean(agentId),
  });
  // Card #356: não bloqueia o botão no cliente por summary.psapp_ready (pode estar desatualizado se o
  // vínculo do PlayStation App acabou de ser concluído ou a conta mudou). O backend valida em tempo real.
  const canQuery = !disabled && !loading && !saving && Boolean(accountId) && Boolean(agentId);
  const hasBinding = status === 'active' || status === 'proposed' || status === 'approved_pending_apply';
  const missingOnSavedConnection = connectionSaved && !hasBinding && !requiresSavedConnection;
  const collapsedByDefault = status === 'active' || (unifiedInForm && !missingOnSavedConnection && !error && !discovery);
  const errorView = error && <Alert inline kind="error"><div className="stack"><span>{error}</span>{scope === 'owner' && <OwnerActionRecovery code={errorCode} />}</div></Alert>;

  if (statusOnly) {
    return <section id={id} className={`owner-data${scope === 'owner' ? ' owner-cloud-card' : ''}`} aria-label="Estado do vínculo Cloud do PS5">
      <div className="spread" style={{ gap: 8, flexWrap: 'wrap' }}>
        <strong>{scope === 'owner' && <Cloud size={18} aria-hidden />}Vínculo Cloud do PS5</strong>
        <StatusPill status={status} map={CLOUD_STATUS_LABEL} tone={CLOUD_STATUS_TONE[status]} />
      </div>
      {hasBinding && <dl className="kv">
        <dt>Console</dt><dd>{summary?.display_name || 'PS5'}</dd>
        {summary?.confirmed_at && <><dt>Confirmado em</dt><dd>{dateTime(summary.confirmed_at)}</dd></>}
        {summary?.approved_at && <><dt>Aprovado em</dt><dd>{dateTime(summary.approved_at)}</dd></>}
        {!!summary?.revision && <><dt>Revisão</dt><dd>{summary.revision}</dd></>}
      </dl>}
      {children ?? (!hasBinding && <p className="small muted" style={{ margin: 0 }}>Escolha a rede e a conta PSN vinculada acima e use “Consultar consoles PS5”. A confirmação do console e o vínculo Cloud são feitos junto à configuração de conexão.</p>)}
    </section>;
  }

  async function discover() {
    const request = ++generation.current;
    setOptionId('');
    setDiscovery(undefined);
    setLoading(true);
    setError('');
    setOkMsg('');
    try {
      const response = await post<{ online_id: string | null; options: CloudOption[] }>(
        `/${scope}/consoles/${consoleId}/ps5-cloud-options`,
        { account_id: accountId, ...(agentId ? { agent_id: agentId } : {}) },
      );
      if (generation.current === request) {
        setDiscovery({ context, onlineId: response.online_id, options: response.options });
      }
    } catch (failure) {
      if (generation.current === request) {
        setErrorCode(failure instanceof ApiError ? failure.code : '');
        setError(
          failure instanceof ApiError
            ? safeErrorMessage(failure)
            : 'Não foi possível consultar os consoles PS5 no PlayStation App. Tente novamente.',
        );
      }
    } finally {
      if (generation.current === request) setLoading(false);
    }
  }

  async function save() {
    if (!optionId || saving || requiresSavedConnection) return;
    setPending('save');
    setError('');
    setOkMsg('');
    try {
      await put(
        `/${scope}/consoles/${consoleId}/ps5-cloud-binding`,
        cloudBindingPayload({ accountId, optionId, confirmed: true, agentId }),
      );
      setDiscovery(undefined);
      setOptionId('');
      setOkMsg(
        scope === 'owner'
          ? 'Vínculo Cloud salvo para aprovação da equipe.'
          : 'Vínculo Cloud do PS5 salvo e ativo no agente.',
      );
      onChanged();
    } catch (failure) {
      setErrorCode(failure instanceof ApiError ? failure.code : '');
      setError(
        failure instanceof ApiError
          ? safeErrorMessage(failure)
          : 'Não foi possível salvar o vínculo Cloud. Consulte novamente e tente de novo.',
      );
    } finally {
      setPending('');
    }
  }

  async function confirmRemove() {
    if (removeReason.trim().length < 5 || saving) return;
    setPending('remove');
    setError('');
    setOkMsg('');
    try {
      await del(`/${scope}/consoles/${consoleId}/ps5-cloud-binding`, { reason: removeReason.trim() });
      setRemoving(false);
      setRemoveReason('');
      setOkMsg('Vínculo Cloud removido.');
      onChanged();
    } catch (failure) {
      setErrorCode(failure instanceof ApiError ? failure.code : '');
      setError(
        failure instanceof ApiError
          ? safeErrorMessage(failure)
          : 'Não foi possível remover o vínculo Cloud.',
      );
    } finally {
      setPending('');
    }
  }

  if (collapsedByDefault && !expanded) {
    return (
      <section
        id={id}
        ref={sectionRef}
        className="stack"
        aria-label="Vínculo Cloud do PS5"
        style={{
          padding: '8px 12px',
          borderRadius: 10,
          border: '1px solid var(--line)',
          background: 'rgba(255, 255, 255, .015)',
          gap: 6,
        }}
      >
        <div className="spread" style={{ gap: 8, flexWrap: 'wrap', alignItems: 'center' }}>
          <div className="row" style={{ gap: 8, flexWrap: 'wrap', alignItems: 'center' }}>
            <span className="small">
              <strong>Vínculo Cloud do PS5</strong>
              {hasBinding && (
                <>
                  {' · '}
                  <strong>{summary?.display_name || 'PS5'}</strong>
                  {summary?.revision ? <span className="muted"> · rev. {summary.revision}</span> : null}
                </>
              )}
              {!hasBinding && unifiedInForm && (
                <span className="muted"> · feito junto ao salvar: escolha o console em &quot;Consultar consoles PS5&quot; acima (não precisa vincular de novo aqui)</span>
              )}
            </span>
            <StatusPill status={status} map={CLOUD_STATUS_LABEL} tone={CLOUD_STATUS_TONE[status]} />
          </div>
          <button
            type="button"
            className="btn sm"
            aria-expanded={false}
            onClick={() => setExpanded(true)}
          >
            Gerenciar
          </button>
        </div>
        {okMsg && <Alert inline kind="ok">{okMsg}</Alert>}
      </section>
    );
  }

  return (
    <section
      id={id}
      ref={sectionRef}
      className="stack"
      aria-label="Vínculo Cloud do PS5"
      style={{
        padding: 12,
        borderRadius: 10,
        border: '1px solid var(--line)',
        background: 'rgba(255, 255, 255, .02)',
      }}
    >
      <div className="spread" style={{ gap: 8, flexWrap: 'wrap', alignItems: 'center' }}>
        <strong>Vínculo Cloud do PS5 (PlayStation App)</strong>
        <div className="row" style={{ gap: 8, alignItems: 'center' }}>
          <StatusPill status={status} map={CLOUD_STATUS_LABEL} tone={CLOUD_STATUS_TONE[status]} />
          {collapsedByDefault && (
            <button
              type="button"
              className="btn sm"
              aria-expanded={true}
              onClick={() => setExpanded(false)}
            >
              Recolher
            </button>
          )}
        </div>
      </div>
      <p className="small muted" style={{ margin: 0 }}>
        Identidade separada do Remote Play, usada para abrir e reabrir jogos pela nuvem sem editar o <code>config.json</code>.
        {missingOnSavedConnection && scope === 'admin'
          ? ' Confirmar por aqui ativa o vínculo Cloud imediatamente sem precisar refazer os testes de conexão.'
          : ''}
      </p>
      {hasBinding && (
        <p role="status" style={{ margin: 0 }}>
          PS5 Cloud vinculado: <strong>{summary?.display_name || 'PS5'}</strong>
          {summary?.revision ? <span className="small muted"> · revisão {summary.revision}</span> : null}
        </p>
      )}
      {notice && (
        <Alert inline kind={notice.kind}>
          {notice.kind === 'warn' ? (
            <span>
              <strong>
                {psappLinkEnabled ? 'Vínculo Cloud obrigatório: ' : 'Atenção — PS5 sem vínculo Cloud: '}
              </strong>
              {notice.text}
            </span>
          ) : (
            notice.text
          )}
        </Alert>
      )}
      {requiresSavedConnection && (
        <Alert inline kind="info">
          Salve primeiro o agente e a conta PSN em &quot;Salvar configuração&quot; acima (ou confirme o vínculo Cloud diretamente no formulário acima) antes de usar esta confirmação separada.
        </Alert>
      )}
      {okMsg && <Alert inline kind="ok">{okMsg}</Alert>}
      {!removing && errorView}

      <div className="row" style={{ gap: 8, flexWrap: 'wrap' }}>
        <BusyButton className="btn" busy={loading} busyLabel="Consultando PS5 no PlayStation App…" disabled={!canQuery} onClick={() => void discover()}>
          Consultar PS5 no PlayStation App
        </BusyButton>
        {hasBinding && (
          <button
            type="button"
            className="btn danger sm"
            disabled={disabled || saving}
            onClick={() => {
              setRemoveReason('');
              setRemoving(true);
            }}
          >
            Remover vínculo Cloud
          </button>
        )}
      </div>

      {discovery?.context === context && (
        <div className="stack" style={{ gap: 8 }}>
          {discovery.onlineId && (
            <p className="small muted" style={{ margin: 0 }}>
              Conta PlayStation App conferida: <strong>{discovery.onlineId}</strong>
            </p>
          )}
          {!options.length ? (
            <p role="status" className="small muted" style={{ margin: 0 }}>
              Nenhum console PS5 encontrado no PlayStation App desta conta.
            </p>
          ) : (
            <>
              <Field label="Escolha o console PS5 da conta (Cloud)">
                <select
                  value={optionId}
                  disabled={disabled || saving}
                  onChange={(e) => {
                    setOptionId(e.target.value);
                  }}
                >
                  <option value="">Selecione o PS5</option>
                  {options.map((opt, idx) => (
                    <option
                      key={idx}
                      value={opt.option_id ?? `unavailable-${idx}`}
                      disabled={!opt.option_id || opt.duplicate_name}
                    >
                      {opt.name}
                      {opt.previously_linked_on_hardware ? ' (vínculo anterior deste aparelho)' : ''}
                      {opt.reason ? ` — ${opt.reason}` : ''}
                    </option>
                  ))}
                </select>
              </Field>
              {selectedOption?.previously_linked_on_hardware && (
                <Alert inline kind="info">
                  Encontramos um vínculo Cloud anterior para este mesmo aparelho físico. O vínculo será restaurado ao confirmar.
                </Alert>
              )}
              <div>
                <BusyButton
                  className="btn primary"
                  busy={pending === 'save'}
                  busyLabel="Salvando vínculo Cloud…"
                  disabled={disabled || saving || requiresSavedConnection || !optionId}
                  onClick={() => void save()}
                >
                  Confirmar vínculo Cloud
                </BusyButton>
              </div>
            </>
          )}
        </div>
      )}

      <BusyOverlay active={saving} level={3} stalledHref={null}
        title={pending === 'remove' ? 'Removendo vínculo Cloud' : 'Salvando vínculo Cloud'}
        message={pending === 'remove' ? 'Removendo o vínculo Cloud do PS5…' : 'Salvando o vínculo Cloud do PS5 no agente…'}
        stalledMessage="O pedido continua em andamento. Recarregue a página e confira antes de tentar de novo." />

      {removing && (
        <Modal title="Remover vínculo Cloud do PS5" onClose={() => { if (!saving) setRemoving(false); }}>
          <div className="stack">
            {errorView}
            <p style={{ margin: 0 }}>
              Sem o vínculo Cloud, a abertura automática de jogos pela nuvem fica desativada até um novo vínculo ser confirmado.
            </p>
            <Field label="Motivo da remoção (mínimo 5 caracteres)" required>
              <textarea
                minLength={5}
                maxLength={500}
                value={removeReason}
                disabled={saving}
                onChange={(e) => setRemoveReason(e.target.value)}
              />
            </Field>
            <div className="row">
              <BusyButton
                className="btn danger"
                busy={pending === 'remove'}
                busyLabel="Removendo…"
                disabled={saving || removeReason.trim().length < 5}
                onClick={() => void confirmRemove()}
              >
                Confirmar remoção
              </BusyButton>
              <button type="button" className="btn" disabled={saving} onClick={() => setRemoving(false)}>
                Cancelar
              </button>
            </div>
          </div>
        </Modal>
      )}
    </section>
  );
}
