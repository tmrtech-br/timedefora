'use client';
import { Check, ExternalLink, Loader2 } from 'lucide-react';
import { useEffect, useRef, useState } from 'react';
import { BusyButton } from '@/components/busy/Busy';
import DigitCodeField from '@/components/DigitCodeField';
import { PayoutForm } from '@/components/owner/PayoutForm';
import { toast } from '@/components/Toaster';
import { Alert, BlockError, Skeleton } from '@/components/ui';
import { ApiError, post } from '@/lib/api';
import { useFeatures } from '@/lib/features';
import { dateTime } from '@/lib/format';
import { useApi } from '@/lib/hooks';
import {
  computePayoutSummary,
  formatCountdown,
  openStripeRedirect,
  RESEND_COOLDOWN_SECONDS,
  shouldShowPayoutSkeleton,
  shouldToastPixSaved,
  stripeToastForError,
  stripeToastForSync,
} from '@/lib/stripeOnboarding.mjs';
import styles from './PayoutSetup.module.css';

export type StripeView = { enabled: boolean; status: 'pending' | 'restricted' | 'active' | null };
type Destination = { kind: 'pix' | 'bank'; masked: string; updated_at: string };

const STRIPE_PILL: Record<'pending' | 'restricted' | 'active', { tone: string; label: string }> = {
  pending: { tone: 'amber', label: 'Pendente' },
  restricted: { tone: 'amber', label: 'Restrito' },
  active: { tone: 'green', label: 'Ativo' },
};

type StripeStepProps = {
  status: 'pending' | 'restricted' | 'active';
  stepNumber: number;
  primary: boolean;
  onReload: () => Promise<unknown> | void;
  renew?: boolean;
};

/** Passo 2 (ou passo único para streamer): cadastro adicional no Stripe de teste com código 8 dígitos estilo MFA. */
export function StripeOnboardingStep({ status, stepNumber, primary, onReload, renew = false }: StripeStepProps) {
  const [asking, setAsking] = useState(false);
  const [code, setCode] = useState('');
  const [codeError, setCodeError] = useState('');
  const [focusTick, setFocusTick] = useState(0);
  const [sendingCode, setSendingCode] = useState(false);
  const [openingStripe, setOpeningStripe] = useState(false);
  const [blockedUrl, setBlockedUrl] = useState<string | null>(null);
  const [cooldownUntil, setCooldownUntil] = useState(0);
  const [nowMs, setNowMs] = useState(() => Date.now());

  const sendingRef = useRef(false);
  const openingRef = useRef(false);
  const renewHandled = useRef(false);
  const stallTimerRef = useRef<number | null>(null);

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

  useEffect(() => {
    const clearStall = () => {
      if (stallTimerRef.current !== null) {
        window.clearTimeout(stallTimerRef.current);
        stallTimerRef.current = null;
      }
    };
    const onPageShow = (event: PageTransitionEvent) => {
      if (!event.persisted) return;
      clearStall();
      openingRef.current = false;
      setOpeningStripe(false);
      setBlockedUrl(null);
      void onReload();
    };
    window.addEventListener('pagehide', clearStall);
    window.addEventListener('beforeunload', clearStall);
    window.addEventListener('pageshow', onPageShow);
    return () => {
      clearStall();
      window.removeEventListener('pagehide', clearStall);
      window.removeEventListener('beforeunload', clearStall);
      window.removeEventListener('pageshow', onPageShow);
    };
  }, [onReload]);

  useEffect(() => {
    if (!renew || renewHandled.current || status === 'active') return;
    renewHandled.current = true;
    toast('warn', 'O link anterior venceu. Peça um novo código para continuar.', 'stripe-renew');
  }, [renew, status]);

  function startCooldown(seconds: number) {
    const until = Date.now() + Math.max(1, Math.ceil(seconds)) * 1000;
    setCooldownUntil((prev) => Math.max(prev, until));
    setNowMs(Date.now());
  }

  async function handleSendCode() {
    if (sendingRef.current || openingRef.current || cooldown > 0) return;
    sendingRef.current = true;
    setSendingCode(true);
    setCodeError('');
    setBlockedUrl(null);
    try {
      await post('/me/stripe-account/code');
      setCode('');
      setAsking(true);
      setFocusTick((n) => n + 1);
      startCooldown(RESEND_COOLDOWN_SECONDS);
      toast('ok', 'Código enviado para o seu e-mail. Ele vale por 5 minutos.', 'stripe-code');
    } catch (err) {
      const mapped = stripeToastForError(err, 'code');
      if (mapped.retryAfter) startCooldown(mapped.retryAfter);
      toast(mapped.kind, mapped.text, 'stripe-code');
    } finally {
      sendingRef.current = false;
      setSendingCode(false);
    }
  }

  async function handleOpenStripe() {
    if (openingRef.current || sendingRef.current) return;
    const clean = code.replace(/\D/g, '');
    if (clean.length !== 8) {
      setCodeError('Informe os 8 dígitos do código.');
      setFocusTick((n) => n + 1);
      toast('warn', 'Informe os 8 dígitos do código enviado ao seu e-mail.', 'stripe-code');
      return;
    }
    openingRef.current = true;
    setOpeningStripe(true);
    setCodeError('');
    setBlockedUrl(null);
    try {
      const { url } = await post<{ url: string }>('/me/stripe-account/link', { code: clean });
      setCode('');
      const nav = openStripeRedirect(url, {
        assign: (target) => window.location.assign(target),
        open: (target, name) => window.open(target, name),
      });
      if (nav.invalid) {
        throw new ApiError(502, { code: 'stripe_error' });
      }
      if (nav.blocked) {
        openingRef.current = false;
        setOpeningStripe(false);
        setBlockedUrl(url);
        toast('warn', 'O navegador bloqueou a abertura automática. Use o botão abaixo para abrir o cadastro no Stripe.', 'stripe-link');
        return;
      }
      toast('ok', 'Link gerado. Abrindo o cadastro no Stripe...', 'stripe-link');
      stallTimerRef.current = window.setTimeout(() => {
        stallTimerRef.current = null;
        openingRef.current = false;
        setOpeningStripe(false);
        setBlockedUrl(url);
        toast('warn', 'Se o cadastro no Stripe não abriu automaticamente, toque em "Continuar para o Stripe".', 'stripe-link');
      }, 6000);
    } catch (err) {
      openingRef.current = false;
      setOpeningStripe(false);
      const mapped = stripeToastForError(err, 'link');
      if (mapped.codeError) {
        setCodeError(mapped.codeError);
        setFocusTick((n) => n + 1);
      }
      if (mapped.retryAfter) startCooldown(mapped.retryAfter);
      if (err instanceof ApiError && err.code === 'stripe_onboarding_done') {
        setAsking(false);
        void onReload();
      }
      toast(mapped.kind, mapped.text, 'stripe-link');
    }
  }

  return (
    <li className={`${styles.step} ${primary ? styles.stepActive : ''}`}>
      <div className={styles.stepHeader}>
        <div className={styles.stepTitleRow}>
          <span className={`${styles.stepNumber} ${status === 'active' ? styles.stepNumberDone : ''}`} aria-hidden="true">
            {status === 'active' ? <Check size={15} /> : stepNumber}
          </span>
          <h3 className={styles.stepHeading}>Conta Stripe de teste</h3>
        </div>
        <span className={`pill ${STRIPE_PILL[status].tone}`}>
          {STRIPE_PILL[status].label}
        </span>
      </div>

      <p className="small muted" style={{ margin: 0 }}>
        {status === 'active'
          ? 'Cadastro concluído no ambiente de teste do Stripe. O repasse atual por Pix não muda.'
          : 'Você informa CPF, conta bancária, aceite dos termos e a selfie direto no Stripe. A Time de Fora não guarda esses dados. O repasse atual por Pix não muda.'}
      </p>

      {status !== 'active' && !asking && (
        <div className={styles.actions}>
          <BusyButton
            type="button"
            className={primary ? 'btn primary' : 'btn'}
            busy={sendingCode}
            busyLabel="Enviando código..."
            disabled={sendingCode || openingStripe || cooldown > 0}
            onClick={() => void handleSendCode()}
          >
            {cooldown > 0 ? `Aguarde ${formatCountdown(cooldown)}` : 'Completar cadastro no Stripe'}
          </BusyButton>
        </div>
      )}

      {status !== 'active' && asking && (
        <form
          className={styles.codeForm}
          noValidate
          onSubmit={(e) => {
            e.preventDefault();
            void handleOpenStripe();
          }}
        >
          <div className={styles.codeFieldWrap}>
            <DigitCodeField
              label="Código enviado ao seu e-mail (8 dígitos)"
              length={8}
              autoComplete="one-time-code"
              autoFocus
              focusSignal={focusTick}
              value={code}
              disabled={openingStripe || sendingCode}
              error={codeError || undefined}
              hint="Vale por 5 minutos e só pode ser usado uma vez."
              onError={(msg) => {
                setCodeError(msg);
                toast('warn', msg, 'stripe-code');
              }}
              onChange={(val) => {
                setCode(val);
                if (codeError) setCodeError('');
              }}
              onSubmit={() => void handleOpenStripe()}
            />
          </div>

          <div className={styles.actions}>
            <button
              type="submit"
              className={`${primary ? 'btn primary' : 'btn'} ${styles.openingBtn}`}
              disabled={openingStripe || sendingCode || code.length !== 8}
              aria-busy={openingStripe || undefined}
            >
              {openingStripe ? (
                <>
                  <Loader2 className="spin" size={16} aria-hidden="true" />
                  <span>Abrindo o Stripe...</span>
                </>
              ) : (
                'Abrir o cadastro no Stripe'
              )}
            </button>

            <BusyButton
              type="button"
              className="btn"
              busy={sendingCode}
              busyLabel="Enviando..."
              disabled={openingStripe || sendingCode || cooldown > 0}
              onClick={() => void handleSendCode()}
            >
              {cooldown > 0 ? `Reenviar em ${formatCountdown(cooldown)}` : 'Enviar outro código'}
            </BusyButton>
          </div>

          {blockedUrl && (
            <div className={styles.actions}>
              <a
                href={blockedUrl}
                target="_blank"
                rel="noopener noreferrer"
                className="btn primary"
              >
                <ExternalLink size={16} aria-hidden="true" />
                Continuar para o Stripe
              </a>
            </div>
          )}
        </form>
      )}
    </li>
  );
}

type PayoutSetupProps = {
  showPix?: boolean;
  readOnly?: boolean;
  returned?: boolean;
  renew?: boolean;
};

/** Card 597 (pacote 2b): tela única "Como você recebe" usada em /recebimentos (proprietários e streamers). */
export function PayoutSetup({ showPix = false, readOnly = false, returned = false, renew = false }: PayoutSetupProps) {
  const destinationApi = useApi<Destination | null>(showPix ? '/owner/payout-destination' : null);
  const stripeApi = useApi<StripeView>(readOnly ? null : '/me/stripe-account');
  const features = useFeatures();
  const [editingPix, setEditingPix] = useState(false);
  const syncHandled = useRef(false);

  const rawDest = destinationApi.data;
  const destination: Destination | null = rawDest && !Array.isArray(rawDest) && typeof rawDest === 'object' && 'kind' in rawDest
    ? rawDest
    : null;
  const hasPix = destination?.kind === 'pix';
  const pixError = Boolean(showPix && destinationApi.error);
  const stripeError = Boolean(!readOnly && stripeApi.error);
  const stripeEnabled = !readOnly && !stripeError && Boolean(stripeApi.data?.enabled && stripeApi.data?.status);
  const stripeStatus = stripeEnabled ? stripeApi.data!.status! : null;

  useEffect(() => {
    if (!returned || syncHandled.current || readOnly || !stripeApi.data?.enabled) return;
    syncHandled.current = true;
    void post<StripeView>('/me/stripe-account/sync?returned=true').then(
      async (synced) => {
        await stripeApi.reload();
        const notice = stripeToastForSync(synced?.status);
        if (notice) toast(notice.kind, notice.text, 'stripe-sync');
      },
      (err) => {
        const mapped = stripeToastForError(err, 'sync');
        toast(mapped.kind, mapped.text, 'stripe-sync');
      },
    );
  }, [returned, readOnly, stripeApi.data?.enabled, stripeApi.reload]);

  if (!showPix && stripeApi.error) {
    return <BlockError what="o cadastro de recebimento" error={stripeApi.error} onRetry={() => void stripeApi.reload()} />;
  }
  if (shouldShowPayoutSkeleton({
    showPix,
    destinationLoading: destinationApi.loading,
    destinationData: destinationApi.data,
    destinationError: destinationApi.error,
    stripeData: stripeApi.data,
    stripeError: stripeApi.error,
  })) {
    return <Skeleton h={showPix ? 180 : 120} />;
  }

  const summary = computePayoutSummary({
    showPix,
    destination,
    stripeEnabled,
    stripeStatus,
    pixError,
    stripeError,
  });

  const sla = features?.owner_payout_sla_text || 'em até 2 dias úteis após o encerramento da sessão, por transferência Pix manual da equipe';
  const showPixForm = !pixError && (!hasPix || editingPix || !stripeEnabled || stripeStatus === 'active');
  const willCollapsePixForm = shouldToastPixSaved({ stripeEnabled, stripeStatus });
  const stripeIsPrimary = summary.primaryStep === 'stripe' && !editingPix;

  return (
    <section className="card stack" aria-labelledby="como-voce-recebe-titulo">
      <h2 id="como-voce-recebe-titulo" style={{ margin: 0 }}>Como você recebe</h2>
      <Alert inline kind={summary.kind}>{summary.text}</Alert>

      {(showPix || stripeEnabled || stripeError) && (
        <ol className={styles.steps}>
          {showPix && (
            <li className={`${styles.step} ${summary.primaryStep === 'pix' || editingPix ? styles.stepActive : ''}`}>
              <div className={styles.stepHeader}>
                <div className={styles.stepTitleRow}>
                  <span className={`${styles.stepNumber} ${hasPix ? styles.stepNumberDone : ''}`} aria-hidden="true">
                    {hasPix ? <Check size={15} /> : '1'}
                  </span>
                  <h3 className={styles.stepHeading}>Chave Pix atual</h3>
                </div>
                <span className={`pill ${pixError ? 'red' : hasPix ? 'green' : 'amber'}`}>
                  {pixError ? 'Indisponível' : hasPix ? 'Cadastrada' : 'Obrigatória'}
                </span>
              </div>

              {destinationApi.error && (
                <BlockError what="a chave Pix" error={destinationApi.error} onRetry={() => void destinationApi.reload()} />
              )}

              {!pixError && hasPix && destination && (
                <div className={styles.pixSummaryRow}>
                  <p className={styles.pixMasked}>
                    Atual: <b>Pix · {destination.masked}</b> (desde {dateTime(destination.updated_at)})
                  </p>
                  {stripeEnabled && stripeStatus !== 'active' && !readOnly && (
                    <button
                      type="button"
                      className="btn sm"
                      style={{ minHeight: 44 }}
                      onClick={() => setEditingPix((v) => !v)}
                    >
                      {editingPix ? 'Fechar edição' : 'Alterar chave Pix'}
                    </button>
                  )}
                </div>
              )}

              {showPixForm && (
                <>
                  <ul className="small muted owner-payout-rules" aria-label="Regra de repasse">
                    <li><b>Quando:</b> o repasse é realizado {sla}.</li>
                    <li><b>Como:</b> apenas por Pix. Sua parte de cada sessão é apurada conforme o percentual vigente registrado na data da venda.</li>
                    <li><b>O que trava:</b> só conta sessão concluída sem problemas. Sem chave Pix cadastrada em seu nome, os valores permanecem identificados e disponíveis para regularização, e o console não pode ser publicado (a chave é obrigatória).</li>
                  </ul>
                  <fieldset disabled={readOnly} className="owner-readonly-fieldset">
                    <PayoutForm
                      suppressSuccessNotice={willCollapsePixForm}
                      onSaved={() => {
                        setEditingPix(false);
                        if (willCollapsePixForm) toast('ok', 'Chave Pix salva.', 'pix-saved');
                        void destinationApi.reload();
                      }}
                    />
                  </fieldset>
                </>
              )}
            </li>
          )}

          {stripeError && (
            <li className={styles.step}>
              <div className={styles.stepHeader}>
                <div className={styles.stepTitleRow}>
                  <span className={styles.stepNumber} aria-hidden="true">{showPix ? 2 : 1}</span>
                  <h3 className={styles.stepHeading}>{showPix ? 'Cadastro adicional de recebimento' : 'Conta Stripe de teste'}</h3>
                </div>
                <span className="pill red">Indisponível</span>
              </div>
              <BlockError
                what={showPix ? 'o cadastro adicional de recebimento' : 'o cadastro no Stripe'}
                error={stripeApi.error}
                onRetry={() => void stripeApi.reload()}
              />
            </li>
          )}

          {stripeEnabled && stripeStatus && (
            <StripeOnboardingStep
              status={stripeStatus}
              stepNumber={showPix ? 2 : 1}
              primary={stripeIsPrimary}
              onReload={stripeApi.reload}
              renew={renew}
            />
          )}
        </ol>
      )}
    </section>
  );
}

export default PayoutSetup;
