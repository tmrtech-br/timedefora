'use client';

import { BadgeCheck, CalendarCheck, Info, Landmark } from 'lucide-react';
import Link from 'next/link';
import { Fragment, useEffect, useState } from 'react';
import { BusyButton } from '@/components/busy/Busy';
import { useActing } from '@/components/busy/useActing';
import MfaDialog from '@/components/mfa/MfaDialog';
import styles from '@/components/PayoutSetup.module.css';
import { toast } from '@/components/Toaster';
import { Alert, BlockError, Field, Skeleton } from '@/components/ui';
import { type ApiError, post, put } from '@/lib/api';
import { useAuth } from '@/lib/auth';
import { maskPix, PIX_TYPES, pixError, type PixType } from '@/lib/pix';
import { SAME_PIX_BADGE_LABEL } from '@/lib/bankingConfig.mjs';
import {
  buildStreamerPixPayload,
  classifyStreamerPixError,
  type StreamerPixResponse,
  type StreamerPixState,
} from '@/lib/streamerPix.mjs';
import { formatCountdown, RESEND_COOLDOWN_SECONDS } from '@/lib/stripeOnboarding.mjs';
import { notifyStreamerAccessChanged } from '@/lib/useStreamerAccess';

type StreamerPixPanelProps = {
  pixState: StreamerPixState;
  pixError: ApiError | null;
  readOnly?: boolean;
  isDual?: boolean;
  sameAsOwner?: boolean;
  onAttention: () => void;
  onReloadPix: () => Promise<unknown> | void;
  onPixUpdated: (next: StreamerPixResponse) => void;
  onGoSupport?: () => void;
};

/**
 * Card 597 S2b: conteúdo do cartão Chave Pix do streamer (perfil streamer puro e dono+streamer).
 * Exibe somente chave mascarada e data sem hora (tratando data histórica desconhecida da migração 144).
 */
export default function StreamerPixPanel({
  pixState,
  pixError: loadError,
  readOnly = false,
  isDual = false,
  sameAsOwner = false,
  onAttention,
  onReloadPix,
  onPixUpdated,
  onGoSupport,
}: StreamerPixPanelProps) {
  const { me, refresh } = useAuth();
  const { isActing, act } = useActing();
  const [editing, setEditing] = useState(false);
  const [pixType, setPixType] = useState<PixType>('cpf');
  const [pixKey, setPixKey] = useState('');
  const [currentPassword, setCurrentPassword] = useState('');
  const [confirmationCode, setConfirmationCode] = useState('');
  const [fieldError, setFieldError] = useState<string | null>(null);
  const [formError, setFormError] = useState<{ kind: string; text: string } | null>(null);
  const [codeMessage, setCodeMessage] = useState<string | null>(null);
  const [mfaDialogOpen, setMfaDialogOpen] = useState(false);
  const [cooldownUntil, setCooldownUntil] = useState(0);
  const [nowMs, setNowMs] = useState(() => Date.now());

  const saving = isActing('streamer-pix-save');
  const sendingCode = isActing('streamer-pix-code');
  const working = saving || sendingCode;
  const cooldown = cooldownUntil > nowMs ? Math.ceil((cooldownUntil - nowMs) / 1000) : 0;

  useEffect(() => {
    if (cooldownUntil <= Date.now()) return;
    setNowMs(Date.now());
    const id = window.setInterval(() => {
      const current = Date.now();
      setNowMs(current);
      if (current >= cooldownUntil) window.clearInterval(id);
    }, 1000);
    return () => window.clearInterval(id);
  }, [cooldownUntil]);

  function startCooldown(seconds: number) {
    const until = Date.now() + Math.max(1, Math.ceil(seconds)) * 1000;
    setCooldownUntil((prev) => Math.max(prev, until));
    setNowMs(Date.now());
  }

  function clearSensitiveInputs() {
    setPixKey('');
    setCurrentPassword('');
    setConfirmationCode('');
    setFieldError(null);
    setCodeMessage(null);
  }

  function handleCancelEdit() {
    clearSensitiveInputs();
    setFormError(null);
    setEditing(false);
  }

  async function handleSendConfirmationCode() {
    if (working || cooldown > 0) return;
    setFormError(null);
    setCodeMessage(null);
    await act('streamer-pix-code', async () => {
      try {
        await post('/streamer/pix/confirmation');
        startCooldown(RESEND_COOLDOWN_SECONDS);
        const info = 'Enviamos um código de 8 dígitos para o seu e-mail. Ele vale por 5 minutos.';
        setCodeMessage(info);
        toast('ok', info, 'streamer-pix-code');
      } catch (err) {
        onAttention();
        const classified = classifyStreamerPixError(err);
        if (classified.retryAfter) startCooldown(classified.retryAfter);
        setFormError({ kind: classified.kind, text: classified.text });
        if (classified.kind === 'mfa' || classified.kind === 'password_required') void refresh();
      }
    });
  }

  async function handleSubmit(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    event.stopPropagation();
    if (working || readOnly) return;

    const validation = pixError(pixType, pixKey);
    if (validation) {
      setFieldError(validation);
      setFormError(null);
      return;
    }

    const showPassword = me ? me.has_password : true;
    if (showPassword && !currentPassword) {
      setFormError({ kind: 'auth', text: 'Informe sua senha atual para salvar a chave Pix.' });
      return;
    }
    if (!showPassword && confirmationCode.replace(/\D/g, '').length !== 8) {
      setFormError({ kind: 'auth', text: 'Informe os 8 dígitos do código enviado por e-mail.' });
      return;
    }

    setFieldError(null);
    setFormError(null);

    const payload = buildStreamerPixPayload({
      pixType,
      pixKey,
      hasPassword: showPassword,
      currentPassword,
      confirmationCode,
    });

    await act('streamer-pix-save', async () => {
      try {
        const saved = await put<StreamerPixResponse>('/streamer/pix', payload);
        clearSensitiveInputs();
        setFormError(null);
        setEditing(false);
        onPixUpdated(saved);
        notifyStreamerAccessChanged();
        toast('ok', 'Chave Pix salva. Enviamos um aviso para o seu e-mail.', 'streamer-pix-saved');
      } catch (err) {
        onAttention();
        const classified = classifyStreamerPixError(err);
        if (classified.retryAfter) startCooldown(classified.retryAfter);
        if (classified.kind === 'auth' || classified.kind === 'mfa_cooldown') {
          setCurrentPassword('');
          setConfirmationCode('');
        }
        if (classified.kind === 'mfa' || classified.kind === 'password_required') void refresh();
        if (classified.kind === 'terms' || classified.kind === 'unlinked') {
          notifyStreamerAccessChanged();
          void onReloadPix();
        } else if (classified.kind === 'error') {
          // B2: falha de rede ou 5xx pode ter gravado no servidor; ressincroniza GET /streamer/pix.
          void onReloadPix();
        }
        setFormError({ kind: classified.kind, text: classified.text });
      }
    });
  }

  if (pixState.status === 'loading') {
    return (
      <div role="status" aria-label="Carregando a chave Pix de streamer">
        <Skeleton h={96} />
      </div>
    );
  }

  if (pixState.status === 'email_unverified') {
    return (
      <Alert inline kind="warn">
        <span>
          Confirme seu e-mail antes de cadastrar ou alterar sua chave Pix de streamer.{' '}
          <Link className="link-purple" href="/verificar-email">Verificar e-mail</Link>
        </span>
      </Alert>
    );
  }

  if (pixState.status === 'terms_required') {
    return (
      <Alert inline kind="warn">
        <span>
          Aceite os termos atuais do streamer para cadastrar ou alterar sua chave Pix.{' '}
          <Link className="link-purple" href="/streamer">Ler e aceitar os termos</Link>
        </span>
      </Alert>
    );
  }

  if (pixState.status === 'unlinked') {
    return (
      <Alert inline kind="warn">
        <span>
          Seu cadastro de streamer está desvinculado ou arquivado e não permite alterar a chave Pix.{' '}
          {onGoSupport ? (
            <button type="button" className={styles.inlineAction} onClick={onGoSupport}>Abrir Suporte</button>
          ) : (
            <Link className="link-purple" href="/suporte">Ir para o Suporte</Link>
          )}
        </span>
      </Alert>
    );
  }

  if (pixState.status === 'error') {
    return <BlockError what="a chave Pix de streamer" error={loadError} onRetry={() => void onReloadPix()} />;
  }

  const showPassword = me ? me.has_password : true;
  const showForm = !readOnly && pixState.mfaState === 'ready' && (!pixState.hasPix || editing);
  const selectedTypeMeta = PIX_TYPES[pixType];
  const livePixProblem = pixKey.trim().length > 0 ? pixError(pixType, pixKey) : null;
  const displayedFieldError = fieldError ?? (
    livePixProblem && pixKey.length >= selectedTypeMeta.placeholder.length ? livePixProblem : undefined
  );
  const returnPath = isDual ? '/proprietario#recebimento' : '/streamer#recebimento';
  const metaRows = [
    {
      label: 'Chave',
      Icon: Landmark,
      value: pixState.hasPix
        ? `${pixState.maskedDisplay ?? 'Cadastrada'}${sameAsOwner ? ` · ${SAME_PIX_BADGE_LABEL}` : ''}`
        : 'Ainda não cadastrada',
    },
    ...(pixState.hasPix && pixState.updatedDateLabel
      ? [{ label: 'Última atualização', Icon: CalendarCheck, value: pixState.updatedDateLabel }]
      : []),
    { label: 'Situação', Icon: BadgeCheck, value: 'Obrigatória para receber' },
  ];

  return (
    <>
      <p className={`small muted ${styles.intro}`}>
        {isDual
          ? 'Chave Pix usada exclusivamente para as comissões dos seus cupons (separada da chave Pix do aluguel de consoles).'
          : 'Os repasses das comissões dos seus cupons são feitos para a chave Pix cadastrada abaixo.'}
      </p>

      {isDual ? (
        <dl className={styles.pixMeta}>
          {metaRows.map(({ label, value }) => (
            <Fragment key={label}>
              <dt>{label}</dt>
              <dd className={label === 'Chave' ? styles.pixMasked : undefined}>{value}</dd>
            </Fragment>
          ))}
        </dl>
      ) : (
        // Card 617: no portal do streamer, mesmas linhas com ícone dos dados do Stripe.
        <div className={`${styles.box} ${styles.details} ${styles.detailsWide}`}>
          <dl>
            {metaRows.map(({ label, value, Icon }) => (
              <div key={label} className={styles.detailRow}>
                <dt className={styles.detailTerm}>
                  <Icon size={15} className={styles.detailIcon} aria-hidden="true" />
                  <span>{label}</span>
                </dt>
                <dd className={styles.detailValue}>{value}</dd>
              </div>
            ))}
          </dl>
        </div>
      )}

      <div className={styles.box}>
        <h3><Info size={16} aria-hidden="true" />Segurança da chave Pix</h3>
        <p>
          Por segurança, depois de salva exibimos apenas a chave mascarada. O aviso de troca vai por e-mail para sua conta; se não reconhecer uma alteração, fale com o Suporte.
        </p>
      </div>

      {!readOnly && pixState.mfaState !== 'ready' && (
        <div className="stack">
          <Alert inline kind="warn">
            {pixState.mfaState === 'needs_setup'
              ? 'Ative a autenticação em dois fatores na sua conta Time de Fora para cadastrar ou alterar sua chave Pix.'
              : 'Confirme a autenticação em dois fatores desta sessão para cadastrar ou alterar sua chave Pix.'}
          </Alert>
          <div className={styles.actions}>
            <button type="button" className="btn primary" onClick={() => setMfaDialogOpen(true)}>
              {pixState.mfaState === 'needs_setup'
                ? 'Ativar autenticação em dois fatores'
                : 'Confirmar segundo fator'}
            </button>
            <Link
              className="btn"
              href={pixState.mfaState === 'needs_setup'
                ? `/configuracoes?proximo=${encodeURIComponent(returnPath)}#mfa`
                : `/mfa?proximo=${encodeURIComponent(returnPath)}`}
            >
              {pixState.mfaState === 'needs_setup' ? 'Abrir em Configurações' : 'Abrir tela de verificação'}
            </Link>
          </div>
        </div>
      )}

      {showForm && (
        <form className="stack" noValidate onSubmit={(e) => void handleSubmit(e)}>
          {formError && (
            <Alert
              inline
              kind={
                formError.kind === 'mfa'
                || formError.kind === 'mfa_cooldown'
                || formError.kind === 'password_required'
                || formError.kind === 'terms'
                  ? 'warn'
                  : 'error'
              }
            >
              <span>
                {formError.text}
                {formError.kind === 'mfa' && (
                  <>
                    {' '}
                    <button type="button" className={styles.inlineAction} onClick={() => setMfaDialogOpen(true)}>
                      Confirmar segundo fator
                    </button>
                  </>
                )}
                {formError.kind === 'terms' && (
                  <>
                    {' '}
                    <Link className="link-purple" href="/streamer">Ler e aceitar os termos</Link>
                  </>
                )}
                {formError.kind === 'email' && (
                  <>
                    {' '}
                    <Link className="link-purple" href="/verificar-email">Verificar e-mail</Link>
                  </>
                )}
              </span>
            </Alert>
          )}
          {codeMessage && <Alert inline kind="ok">{codeMessage}</Alert>}

          <div className="payout-grid owner-payout-fields">
            <Field label="Tipo de chave Pix">
              <select
                value={pixType}
                disabled={working}
                onChange={(e) => {
                  setPixType(e.target.value as PixType);
                  setPixKey('');
                  setFieldError(null);
                }}
              >
                {Object.entries(PIX_TYPES).map(([id, meta]) => (
                  <option key={id} value={id}>{meta.label}</option>
                ))}
              </select>
            </Field>

            <Field label="Chave Pix" error={displayedFieldError}>
              <input
                key={pixType}
                name="streamer_pix_key"
                required
                maxLength={140}
                autoComplete="off"
                disabled={working}
                inputMode={selectedTypeMeta.mode}
                placeholder={selectedTypeMeta.placeholder}
                value={pixKey}
                onChange={(e) => {
                  setPixKey(maskPix(pixType, e.target.value));
                  if (fieldError) setFieldError(null);
                }}
              />
            </Field>

            {showPassword && (
              <Field label="Senha atual">
                <input
                  name="streamer_current_password"
                  type="password"
                  autoComplete="current-password"
                  maxLength={128}
                  disabled={working}
                  required
                  value={currentPassword}
                  onChange={(e) => setCurrentPassword(e.target.value)}
                />
              </Field>
            )}
          </div>

          {!showPassword && (
            <div className="stack">
              <Field label="Código de confirmação por e-mail">
                <input
                  name="streamer_confirmation_code"
                  inputMode="numeric"
                  autoComplete="one-time-code"
                  pattern="[0-9]{8}"
                  minLength={8}
                  maxLength={8}
                  aria-describedby="streamer-pix-confirmation-help"
                  disabled={working}
                  required
                  value={confirmationCode}
                  onChange={(e) => setConfirmationCode(e.target.value.replace(/\D/g, '').slice(0, 8))}
                />
              </Field>
              <p id="streamer-pix-confirmation-help" className="small muted" style={{ margin: 0 }}>
                Confirme sua identidade com o código de 8 dígitos enviado ao seu e-mail. Ele vale por 5 minutos e só pode ser usado uma vez.
              </p>
              <div className={styles.actions}>
                <BusyButton
                  type="button"
                  className="btn"
                  busy={sendingCode}
                  busyLabel="Enviando…"
                  disabled={working || cooldown > 0}
                  onClick={() => void handleSendConfirmationCode()}
                >
                  <span className={styles.resend}>
                    <span>Enviar código por e-mail</span>
                    {cooldown > 0 && <small>Reenviar em {formatCountdown(cooldown)}</small>}
                  </span>
                </BusyButton>
              </div>
            </div>
          )}

          <p className="small muted" style={{ margin: 0 }}>
            O aviso de troca vai por e-mail para sua conta.
          </p>

          <div className={styles.actions}>
            <BusyButton
              type="submit"
              className="btn primary"
              busy={saving}
              busyLabel="Salvando…"
              disabled={working}
            >
              Salvar chave Pix
            </BusyButton>
            {pixState.hasPix && (
              <button type="button" className="btn" disabled={working} onClick={handleCancelEdit}>
                Cancelar
              </button>
            )}
          </div>
        </form>
      )}

      {!readOnly && pixState.mfaState === 'ready' && pixState.hasPix && !editing && (
        <div className={styles.actions}>
          <button
            type="button"
            className="btn"
            onClick={() => {
              setFormError(null);
              setEditing(true);
            }}
          >
            Alterar chave Pix
          </button>
        </div>
      )}

      {mfaDialogOpen && (
        <MfaDialog
          linkedStreamer
          subtitle="Use o autenticador da sua conta Time de Fora para autorizar o cadastro ou a alteração da sua chave Pix."
          onClose={() => setMfaDialogOpen(false)}
          onDone={() => {
            setMfaDialogOpen(false);
            setFormError(null);
            void refresh();
          }}
        />
      )}
    </>
  );
}
