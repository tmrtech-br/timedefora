'use client';
import { useEffect, useId, useState } from 'react';
import { ApiError, get, put, safeErrorMessage } from '@/lib/api';
import { money } from '@/lib/format';
import type { Me } from '@/lib/types';

export type PaymentAccountData = {
  account: { nickname: string | null; email_masked: string | null } | null;
  provider: string;
  environment: 'test' | 'live' | null;
  token_configured: boolean;
  webhook_secret_configured: boolean;
  token_source?: 'tela' | 'env' | 'nenhuma';
  webhook_source?: 'tela' | 'env' | 'nenhuma';
  master_key_configured?: boolean;
  updated_at?: string | null;
  webhook_url: string;
  last_webhook: string | null;
  payments_live: boolean;
};

type Pendencies = {
  pending_payments: number;
  open_refunds: number;
  items: { kind: 'payment' | 'refund'; reservation_code: string; amount_cents: number; status: string; created_at: string }[];
};

type Props = {
  data: PaymentAccountData | null;
  error: ApiError | Error | null;
  me: Me | null;
  onRefresh: () => Promise<unknown>;
};

type FieldErrors = {
  environment?: string;
  accessToken?: string;
  webhookSecret?: string;
  reason?: string;
  totpCode?: string;
  confirmed?: string;
  pending?: string;
};

function formatDateTime(iso: string | null | undefined): string | null {
  if (!iso) return null;
  const dt = new Date(iso);
  if (Number.isNaN(dt.getTime())) return null;
  return dt.toLocaleString('pt-BR');
}

function envText(env: string | null | undefined): string {
  if (env === 'live') return 'Real';
  if (env === 'test') return 'Teste';
  return 'Não configurado';
}

function sourceSummary(data: PaymentAccountData): string {
  const tokenSrc = data.token_source ?? (data.token_configured ? 'env' : 'nenhuma');
  const webhookSrc = data.webhook_source ?? (data.webhook_secret_configured ? 'env' : 'nenhuma');
  if (tokenSrc === 'tela' || webhookSrc === 'tela') {
    const updated = formatDateTime(data.updated_at);
    return updated
      ? `Origem ativa: salvo na tela (criptografado) · Atualizado em ${updated}.`
      : 'Origem ativa: salvo na tela (criptografado).';
  }
  if (tokenSrc === 'env' || webhookSrc === 'env') {
    return 'Origem ativa: arquivo protegido do servidor (.env). Salvar pela tela passa a ter precedência sem reiniciar o servidor.';
  }
  return 'Nenhuma credencial salva na tela nem no arquivo protegido.';
}

export default function PaymentAccountSection({ data, error, me, onRefresh }: Props) {
  const idPrefix = useId();
  const isSuper = !!me?.roles.includes('superadmin');
  const hasSuperPerm = me?.permission_overrides?.['level:superadmin'] !== false;
  const hasVerifiedMfa = Boolean(me?.mfa_enabled && me?.mfa_verified);
  const canEdit = isSuper && hasSuperPerm;

  const currentEnv: 'test' | 'live' = data?.environment === 'live' ? 'live' : 'test';
  const [formEnv, setFormEnv] = useState<'test' | 'live'>(currentEnv);
  const [envTouched, setEnvTouched] = useState(false);
  const [step, setStep] = useState<1 | 2>(1);
  const [accessToken, setAccessToken] = useState('');
  const [webhookSecret, setWebhookSecret] = useState('');
  const [reason, setReason] = useState('');
  const [totpCode, setTotpCode] = useState('');
  const [confirmed, setConfirmed] = useState(false);
  const [saving, setSaving] = useState(false);
  const [copied, setCopied] = useState(false);
  const [topError, setTopError] = useState<string | null>(null);
  const [savedNotice, setSavedNotice] = useState<string | null>(null);
  const [fieldErrors, setFieldErrors] = useState<FieldErrors>({});
  const [pendencies, setPendencies] = useState<Pendencies | null>(null);
  const [pendingSeen, setPendingSeen] = useState(false);
  const [pendingLookupFailed, setPendingLookupFailed] = useState(false);

  useEffect(() => {
    if (!envTouched && data?.environment && (data.environment === 'test' || data.environment === 'live')) {
      setFormEnv(data.environment);
    }
  }, [data?.environment, envTouched]);

  // Limpa credenciais em memória ao desmontar (fechar seção ou sair da página).
  useEffect(() => () => {
    setAccessToken('');
    setWebhookSecret('');
    setTotpCode('');
    setReason('');
  }, []);

  function resetForm(keepNotice = false) {
    setAccessToken('');
    setWebhookSecret('');
    setTotpCode('');
    setReason('');
    setConfirmed(false);
    setStep(1);
    setEnvTouched(false);
    setFormEnv(data?.environment === 'live' ? 'live' : 'test');
    setFieldErrors({});
    setTopError(null);
    setPendencies(null);
    setPendingSeen(false);
    setPendingLookupFailed(false);
    if (!keepNotice) setSavedNotice(null);
  }

  async function handleCopyUrl(url: string) {
    try {
      await navigator.clipboard.writeText(url);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1200);
    } catch {
      /* área de transferência indisponível */
    }
  }

  // Card 480: o que ficaria preso na conta atual aparece antes da confirmação.
  async function loadPendencies() {
    setPendingSeen(false);
    setPendingLookupFailed(false);
    try {
      setPendencies(await get<Pendencies>('/admin/settings/payment-account/pendencies'));
    } catch {
      setPendencies(null);
      setPendingLookupFailed(true);
    }
  }

  function handleAdvanceToStep2() {
    const token = accessToken.trim();
    const webhook = webhookSecret.trim();
    const nextErrors: FieldErrors = {};
    if (!token || token.length > 1000 || /\s/.test(token)) {
      nextErrors.accessToken = data?.token_configured
        ? 'Informe o novo Access Token (sem espaços) para validar no Mercado Pago e substituir a credencial atual.'
        : 'Informe o Access Token do Mercado Pago (sem espaços).';
    }
    if (webhook && webhook.length > 1000) {
      nextErrors.webhookSecret = 'A assinatura do webhook deve ter no máximo 1000 caracteres.';
    }
    if (data?.payments_live && formEnv !== 'live') {
      nextErrors.environment = 'Desligue "Pagamentos reais" em Funções antes de selecionar o ambiente Teste.';
    }
    setFieldErrors(nextErrors);
    setTopError(null);
    setSavedNotice(null);
    if (Object.keys(nextErrors).length > 0) return;
    setStep(2);
    void loadPendencies();
  }

  async function handleSubmit() {
    const token = accessToken.trim();
    const webhook = webhookSecret.trim();
    const cleanReason = reason.trim();
    const cleanCode = totpCode.replace(/\s+/g, '');
    const nextErrors: FieldErrors = {};

    if (!token || token.length > 1000 || /\s/.test(token)) {
      nextErrors.accessToken = 'Informe um Access Token válido (sem espaços).';
    }
    if (webhook && webhook.length > 1000) {
      nextErrors.webhookSecret = 'A assinatura do webhook deve ter no máximo 1000 caracteres.';
    }
    if (cleanReason.length < 5) {
      nextErrors.reason = 'Informe um motivo com pelo menos 5 caracteres para a auditoria.';
    } else if (
      (token && cleanReason.includes(token))
      || (webhook && cleanReason.includes(webhook))
      || (cleanCode && cleanReason.includes(cleanCode))
    ) {
      nextErrors.reason = 'O motivo não deve conter credenciais ou código de autenticação.';
    }
    if (!/^\d{6}$/.test(cleanCode)) {
      nextErrors.totpCode = 'Informe o código de 6 dígitos do aplicativo autenticador.';
    }
    if (!confirmed) {
      nextErrors.confirmed = 'Marque a confirmação antes de salvar as chaves.';
    }
    if (pendencies?.items.length && !pendingSeen) {
      nextErrors.pending = 'Confirme que conferiu as pendências antes de trocar.';
    }
    if (data?.payments_live && formEnv !== 'live') {
      nextErrors.environment = 'Desligue "Pagamentos reais" em Funções antes de selecionar o ambiente Teste.';
    }

    setFieldErrors(nextErrors);
    setTopError(null);
    setSavedNotice(null);
    if (Object.keys(nextErrors).length > 0) return;

    setSaving(true);
    try {
      await put('/admin/settings/payment-account', {
        environment: formEnv,
        access_token: token,
        webhook_secret: webhook ? webhook : null,
        totp_code: cleanCode,
        reason: cleanReason,
        confirm_pending: pendingSeen,
      });
      await onRefresh();
      resetForm(true);
      setSavedNotice(
        data?.payments_live
          ? 'Credenciais do Mercado Pago atualizadas com segurança.'
          : 'Credenciais do Mercado Pago salvas com segurança. "Pagamentos reais" continua desligado.',
      );
    } catch (e) {
      const apiErr = e instanceof ApiError ? e : null;
      const errMap: FieldErrors = {};
      if (apiErr?.code === 'invalid_code') {
        errMap.totpCode = 'Código de duas etapas inválido ou expirado. Gere um novo código.';
      } else if (apiErr?.code === 'mp_token_invalid') {
        errMap.accessToken = `Token recusado na validação com o Mercado Pago. Confira se o token corresponde ao ambiente ${envText(formEnv)}.`;
      } else if (apiErr?.code === 'mp_environment_mismatch') {
        errMap.environment = 'Incompatível com o token informado.';
        errMap.accessToken = `A conta do token informado não corresponde ao ambiente ${envText(formEnv)}.`;
      } else if (apiErr?.code === 'payment_pending_confirmation_required') {
        void loadPendencies();
        errMap.pending = 'Há pendências na conta atual. Confira a lista e confirme.';
      } else if (apiErr?.code === 'payments_live_enabled') {
        errMap.environment = 'Desligue "Pagamentos reais" antes de selecionar Teste.';
      }
      setFieldErrors(errMap);
      setTopError(
        apiErr
          ? `${safeErrorMessage(apiErr)} As credenciais anteriores continuam válidas e nenhum valor digitado foi gravado ou exposto em log.`
          : 'Não foi possível salvar as novas credenciais. As credenciais anteriores continuam válidas.',
      );
    } finally {
      setSaving(false);
    }
  }

  const isConfigUnavailable = error instanceof ApiError && error.code === 'payment_config_unavailable';
  const masterKeyMissing = data?.master_key_configured === false;
  const isEmpty = !!data && !data.token_configured && !data.webhook_secret_configured;
  const envChanging = !!data?.token_configured && data.environment !== formEnv;
  const tokenSrc = data?.token_source ?? (data?.token_configured ? 'env' : 'nenhuma');
  const webhookSrc = data?.webhook_source ?? (data?.webhook_secret_configured ? 'env' : 'nenhuma');

  return (
    <>
      <p className="muted small" style={{ margin: 0 }}>
        A chave Pix que recebe as vendas é cadastrada no app ou site do Mercado Pago, na conta dona do Access Token. Não é cadastrada neste sistema nem pela URL do webhook.
      </p>

      {error && (
        <div className="alert error" role="alert">
          <span aria-hidden="true">✕</span>
          <div>
            <strong>Não foi possível carregar os dados da conta.</strong>
            {isConfigUnavailable && (
              <>
                <br />
                {safeErrorMessage(error)} {canEdit ? 'Se a chave mestra foi trocada, informe abaixo o novo Access Token e a nova assinatura do webhook para recadastrar.' : ''}
              </>
            )}
          </div>
        </div>
      )}

      {!data && !error && <p className="muted">Carregando conta de pagamentos…</p>}

      {data && (
        <div className="mp-status-grid">
          <div className="mp-status-box">
            <span className="mp-status-label">Conta conectada</span>
            <span className="mp-status-val">{data.account?.nickname || 'Não disponível'}</span>
            <span className="mp-status-sub">
              {data.account?.email_masked || (data.token_configured ? 'E-mail não disponível' : 'Configure o Access Token para consultar')}
            </span>
          </div>

          <div className="mp-status-box">
            <span className="mp-status-label">Ambiente configurado</span>
            <div>
              {data.provider !== 'mercadopago' ? (
                <span className="pill amber">Mercado Pago não selecionado</span>
              ) : !data.token_configured ? (
                <span className="pill amber">Não configurado</span>
              ) : data.environment === 'live' ? (
                <span className="pill purple">Real</span>
              ) : data.environment === 'test' ? (
                <span className="pill cyan">Teste</span>
              ) : (
                <span className="pill amber">Não disponível</span>
              )}
            </div>
            <span className="mp-status-sub">
              {data.provider !== 'mercadopago'
                ? `Provedor ativo: ${data.provider}`
                : !data.token_configured
                  ? `Padrão inicial: ${envText(data.environment)}`
                  : data.environment === 'live'
                    ? 'Credencial de conta real'
                    : 'Ambiente de teste (sandbox / usuário de teste)'}
            </span>
          </div>

          <div className="mp-status-box">
            <span className="mp-status-label">Access Token</span>
            <div>
              <span className={`pill ${data.token_configured ? 'green' : 'amber'}`}>
                <span className={`mp-dot ${data.token_configured ? 'green' : 'amber'}`} aria-hidden="true" />
                Configurado: {data.token_configured ? 'Sim' : 'Não'}
              </span>
            </div>
            <span className="mp-status-sub">
              {!data.token_configured
                ? 'Nenhuma chave salva'
                : tokenSrc === 'tela'
                  ? 'Cifrado no servidor · nunca exibido'
                  : 'Definido no arquivo protegido (.env) · nunca exibido'}
            </span>
          </div>

          <div className="mp-status-box">
            <span className="mp-status-label">Assinatura do webhook</span>
            <div>
              <span className={`pill ${data.webhook_secret_configured ? 'green' : 'amber'}`}>
                <span className={`mp-dot ${data.webhook_secret_configured ? 'green' : 'amber'}`} aria-hidden="true" />
                Configurada: {data.webhook_secret_configured ? 'Sim' : 'Não'}
              </span>
            </div>
            <span className="mp-status-sub">
              {!data.webhook_secret_configured
                ? 'Nenhuma assinatura salva'
                : webhookSrc === 'tela'
                  ? 'Cifrada no servidor · nunca exibida'
                  : 'Definida no arquivo protegido (.env) · nunca exibida'}
            </span>
          </div>

          <div className="mp-status-box">
            <span className="mp-status-label">Último aviso recebido</span>
            <span className="mp-status-val">{formatDateTime(data.last_webhook) || 'Nenhum registrado'}</span>
            <span className="mp-status-sub">{data.last_webhook ? 'Notificação do Mercado Pago' : 'Sem eventos recebidos'}</span>
          </div>

          <div className="mp-status-box">
            <span className="mp-status-label">Vendas reais</span>
            <div>
              <span className={`pill ${data.payments_live ? 'green' : 'amber'}`}>
                <span className={`mp-dot ${data.payments_live ? 'green' : 'amber'}`} aria-hidden="true" />
                {data.payments_live ? 'Ligadas' : 'Desligadas'}
              </span>
            </div>
            <span className="mp-status-sub">Controle separado em Funções → Pagamentos reais</span>
          </div>

          <div className="mp-status-box">
            <span className="mp-status-label">Forma de repasse</span>
            <span className="mp-status-val">Manual</span>
            <span className="mp-status-sub">Repasse aos proprietários separado desta conta</span>
          </div>

          <div className="mp-status-box">
            <span className="mp-status-label">Endereço do webhook</span>
            <div className="mp-webhook-row">
              <span className="mp-mono">{data.webhook_url}</span>
              <button type="button" className="btn sm" onClick={() => handleCopyUrl(data.webhook_url)}>
                {copied ? 'Copiado!' : 'Copiar endereço'}
              </button>
            </div>
          </div>
        </div>
      )}

      {(data || isConfigUnavailable) && (
        canEdit ? (
          <div className="mp-creds-panel" aria-label="Formulário de credenciais do Mercado Pago">
            <div className="mp-creds-head">
              <div>
                <h3>Credenciais do Mercado Pago</h3>
                <p>{data ? sourceSummary(data) : 'Recadastro disponível após configuração da chave mestra no servidor.'}</p>
              </div>
              <span className="pill purple">Somente superadministrador · 2FA</span>
            </div>

            <div className="alert warn">
              <span aria-hidden="true">⚠</span>
              <div>
                <strong>Salvar estas chaves NÃO liga as vendas reais.</strong> O interruptor <strong>Pagamentos reais</strong> (em Funções) permanece independente e continua exigindo ativação separada por superadministrador.
              </div>
            </div>

            {!hasVerifiedMfa && (
              <div className="alert error" role="alert">
                <span aria-hidden="true">✕</span>
                <div>
                  <strong>Autenticação em dois fatores obrigatória.</strong> Ative e confirme o 2FA da sua conta de superadministrador para informar ou trocar credenciais de pagamento.
                </div>
              </div>
            )}

            {masterKeyMissing && (
              <div className="alert error" role="alert">
                <span aria-hidden="true">✕</span>
                <div>
                  <strong>Chave mestra de pagamentos ausente no servidor.</strong> Configure <code>PAYMENT_SECRETS_KEYS</code> e <code>PAYMENT_SECRETS_KEY_VERSION</code> no arquivo protegido do servidor antes de salvar credenciais pela tela.
                </div>
              </div>
            )}

            {savedNotice && (
              <div className="alert ok" role="status">
                <span aria-hidden="true">✓</span>
                <div>{savedNotice}</div>
              </div>
            )}

            {topError && (
              <div className="alert error" role="alert">
                <span aria-hidden="true">✕</span>
                <div>
                  <strong>Não foi possível salvar as novas credenciais.</strong>
                  <br />
                  {topError}
                </div>
              </div>
            )}

            {isEmpty && !topError && !savedNotice && !masterKeyMissing && (
              <div className="alert info">
                <span aria-hidden="true">ℹ</span>
                <div>
                  Nenhuma credencial do Mercado Pago está configurada. Informe abaixo o Access Token, a assinatura do webhook e o ambiente para começar. As chaves são cifradas no servidor e <strong>nunca</strong> são exibidas de volta.
                </div>
              </div>
            )}

            {hasVerifiedMfa && (
              <>
                <div className="mp-stepper" aria-label="Etapas de salvamento">
                  <span className={`mp-step-chip ${step === 2 ? 'done' : 'current'}`}>
                    {step === 2 ? '✓' : '1'} · Informar credenciais e ambiente
                  </span>
                  <span className="dim" aria-hidden="true">→</span>
                  <span className={`mp-step-chip ${step === 2 ? 'current' : ''}`}>
                    2 · Confirmação em duas etapas e motivo
                  </span>
                </div>

                <div className={`field ${fieldErrors.environment ? 'invalid' : ''}`}>
                  <span className="mp-field-label">
                    <span>Ambiente do Mercado Pago</span>
                    {envChanging && !fieldErrors.environment && (
                      <span className="pill amber">Alterando: {envText(data?.environment)} → {envText(formEnv)}</span>
                    )}
                    {fieldErrors.environment && <span className="pill red">{fieldErrors.environment}</span>}
                  </span>
                  <div className="mp-env-choice">
                    <label className={`mp-env-opt ${formEnv === 'test' ? 'selected' : ''}`}>
                      <input
                        type="radio"
                        name={`${idPrefix}-mp-env`}
                        value="test"
                        checked={formEnv === 'test'}
                        disabled={saving || masterKeyMissing}
                        onChange={() => { setFormEnv('test'); setEnvTouched(true); setFieldErrors((prev) => ({ ...prev, environment: undefined })); }}
                      />
                      <div>
                        <strong>Teste (sandbox / usuário de teste)</strong>
                        <small>Para validar checkout Pix e webhook sem cobranças reais.</small>
                      </div>
                    </label>
                    <label className={`mp-env-opt ${formEnv === 'live' ? 'selected live' : ''}`}>
                      <input
                        type="radio"
                        name={`${idPrefix}-mp-env`}
                        value="live"
                        checked={formEnv === 'live'}
                        disabled={saving || masterKeyMissing}
                        onChange={() => { setFormEnv('live'); setEnvTouched(true); setFieldErrors((prev) => ({ ...prev, environment: undefined })); }}
                      />
                      <div>
                        <strong>Real (produção)</strong>
                        <small>Credenciais da conta real. Salvar aqui não liga &ldquo;Pagamentos reais&rdquo;.</small>
                      </div>
                    </label>
                  </div>
                </div>

                <div className="mp-form-grid">
                  <div className={`field ${fieldErrors.accessToken ? 'invalid' : ''}`}>
                    <label className="mp-field-label" htmlFor={`${idPrefix}-token`}>
                      <span>Access Token</span>
                      <span className={`pill ${data?.token_configured ? 'green' : 'amber'}`}>
                        Configurado: {data?.token_configured ? 'Sim' : 'Não'}
                      </span>
                    </label>
                    <input
                      id={`${idPrefix}-token`}
                      type="password"
                      autoComplete="new-password"
                      spellCheck={false}
                      maxLength={1000}
                      value={accessToken}
                      disabled={saving || masterKeyMissing}
                      aria-invalid={fieldErrors.accessToken ? true : undefined}
                      placeholder={data?.token_configured ? '•••••••••••••••• (informe o novo token para substituir)' : 'Cole o Access Token do Mercado Pago'}
                      onChange={(e) => { setAccessToken(e.target.value); setFieldErrors((prev) => ({ ...prev, accessToken: undefined })); }}
                    />
                    {fieldErrors.accessToken ? (
                      <span className="mp-field-err" role="alert">{fieldErrors.accessToken}</span>
                    ) : (
                      <span className="mp-field-hint">
                        {data?.token_configured
                          ? 'Valor atual oculto e irrecuperável pela tela. Informe o novo Access Token para validar no Mercado Pago e salvar.'
                          : 'Somente escrita: cifrado no servidor e nunca exibido novamente.'}
                      </span>
                    )}
                  </div>

                  <div className={`field ${fieldErrors.webhookSecret ? 'invalid' : ''}`}>
                    <label className="mp-field-label" htmlFor={`${idPrefix}-webhook`}>
                      <span>Assinatura do webhook (Webhook Secret)</span>
                      <span className={`pill ${data?.webhook_secret_configured ? 'green' : 'amber'}`}>
                        Configurada: {data?.webhook_secret_configured ? 'Sim' : 'Não'}
                      </span>
                    </label>
                    <input
                      id={`${idPrefix}-webhook`}
                      type="password"
                      autoComplete="new-password"
                      spellCheck={false}
                      maxLength={1000}
                      value={webhookSecret}
                      disabled={saving || masterKeyMissing}
                      aria-invalid={fieldErrors.webhookSecret ? true : undefined}
                      placeholder={data?.webhook_secret_configured ? '•••••••••••••••• (deixe em branco para manter)' : 'Cole a assinatura secreta do webhook'}
                      onChange={(e) => { setWebhookSecret(e.target.value); setFieldErrors((prev) => ({ ...prev, webhookSecret: undefined })); }}
                    />
                    {fieldErrors.webhookSecret ? (
                      <span className="mp-field-err" role="alert">{fieldErrors.webhookSecret}</span>
                    ) : (
                      <span className="mp-field-hint">
                        {data?.webhook_secret_configured
                          ? 'Deixe em branco para manter a assinatura atual ou informe a nova após girar no Mercado Pago.'
                          : 'Usada para validar o cabeçalho x-signature em /webhooks/mercadopago.'}
                      </span>
                    )}
                  </div>
                </div>

                {step === 1 ? (
                  <div className="row">
                    <button
                      type="button"
                      className="btn primary"
                      disabled={saving || masterKeyMissing}
                      onClick={handleAdvanceToStep2}
                    >
                      {isEmpty ? 'Continuar para confirmação (etapa 2 de 2)' : 'Trocar credenciais / ambiente (etapa 2 de 2)'}
                    </button>
                    {!isEmpty && (
                      <span className="small muted">As chaves salvas nunca são exibidas de volta nesta tela.</span>
                    )}
                  </div>
                ) : (
                  <div className="mp-confirm-box" aria-label="Etapa 2: Confirmação em duas etapas e motivo">
                    <div className="spread">
                      <h4>Etapa 2 de 2 — Confirmação em duas etapas e motivo</h4>
                      <span className="pill amber">Ação sensível · Auditoria obrigatória</span>
                    </div>

                    <ul className="mp-summary-list">
                      <li>
                        <span className="muted">Access Token</span>
                        <strong>Substituir por novo valor informado (não exibido)</strong>
                      </li>
                      <li>
                        <span className="muted">Assinatura do webhook</span>
                        <strong>
                          {webhookSecret.trim()
                            ? 'Substituir por novo valor informado (não exibido)'
                            : data?.webhook_secret_configured
                              ? 'Mantida (valor atual preservado)'
                              : 'Não informada (opcional)'}
                        </strong>
                      </li>
                      <li>
                        <span className="muted">Ambiente</span>
                        <strong>
                          {envChanging ? `${envText(data?.environment)} → ${envText(formEnv)}` : envText(formEnv)}
                        </strong>
                      </li>
                      <li>
                        <span className="muted">Vendas reais (Pagamentos reais)</span>
                        <strong>
                          {data?.payments_live ? 'Permanece LIGADO (controle separado)' : 'Permanece DESLIGADO ao salvar'}
                        </strong>
                      </li>
                    </ul>

                    {pendingLookupFailed && (
                      <div className="alert warn" role="alert">
                        <span aria-hidden="true">⚠</span>
                        <div>Não foi possível consultar pagamentos e estornos pendentes. <button type="button" className="btn sm" onClick={() => void loadPendencies()}>Tentar de novo</button></div>
                      </div>
                    )}

                    {!!pendencies?.items.length && (
                      <div className="alert warn" role="alert">
                        <span aria-hidden="true">⚠</span>
                        <div>
                          <strong>Há pendências na conta atual do Mercado Pago: {pendencies.pending_payments} pagamento(s) e {pendencies.open_refunds} estorno(s).</strong>
                          <p style={{ margin: '4px 0' }}>Se o novo token for de outra conta ou de outro ambiente, o sistema deixa de consultar esses pagamentos e de concluir esses estornos. Resolva-os antes, se puder.</p>
                          <ul style={{ margin: '4px 0', paddingLeft: 18 }}>
                            {pendencies.items.map((item, i) => (
                              <li key={i}>
                                {item.kind === 'payment' ? 'Pagamento pendente' : 'Estorno em aberto'} · reserva {item.reservation_code} · {money(item.amount_cents)} · {formatDateTime(item.created_at)}
                              </li>
                            ))}
                          </ul>
                          {pendencies.pending_payments + pendencies.open_refunds > pendencies.items.length && (
                            <p style={{ margin: '4px 0' }}>Mostrando os {pendencies.items.length} mais recentes.</p>
                          )}
                          <label className="mp-check-line">
                            <input type="checkbox" checked={pendingSeen} disabled={saving} onChange={(e) => { setPendingSeen(e.target.checked); setFieldErrors((prev) => ({ ...prev, pending: undefined })); }} />
                            <span>Conferi as pendências e quero trocar mesmo assim.</span>
                          </label>
                          {fieldErrors.pending && <span className="mp-field-err" role="alert">{fieldErrors.pending}</span>}
                        </div>
                      </div>
                    )}

                    <div className="mp-mfa-row">
                      <div className={`field ${fieldErrors.reason ? 'invalid' : ''}`}>
                        <label className="mp-field-label" htmlFor={`${idPrefix}-reason`}>Motivo da alteração (obrigatório)</label>
                        <input
                          id={`${idPrefix}-reason`}
                          type="text"
                          maxLength={500}
                          value={reason}
                          disabled={saving}
                          aria-invalid={fieldErrors.reason ? true : undefined}
                          placeholder="Ex.: Rotação de segurança ou troca da conta recebedora"
                          onChange={(e) => { setReason(e.target.value); setFieldErrors((prev) => ({ ...prev, reason: undefined })); }}
                        />
                        {fieldErrors.reason ? (
                          <span className="mp-field-err" role="alert">{fieldErrors.reason}</span>
                        ) : (
                          <span className="mp-field-hint">Mínimo 5 caracteres. Fica registrado na auditoria imutável (sem gravar as chaves).</span>
                        )}
                      </div>

                      <div className={`field ${fieldErrors.totpCode ? 'invalid' : ''}`}>
                        <label className="mp-field-label" htmlFor={`${idPrefix}-totp`}>Código 2FA (autenticador)</label>
                        <input
                          id={`${idPrefix}-totp`}
                          className="mp-totp-input"
                          type="text"
                          inputMode="numeric"
                          autoComplete="one-time-code"
                          maxLength={7}
                          value={totpCode}
                          disabled={saving}
                          aria-invalid={fieldErrors.totpCode ? true : undefined}
                          placeholder="000 000"
                          onChange={(e) => { setTotpCode(e.target.value.replace(/[^\d\s]/g, '')); setFieldErrors((prev) => ({ ...prev, totpCode: undefined })); }}
                        />
                        {fieldErrors.totpCode ? (
                          <span className="mp-field-err" role="alert">{fieldErrors.totpCode}</span>
                        ) : (
                          <span className="mp-field-hint">Confirmação em duas etapas exigida para superadministrador.</span>
                        )}
                      </div>
                    </div>

                    <div className={`field ${fieldErrors.confirmed ? 'invalid' : ''}`}>
                      <label className="mp-check-line">
                        <input
                          type="checkbox"
                          checked={confirmed}
                          disabled={saving}
                          onChange={(e) => { setConfirmed(e.target.checked); setFieldErrors((prev) => ({ ...prev, confirmed: undefined })); }}
                        />
                        <span>
                          Confirmo que conferi a conta do Mercado Pago e o ambiente selecionado, e estou ciente de que <strong>salvar não liga as vendas reais</strong>.
                        </span>
                      </label>
                      {fieldErrors.confirmed && <span className="mp-field-err" role="alert">{fieldErrors.confirmed}</span>}
                    </div>

                    <div className="row">
                      <button type="button" className="btn primary" disabled={saving || masterKeyMissing} onClick={handleSubmit}>
                        {saving ? 'Validando e salvando…' : 'Confirmar e salvar chaves'}
                      </button>
                      <button type="button" className="btn" disabled={saving} onClick={() => { setStep(1); setTopError(null); setFieldErrors({}); }}>
                        Voltar para etapa 1
                      </button>
                      <button type="button" className="btn" disabled={saving} onClick={() => resetForm(false)}>
                        Cancelar
                      </button>
                    </div>
                  </div>
                )}
              </>
            )}
          </div>
        ) : (
          <div className="mp-readonly-note" role="note">
            <span>
              Visualização somente leitura. Somente <strong>superadministradores</strong> com autenticação em dois fatores podem informar ou trocar o Access Token, a assinatura do webhook e o ambiente do Mercado Pago.
            </span>
            <span className="pill">Sem permissão de edição</span>
          </div>
        )
      )}
    </>
  );
}
