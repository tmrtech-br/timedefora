'use client';

import Link from 'next/link';
import { useEffect, useState } from 'react';
import { BusyButton } from '@/components/busy/Busy';
import { useActing } from '@/components/busy/useActing';
import MfaDialog from '@/components/mfa/MfaDialog';
import styles from '@/components/PayoutSetup.module.css';
import { toast } from '@/components/Toaster';
import { Alert, Field, ModalShell } from '@/components/ui';
import { post, put } from '@/lib/api';
import { useAuth } from '@/lib/auth';
import {
  buildOwnerPixPayload,
  classifyOwnerPixError,
  USE_SAME_PIX_BUTTON_LABEL,
} from '@/lib/bankingConfig.mjs';
import { maskPix, PIX_TYPES, pixError, type PixType } from '@/lib/pix';
import {
  buildStreamerPixPayload,
  classifyStreamerPixError,
  type StreamerPixResponse,
} from '@/lib/streamerPix.mjs';
import { formatCountdown, RESEND_COOLDOWN_SECONDS } from '@/lib/stripeOnboarding.mjs';
import { notifyStreamerAccessChanged } from '@/lib/useStreamerAccess';

type SamePixDialogProps = {
  mfaState: 'ready' | 'needs_setup' | 'needs_verify';
  ownerTermsPending?: boolean;
  onClose: () => void;
  onOwnerSaved: () => Promise<unknown> | void;
  onStreamerSaved: (next: StreamerPixResponse) => void;
  onReloadStreamer?: () => Promise<unknown> | void;
};

type FormErrorState = {
  kind: string;
  ownerKind?: string;
  text: string;
};

/**
 * Card 599: define a mesma chave Pix para aluguel (proprietário) e comissões de cupons (streamer),
 * respeitando MFA e senha (ou códigos por e-mail em 2 passos para contas sem senha).
 *
 * Em qualquer falha de rede/5xx ou recusa parcial, ressincroniza os dois cartões e informa
 * exatamente o que foi salvo e o motivo real do servidor, permitindo repetir apenas o lado que falhou.
 */
export default function SamePixDialog({
  mfaState,
  ownerTermsPending = false,
  onClose,
  onOwnerSaved,
  onStreamerSaved,
  onReloadStreamer,
}: SamePixDialogProps) {
  const { me, refresh } = useAuth();
  const { isActing, act } = useActing();
  const [pixType, setPixType] = useState<PixType>('cpf');
  const [pixKey, setPixKey] = useState('');
  const [currentPassword, setCurrentPassword] = useState('');
  const [confirmationCode, setConfirmationCode] = useState('');
  const [streamerSaved, setStreamerSaved] = useState(false);
  const [fieldError, setFieldError] = useState<string | null>(null);
  const [formError, setFormError] = useState<FormErrorState | null>(null);
  const [codeMessage, setCodeMessage] = useState<string | null>(null);
  const [mfaDialogOpen, setMfaDialogOpen] = useState(false);
  const [cooldownUntil, setCooldownUntil] = useState(0);
  const [nowMs, setNowMs] = useState(() => Date.now());

  const saving = isActing('same-pix-save');
  const sendingCode = isActing('same-pix-code');
  const working = saving || sendingCode;
  const cooldown = cooldownUntil > nowMs ? Math.ceil((cooldownUntil - nowMs) / 1000) : 0;
  const showPassword = me ? me.has_password : true;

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

  function resyncBothCards() {
    void Promise.resolve(onOwnerSaved()).catch(() => {});
    void Promise.resolve(onReloadStreamer?.()).catch(() => {});
  }

  function handleClose() {
    if (working) return;
    if (streamerSaved) {
      toast(
        'warn',
        'Apenas a chave Pix de cupons (streamer) foi salva. A chave Pix do aluguel (proprietário) não foi alterada.',
        'same-pix-partial-close',
      );
      resyncBothCards();
    }
    clearSensitiveInputs();
    setFormError(null);
    setStreamerSaved(false);
    onClose();
  }

  async function handleSendCode() {
    if (working || cooldown > 0 || ownerTermsPending) return;
    setFormError(null);
    setCodeMessage(null);
    const endpoint = streamerSaved ? '/owner/payout-destination/confirmation' : '/streamer/pix/confirmation';
    await act('same-pix-code', async () => {
      try {
        await post(endpoint);
        startCooldown(RESEND_COOLDOWN_SECONDS);
        const info = streamerSaved
          ? 'Enviamos o código de 8 dígitos para confirmar o Pix do aluguel (proprietário). Ele vale por 5 minutos.'
          : 'Enviamos o código de 8 dígitos para confirmar o Pix de cupons (streamer). Ele vale por 5 minutos.';
        setCodeMessage(info);
        toast('ok', info, 'same-pix-code');
      } catch (err) {
        const classified = streamerSaved ? classifyOwnerPixError(err) : classifyStreamerPixError(err);
        if (classified.retryAfter) startCooldown(classified.retryAfter);
        setFormError({
          kind: classified.kind,
          ownerKind: streamerSaved ? classified.kind : undefined,
          text: classified.text,
        });
        if (classified.kind === 'mfa' || classified.kind === 'password_required') void refresh();
        if (classified.kind === 'error' || classified.kind === 'terms' || classified.kind === 'unlinked') {
          resyncBothCards();
        }
      }
    });
  }

  async function handleSubmit(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    event.stopPropagation();
    if (working || ownerTermsPending) return;

    const validation = pixError(pixType, pixKey);
    if (validation) {
      setFieldError(validation);
      setFormError(null);
      return;
    }

    if (showPassword && !currentPassword) {
      setFormError({ kind: 'auth', text: 'Informe sua senha atual para salvar nos dois cadastros.' });
      return;
    }
    if (!showPassword && confirmationCode.replace(/\D/g, '').length !== 8) {
      setFormError({ kind: 'auth', text: 'Informe os 8 dígitos do código enviado por e-mail.' });
      return;
    }

    setFieldError(null);
    setFormError(null);

    await act('same-pix-save', async () => {
      // Passo 1: salva primeiro no streamer (concentra MFA, carência de MFA, termos do streamer e vínculo).
      if (!streamerSaved) {
        try {
          const savedStreamer = await put<StreamerPixResponse>(
            '/streamer/pix',
            buildStreamerPixPayload({
              pixType,
              pixKey,
              hasPassword: showPassword,
              currentPassword,
              confirmationCode,
            }),
          );
          onStreamerSaved(savedStreamer);
          notifyStreamerAccessChanged();
          setStreamerSaved(true);

          // Contas sem senha precisam de um segundo código exclusivo para o endpoint do proprietário.
          if (!showPassword) {
            setConfirmationCode('');
            setCodeMessage(null);
            setCooldownUntil(0);
            toast('ok', 'Pix de cupons salvo. Agora confirme o código para o Pix do aluguel.', 'same-pix-step1');
            return;
          }
        } catch (err) {
          const classified = classifyStreamerPixError(err);
          if (classified.retryAfter) startCooldown(classified.retryAfter);
          if (classified.kind === 'auth' || classified.kind === 'mfa_cooldown') {
            setCurrentPassword('');
            setConfirmationCode('');
          }
          if (classified.kind === 'mfa' || classified.kind === 'password_required') void refresh();
          if (classified.kind === 'terms' || classified.kind === 'unlinked') {
            notifyStreamerAccessChanged();
            resyncBothCards();
          } else if (classified.kind === 'error') {
            // B2: falha de rede ou 5xx pode ter gravado no servidor; ressincroniza ambos os cartões.
            resyncBothCards();
          }
          setFormError({ kind: classified.kind, text: classified.text });
          return;
        }
      }

      // Passo 2: salva a mesma chave no proprietário (aluguel). Em nova tentativa, executa só este lado.
      try {
        await put(
          '/owner/payout-destination',
          buildOwnerPixPayload({
            pixType,
            pixKey,
            hasPassword: showPassword,
            currentPassword,
            confirmationCode,
          }),
        );
        await Promise.all([Promise.resolve(onOwnerSaved()), Promise.resolve(onReloadStreamer?.())]);
        notifyStreamerAccessChanged();
        clearSensitiveInputs();
        setFormError(null);
        setStreamerSaved(false);
        toast('ok', 'Mesma chave Pix salva para aluguel e cupons.', 'same-pix-saved');
        onClose();
      } catch (err) {
        const classified = classifyOwnerPixError(err);
        if (classified.retryAfter) startCooldown(classified.retryAfter);
        if (classified.kind === 'auth') {
          setCurrentPassword('');
          setConfirmationCode('');
        }
        if (classified.kind === 'password_required') void refresh();
        // M1 / B2: ressincroniza os dois cartões para refletir o estado real no servidor.
        resyncBothCards();
        setFormError({
          kind: 'partial',
          ownerKind: classified.kind,
          text: `Salvo em Pix de cupons (streamer). Não foi salvo em Pix do aluguel (proprietário): ${classified.text}`,
        });
      }
    });
  }

  const selectedTypeMeta = PIX_TYPES[pixType];
  const livePixProblem = pixKey.trim().length > 0 ? pixError(pixType, pixKey) : null;
  const displayedFieldError = fieldError ?? (
    livePixProblem && pixKey.length >= selectedTypeMeta.placeholder.length ? livePixProblem : undefined
  );
  const returnPath = '/proprietario#recebimento';

  return (
    <ModalShell
      title={USE_SAME_PIX_BUTTON_LABEL}
      allowEscape={!working}
      describedBy="same-pix-descricao"
      onClose={handleClose}
    >
      {ownerTermsPending && !streamerSaved ? (
        <div className="stack">
          <p id="same-pix-descricao" className="small muted" style={{ margin: 0 }}>
            Os termos vigentes do proprietário ainda não foram aceitos. Para evitar salvar apenas um dos cadastros, aceite os termos antes de aplicar a mesma chave nos dois.
          </p>
          <Alert inline kind="warn">
            <span>
              Aceite a versão vigente dos termos do proprietário para alterar a chave Pix do aluguel e aplicar a mesma chave nos dois cadastros.{' '}
              <Link className="link-purple" href="/proprietario/termos">Ler e aceitar termos</Link>
            </span>
          </Alert>
          <div className={`${styles.actions} ${styles.actionsEnd}`}>
            <button type="button" className="btn" onClick={handleClose}>Fechar</button>
          </div>
        </div>
      ) : mfaState !== 'ready' && !streamerSaved ? (
        <div className="stack">
          <p id="same-pix-descricao" className="small muted" style={{ margin: 0 }}>
            A alteração da chave Pix de cupons (streamer) exige autenticação em dois fatores ativa e confirmada nesta sessão.
          </p>
          <Alert inline kind="warn">
            {mfaState === 'needs_setup'
              ? 'Ative a autenticação em dois fatores na sua conta Time de Fora para definir a mesma chave Pix para aluguel e cupons.'
              : 'Confirme a autenticação em dois fatores desta sessão para definir a mesma chave Pix para aluguel e cupons.'}
          </Alert>
          <div className={styles.actions}>
            <button type="button" className="btn primary" onClick={() => setMfaDialogOpen(true)}>
              {mfaState === 'needs_setup'
                ? 'Ativar autenticação em dois fatores'
                : 'Confirmar segundo fator'}
            </button>
            <Link
              className="btn"
              href={mfaState === 'needs_setup'
                ? `/configuracoes?proximo=${encodeURIComponent(returnPath)}#mfa`
                : `/mfa?proximo=${encodeURIComponent(returnPath)}`}
            >
              {mfaState === 'needs_setup' ? 'Abrir em Configurações' : 'Abrir tela de verificação'}
            </Link>
            <button type="button" className="btn" onClick={handleClose}>Cancelar</button>
          </div>
        </div>
      ) : (
        <form className="stack" noValidate onSubmit={(e) => void handleSubmit(e)}>
          <p id="same-pix-descricao" className="small muted" style={{ margin: 0 }}>
            Informe a chave Pix que deseja usar tanto para o aluguel (proprietário) quanto para as comissões de cupons (streamer). Por segurança, chaves já salvas não são exibidas.
          </p>

          {streamerSaved && !formError && (
            <Alert inline kind="ok">
              {showPassword
                ? 'Salvo em Pix de cupons (streamer). Tente novamente para concluir apenas no aluguel (proprietário).'
                : 'Passo 1 concluído: salvo em Pix de cupons (streamer). Agora envie e informe o código por e-mail para concluir no aluguel (proprietário).'}
            </Alert>
          )}

          {formError && (
            <Alert
              inline
              kind={
                formError.kind === 'mfa'
                || formError.kind === 'mfa_cooldown'
                || formError.kind === 'password_required'
                || formError.kind === 'terms'
                || formError.kind === 'partial'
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
                {formError.ownerKind === 'terms' && (
                  <>
                    {' '}
                    <Link className="link-purple" href="/proprietario/termos">Ler e aceitar termos do proprietário</Link>
                  </>
                )}
                {(formError.kind === 'email' || formError.ownerKind === 'email') && (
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
                disabled={working || streamerSaved}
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
                name="same_pix_key"
                required
                maxLength={140}
                autoComplete="off"
                disabled={working || streamerSaved}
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
                  name="same_pix_current_password"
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
              <Field label={streamerSaved ? 'Código por e-mail — aluguel (passo 2 de 2)' : 'Código por e-mail — cupons (passo 1 de 2)'}>
                <input
                  name="same_pix_confirmation_code"
                  inputMode="numeric"
                  autoComplete="one-time-code"
                  pattern="[0-9]{8}"
                  minLength={8}
                  maxLength={8}
                  disabled={working}
                  required
                  value={confirmationCode}
                  onChange={(e) => setConfirmationCode(e.target.value.replace(/\D/g, '').slice(0, 8))}
                />
              </Field>
              <div className={styles.actions}>
                <BusyButton
                  type="button"
                  className="btn"
                  busy={sendingCode}
                  busyLabel="Enviando…"
                  disabled={working || cooldown > 0}
                  onClick={() => void handleSendCode()}
                >
                  <span className={styles.resend}>
                    <span>{streamerSaved ? 'Enviar código por e-mail (aluguel)' : 'Enviar código por e-mail (cupons)'}</span>
                    {cooldown > 0 && <small>Reenviar em {formatCountdown(cooldown)}</small>}
                  </span>
                </BusyButton>
              </div>
            </div>
          )}

          <p className="small muted" style={{ margin: 0 }}>
            Você receberá um aviso por e-mail sobre a alteração da chave Pix.
          </p>

          <div className={`${styles.actions} ${styles.actionsEnd}`}>
            <button type="button" className="btn" disabled={working} onClick={handleClose}>
              Cancelar
            </button>
            <BusyButton
              type="submit"
              className="btn primary"
              busy={saving}
              busyLabel="Salvando…"
              disabled={working}
            >
              {showPassword
                ? (streamerSaved ? 'Tentar novamente no aluguel' : 'Salvar nos dois cadastros')
                : (streamerSaved ? 'Concluir no aluguel (2/2)' : 'Confirmar cupons (1/2)')}
            </BusyButton>
          </div>
        </form>
      )}

      {mfaDialogOpen && (
        <MfaDialog
          linkedStreamer
          subtitle="Use o autenticador da sua conta Time de Fora para autorizar o cadastro da chave Pix."
          onClose={() => setMfaDialogOpen(false)}
          onDone={() => {
            setMfaDialogOpen(false);
            setFormError(null);
            void refresh();
          }}
        />
      )}
    </ModalShell>
  );
}
