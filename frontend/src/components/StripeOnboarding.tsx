'use client';
import { Check, ChevronDown, ExternalLink, Info, Loader2 } from 'lucide-react';
import Link from 'next/link';
import { useEffect, useRef, useState } from 'react';
import { BusyButton } from '@/components/busy/Busy';
import DigitCodeField from '@/components/DigitCodeField';
import { PayoutForm } from '@/components/owner/PayoutForm';
import StreamerPixPanel from '@/components/streamer/StreamerPixCard';
import { toast } from '@/components/Toaster';
import { Alert, BlockError, ModalShell, Skeleton } from '@/components/ui';
import { ApiError, post } from '@/lib/api';
import { useAuth } from '@/lib/auth';
import { useFeatures } from '@/lib/features';
import { dateTime } from '@/lib/format';
import { useApi } from '@/lib/hooks';
import {
  computeStreamerOnlySummary,
  resolveStreamerPixState,
  type StreamerPixResponse,
} from '@/lib/streamerPix.mjs';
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

export type StripeView = { enabled: boolean; status: 'pending' | 'restricted' | 'active' | null; streamer_terms_required?: boolean; streamer_pix_required?: boolean };
type Destination = { kind: 'pix' | 'bank'; masked: string; updated_at: string };

const STRIPE_PILL: Record<'pending' | 'restricted' | 'active', { tone: string; label: string }> = {
  pending: { tone: 'amber', label: 'Pendente' },
  restricted: { tone: 'amber', label: 'Restrita' },
  active: { tone: 'green', label: 'Ativa' },
};

/** Depois da volta do Stripe, a conferência dele pode demorar: relê sozinho nestes intervalos enquanto não ativa. */
const RECHECK_DELAYS_MS = [5000, 15000, 30000];

type StripeStepProps = {
  status: 'pending' | 'restricted' | 'active';
  stepNumber: number;
  onReload: () => Promise<unknown> | void;
  renew?: boolean;
  open: boolean;
  onToggle: () => void;
  /** Erro ou link manual que o usuário precisa ver: abre o cartão. */
  onAttention: () => void;
};

/** Passo 2 (ou passo único para streamer): cadastro adicional no Stripe de teste com código 8 dígitos estilo MFA. */
export function StripeOnboardingStep({ status, stepNumber, onReload, renew = false, open, onToggle, onAttention }: StripeStepProps) {
  const [asking, setAsking] = useState(false);
  const [code, setCode] = useState('');
  const [codeError, setCodeError] = useState('');
  const [focusTick, setFocusTick] = useState(0);
  const [sendingCode, setSendingCode] = useState(false);
  const [openingStripe, setOpeningStripe] = useState(false);
  const [confirming, setConfirming] = useState(false);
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
      setConfirming(false);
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

  /** Valida o código e pede a confirmação; nada é enviado antes de "Continuar". */
  function askToOpen() {
    if (openingRef.current || sendingRef.current) return;
    if (code.replace(/\D/g, '').length !== 8) {
      setCodeError('Informe os 8 dígitos do código.');
      setFocusTick((n) => n + 1);
      toast('warn', 'Informe os 8 dígitos do código enviado ao seu e-mail.', 'stripe-code');
      return;
    }
    setConfirming(true);
  }

  async function handleOpenStripe() {
    setConfirming(false);
    if (openingRef.current || sendingRef.current) return;
    const clean = code.replace(/\D/g, '');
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
        onAttention();
        toast('warn', 'O navegador bloqueou a abertura automática. Use o botão abaixo para abrir o cadastro no Stripe.', 'stripe-link');
        return;
      }
      toast('ok', 'Link gerado. Abrindo o cadastro no Stripe...', 'stripe-link');
      stallTimerRef.current = window.setTimeout(() => {
        stallTimerRef.current = null;
        openingRef.current = false;
        setOpeningStripe(false);
        setBlockedUrl(url);
        onAttention();
        toast('warn', 'Se o cadastro no Stripe não abriu automaticamente, toque em "Continuar para o Stripe".', 'stripe-link');
      }, 6000);
    } catch (err) {
      openingRef.current = false;
      setOpeningStripe(false);
      const mapped = stripeToastForError(err, 'link');
      onAttention();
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

  const done = status === 'active';

  return (
    <AccordionCard id="stripe" mark={done ? <Check size={16} /> : stepNumber} done={done} title="Conta Stripe de teste" pill={STRIPE_PILL[status]}
      open={open} onToggle={onToggle}
      overlay={confirming && (
        <ModalShell
          title="Abrir o cadastro no Stripe"
          compact
          allowEscape
          showCloseButton={false}
          describedBy="stripe-confirmacao-texto"
          onClose={() => setConfirming(false)}
        >
          <p id="stripe-confirmacao-texto" style={{ marginTop: 0 }}>
            Você será redirecionado para o Stripe para concluir o cadastro. Ao terminar, você volta automaticamente para esta tela.
          </p>
          <div className={`${styles.actions} ${styles.actionsEnd}`}>
            <button type="button" className="btn" data-autofocus onClick={() => setConfirming(false)}>Cancelar</button>
            <button type="button" className="btn primary" onClick={() => void handleOpenStripe()}>Continuar</button>
          </div>
        </ModalShell>
      )}
    >
      <p className={`small muted ${styles.intro}`}>
        {done
          ? 'Cadastro concluído no ambiente de teste do Stripe. A conta Stripe é adicional: a chave Pix continua obrigatória.'
          : 'Você informa CPF, conta bancária, aceite dos termos e a selfie direto no Stripe. A Time de Fora não guarda esses dados. A conta Stripe é adicional: a chave Pix continua obrigatória.'}
      </p>

      <div className={styles.rules}>
        <div className={styles.box}>
          <h3><Info size={16} aria-hidden="true" />Repasse pelo Stripe (modo teste)</h3>
          <ul aria-label="Regra de repasse pelo Stripe">
            <li><b>Quando:</b> automático, uma vez por semana, no dia e horário definidos pela Time de Fora. Entram só vendas com mais de 7 dias e de sessões encerradas há pelo menos 24 horas.</li>
            <li><b>Como:</b> transferência para a sua conta Stripe. Sua parte de cada sessão segue o percentual vigente na data da venda; se a mesma pessoa for proprietário e streamer da venda, as duas partes vão juntas.</li>
            <li><b>O que trava:</b> com a conta Stripe incompleta ou restrita, os valores ficam retidos e identificados até regularizar. Venda estornada não é repassada.</li>
          </ul>
          <p>Modo de teste: nenhuma transferência de dinheiro real. Vale só para vendas pagas pelo Stripe de teste, que não entram no repasse por Pix.</p>
        </div>
      </div>

      <div className={styles.extra}>
        {!done && (
          <div className={styles.box}>
            <h3><Info size={16} aria-hidden="true" />Requisitos do cadastro no Stripe</h3>
            <ul>
              <li>CPF, dados bancários e selfie, informados diretamente no Stripe</li>
              <li>Validação em tempo real no ambiente de testes</li>
              <li>Seus dados estão seguros e não são salvos pela Time de Fora</li>
            </ul>
          </div>
        )}
      </div>

      <div className={styles.footer}>
      {!done && asking && (
        <form
          id="stripe-codigo-form"
          className={styles.codeForm}
          noValidate
          onSubmit={(e) => {
            e.preventDefault();
            askToOpen();
          }}
        >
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
            onSubmit={askToOpen}
          />
        </form>
      )}

      {!done && !asking && (
        <div className={`${styles.actions} ${styles.actionsCentered}`}>
          <BusyButton
            type="button"
            className="btn primary"
            busy={sendingCode}
            busyLabel="Enviando código..."
            disabled={sendingCode || openingStripe || cooldown > 0}
            onClick={() => void handleSendCode()}
          >
            {cooldown > 0 ? `Aguarde ${formatCountdown(cooldown)}` : 'Completar cadastro no Stripe'}
          </BusyButton>
        </div>
      )}

      {!done && asking && (
        <div className={`${styles.actions} ${styles.actionsCentered}`}>
          <button
            type="submit"
            form="stripe-codigo-form"
            className={`btn primary ${styles.openingBtn}`}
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
            <span className={styles.resend}>
              <span>Enviar outro código</span>
              {cooldown > 0 && <small>Reenviar em {formatCountdown(cooldown)}</small>}
            </span>
          </BusyButton>
        </div>
      )}

      {!done && blockedUrl && (
        <div className={`${styles.actions} ${styles.actionsCentered}`}>
          <a href={blockedUrl} target="_blank" rel="noopener noreferrer" className="btn primary">
            <ExternalLink size={16} aria-hidden="true" />
            Continuar para o Stripe
          </a>
        </div>
      )}

      </div>
    </AccordionCard>
  );
}

/** Cartão em acordeão. O conteúdo fica montado quando retraído, então nada digitado se perde. */
function AccordionCard({ id, mark, done, title, pill, open, onToggle, overlay, children }: {
  id: 'pix' | 'streamer-pix' | 'stripe';
  mark: React.ReactNode;
  done: boolean;
  title: string;
  pill: { tone: string; label: string };
  open: boolean;
  onToggle: () => void;
  overlay?: React.ReactNode;
  children: React.ReactNode;
}) {
  return (
    <section className={`card ${styles.card}`} aria-labelledby={`${id}-titulo`}>
      <h2 className={styles.heading}>
        <button type="button" className={styles.trigger} aria-expanded={open} aria-controls={`${id}-painel`} onClick={onToggle}>
          <span className={`${styles.mark} ${done ? styles.markDone : ''}`} aria-hidden="true">{mark}</span>
          <span className={styles.titleRow}>
            <span id={`${id}-titulo`}>{title}</span>
            <span className={`pill ${pill.tone}`}>{pill.label}</span>
          </span>
          <ChevronDown className={styles.chevron} size={20} aria-hidden="true" />
        </button>
      </h2>
      <div id={`${id}-painel`} className={styles.panel} hidden={!open}>
        {children}
      </div>
      {overlay}
    </section>
  );
}

type PayoutSetupProps = {
  showPix?: boolean;
  readOnly?: boolean;
  returned?: boolean;
  renew?: boolean;
  profile?: 'owner' | 'streamer' | 'dual';
  streamerPix?: { hasPix?: boolean | null; masked?: string | null; keyType?: string | null } | null;
  streamerTermsPending?: boolean;
  streamerArchived?: boolean;
  onGoSupport?: () => void;
  onGoSummary?: () => void;
};

/** Card 597: tela de recebimento usada nas Configurações bancárias (proprietário e streamer) e em /recebimentos. */
export function PayoutSetup({
  showPix = false,
  readOnly = false,
  returned = false,
  renew = false,
  profile,
  streamerPix = null,
  streamerTermsPending = false,
  streamerArchived = false,
  onGoSupport,
  onGoSummary,
}: PayoutSetupProps) {
  const { me } = useAuth();
  const isStreamerOnly = profile === 'streamer' && !showPix;
  const isDual = profile === 'dual' && !readOnly;
  const showStreamerPix = isStreamerOnly || isDual;
  const shouldFetchStreamerPix = showStreamerPix && !readOnly && !streamerArchived && !streamerTermsPending && me?.email_verified !== false;
  const destinationApi = useApi<Destination | null>(showPix ? '/owner/payout-destination' : null);
  const streamerPixApi = useApi<StreamerPixResponse>(shouldFetchStreamerPix ? '/streamer/pix' : null);
  const stripeApi = useApi<StripeView>(readOnly ? null : '/me/stripe-account');
  const features = useFeatures();
  const [editingPix, setEditingPix] = useState(false);
  // Um cartão aberto por vez; começam retraídos, salvo na volta do Stripe.
  const [openCard, setOpenCard] = useState<'pix' | 'streamer-pix' | 'stripe' | null>(returned || renew ? 'stripe' : null);
  const toggleCard = (card: 'pix' | 'streamer-pix' | 'stripe') => setOpenCard((current) => (current === card ? null : card));
  const syncHandled = useRef(false);
  const [syncing, setSyncing] = useState(returned);
  const alive = useRef(true);
  const recheckTimer = useRef<number | null>(null);

  const rawDest = destinationApi.data;
  const destination: Destination | null = rawDest && !Array.isArray(rawDest) && typeof rawDest === 'object' && 'kind' in rawDest
    ? rawDest
    : null;
  const rawStreamerPix = streamerPixApi.data;
  const fetchedStreamerPix: StreamerPixResponse | null = rawStreamerPix && !Array.isArray(rawStreamerPix) && typeof rawStreamerPix === 'object' && 'has_pix' in rawStreamerPix
    ? rawStreamerPix
    : null;
  const fallbackStreamerPix: StreamerPixResponse | null = !fetchedStreamerPix && streamerPix && streamerPix.hasPix != null
    ? {
        has_pix: Boolean(streamerPix.hasPix),
        pix_masked: streamerPix.masked ?? null,
        pix_key_type: streamerPix.keyType ?? null,
        updated_at: null,
      }
    : null;
  const hasPix = destination?.kind === 'pix';
  const pixError = Boolean(showPix && destinationApi.error);
  const stripeError = Boolean(!readOnly && stripeApi.error);
  const termsRequired = !readOnly && Boolean(stripeApi.data?.streamer_terms_required);
  const stripeEnabled = !readOnly && !stripeError && !termsRequired && Boolean(stripeApi.data?.enabled && stripeApi.data?.status);
  const stripeStatus = stripeEnabled ? stripeApi.data!.status! : null;

  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
      if (recheckTimer.current !== null) window.clearTimeout(recheckTimer.current);
    };
  }, []);

  useEffect(() => {
    if (returned || renew) setOpenCard('stripe');
  }, [returned, renew]);

  useEffect(() => {
    if (!returned || syncHandled.current || readOnly || !stripeApi.data?.enabled) return;
    syncHandled.current = true;

    // Sem aviso repetido: só fala de novo se a conta ativar durante a espera.
    const recheck = (attempt: number) => {
      if (!alive.current || attempt >= RECHECK_DELAYS_MS.length) return;
      recheckTimer.current = window.setTimeout(() => {
        void post<StripeView>('/me/stripe-account/sync').then(
          async (synced) => {
            if (!alive.current) return;
            await stripeApi.reload();
            if (synced?.status !== 'active') return recheck(attempt + 1);
            const notice = stripeToastForSync('active');
            if (notice) toast(notice.kind, notice.text, 'stripe-sync');
          },
          () => { /* a leitura periódica do servidor cobre */ },
        );
      }, RECHECK_DELAYS_MS[attempt]);
    };

    void post<StripeView>('/me/stripe-account/sync?returned=true').then(
      async (synced) => {
        await stripeApi.reload();
        setSyncing(false);
        const notice = stripeToastForSync(synced?.status);
        if (notice) toast(notice.kind, notice.text, 'stripe-sync');
        if (synced?.status === 'restricted') recheck(0);
      },
      (err) => {
        setSyncing(false);
        const mapped = stripeToastForError(err, 'sync');
        toast(mapped.kind, mapped.text, 'stripe-sync');
      },
    );
  }, [returned, readOnly, stripeApi.data?.enabled, stripeApi.reload]);

  if (!showPix && !isStreamerOnly && stripeApi.error) {
    return <BlockError what="o cadastro de recebimento" error={stripeApi.error} onRetry={() => void stripeApi.reload()} />;
  }
  // Espera também o Stripe: sem isso o formulário do Pix aparece aberto e fecha em seguida.
  const stripePending = !readOnly && !stripeApi.data && !stripeApi.error;
  const streamerPixPending = isStreamerOnly && shouldFetchStreamerPix && streamerPixApi.loading && !fetchedStreamerPix && !streamerPixApi.error;
  const loading = stripePending || streamerPixPending || shouldShowPayoutSkeleton({
    showPix,
    destinationLoading: destinationApi.loading,
    destinationData: destinationApi.data,
    destinationError: destinationApi.error,
    stripeData: stripeApi.data,
    stripeError: stripeApi.error,
  });
  if (loading) {
    return (
      <div className={styles.layout}>
        <div role="status" aria-label="Carregando o cadastro de recebimento"><Skeleton h={showPix || isStreamerOnly ? 260 : 160} /></div>
      </div>
    );
  }

  const streamerPixState = showStreamerPix
    ? resolveStreamerPixState({
        loading: shouldFetchStreamerPix && streamerPixApi.loading,
        data: fetchedStreamerPix ?? (shouldFetchStreamerPix ? null : fallbackStreamerPix),
        error: shouldFetchStreamerPix ? streamerPixApi.error : null,
        archived: streamerArchived,
        termsPending: streamerTermsPending || termsRequired,
        emailVerified: me?.email_verified ?? true,
        mfaEnabled: Boolean(me?.mfa_enabled),
        mfaVerified: Boolean(me?.mfa_verified),
      })
    : null;

  const hasPixCard = showPix || isStreamerOnly;
  const stripeStepNumber = showPix && isDual ? 3 : hasPixCard ? 2 : 1;

  const summary = computePayoutSummary({
    showPix,
    destination,
    stripeEnabled,
    stripeStatus,
    pixError,
    stripeError,
  });

  const streamerSummary = isStreamerOnly && streamerPixState
    ? computeStreamerOnlySummary({
        pixState: streamerPixState,
        stripeEnabled,
        stripeStatus,
        stripeError,
      })
    : null;

  const sla = features?.owner_payout_sla_text || 'em até 2 dias úteis após o encerramento da sessão, por transferência Pix manual da equipe';
  const showPixForm = !pixError && (!hasPix || editingPix || !stripeEnabled || stripeStatus === 'active');
  const willCollapsePixForm = shouldToastPixSaved({ stripeEnabled, stripeStatus });
  const stripeCard = stripeError || stripeEnabled;
  const canToggle = stripeEnabled && stripeStatus !== 'active';
  const pixPill = pixError ? { tone: 'red', label: 'Indisponível' } : hasPix ? { tone: 'green', label: 'Cadastrada' } : { tone: 'amber', label: 'Não cadastrada' };
  const activeSummary = streamerSummary ?? summary;
  const showPayoutsMovedNotice = Boolean(showPix || profile);
  const showTermsBanner = termsRequired && (!isStreamerOnly || streamerPixState?.status !== 'terms_required');
  const showStreamerPixRequiredBanner = Boolean(
    !readOnly && stripeApi.data?.streamer_pix_required && !streamerPixState?.hasPix,
  );
  const handleStreamerPixUpdated = (next: StreamerPixResponse) => {
    streamerPixApi.setData(next);
    if (!readOnly) void stripeApi.reload();
  };

  return (
    <div className={styles.layout}>
      <Alert inline kind={activeSummary.kind}>
        <span>
          {activeSummary.text}
          {isStreamerOnly && streamerPixState?.status === 'terms_required' && (
            <> <Link className="link-purple" href="/streamer">Ler e aceitar os termos</Link></>
          )}
        </span>
      </Alert>
      {showTermsBanner && <Alert inline kind="warn"><span>Aceite os termos do streamer para cadastrar o recebimento. <Link className="link-purple" href="/streamer">Ler e aceitar os termos</Link></span></Alert>}
      {showStreamerPixRequiredBanner && (
        <Alert inline kind="warn">
          <span>
            {showStreamerPix
              ? 'Cadastre sua chave Pix abaixo para receber a comissão de streamer, mesmo pelo Stripe.'
              : 'Cadastre sua chave Pix para receber a comissão de streamer, mesmo pelo Stripe: informe a chave ao suporte.'}
          </span>
        </Alert>
      )}
      {stripeEnabled && showPix && <p>Para publicar, mantenha uma chave Pix válida. Quando a exigência Stripe estiver ativa, conclua também o cadastro Stripe; contas restritas impedem novas reservas.</p>}
      {stripeEnabled && isStreamerOnly && <p>Mantenha sua chave Pix em dia e conclua o cadastro Stripe quando disponível para receber seus repasses de cupons sem retenção.</p>}
      {syncing && stripeEnabled && (
        <p className={styles.returnNotice} role="status">
          <Loader2 className="spin" size={16} aria-hidden="true" />
          Cadastro enviado. Atualizando a situação...
        </p>
      )}

      {(hasPixCard || stripeCard) && (
        <div className={styles.cards}>
          {isStreamerOnly && streamerPixState && (
            <AccordionCard
              id="pix"
              mark={streamerPixState.hasPix ? <Check size={16} /> : '1'}
              done={streamerPixState.hasPix}
              title="Chave Pix"
              pill={streamerPixState.pill}
              open={openCard === 'pix'}
              onToggle={() => toggleCard('pix')}
            >
              <StreamerPixPanel
                pixState={streamerPixState}
                pixError={streamerPixApi.error}
                readOnly={readOnly}
                isDual={false}
                onAttention={() => setOpenCard('pix')}
                onReloadPix={streamerPixApi.reload}
                onPixUpdated={handleStreamerPixUpdated}
                onGoSupport={onGoSupport}
              />
            </AccordionCard>
          )}

          {showPix && (
            <AccordionCard id="pix" mark={hasPix ? <Check size={16} /> : '1'} done={hasPix} title="Chave Pix atual" pill={pixPill}
              open={openCard === 'pix'} onToggle={() => toggleCard('pix')}>

              <p className={`small ${styles.intro}`}>
                {!pixError && hasPix && destination
                  ? <span className={styles.pixMasked}>Atual: <b>Pix · {destination.masked}</b> (desde {dateTime(destination.updated_at)})</span>
                  : <span className="muted">Os repasses são feitos para a chave Pix cadastrada em seu nome.</span>}
                {isDual && <span className="muted"> Vale para o aluguel dos seus consoles.</span>}
              </p>

              <div className={styles.rules}>
                {destinationApi.error && (
                  <BlockError what="a chave Pix" error={destinationApi.error} onRetry={() => void destinationApi.reload()} />
                )}
                {!pixError && (
                  <div className={styles.box}>
                    <h3><Info size={16} aria-hidden="true" />Repasse por Pix</h3>
                    <ul className="owner-payout-rules" aria-label="Regra de repasse">
                      <li><b>Quando:</b> o repasse é realizado {sla}.</li>
                      <li><b>Como:</b> apenas por Pix. Sua parte de cada sessão é apurada conforme o percentual vigente registrado na data da venda.</li>
                      <li><b>O que trava:</b> só conta sessão concluída sem problemas. Sem chave Pix cadastrada em seu nome, os valores permanecem identificados e disponíveis para regularização, e o console não pode ser publicado (a chave é obrigatória).</li>
                    </ul>
                  </div>
                )}
              </div>

              <div className={styles.extra}>
                {stripeEnabled && (
                  <div className={styles.box}>
                    <h3><Info size={16} aria-hidden="true" />Chave Pix sempre obrigatória</h3>
                    <p>A conta Stripe é adicional e nunca substitui o Pix, mesmo depois de ativa. Sem chave Pix em seu nome, o console não pode ser publicado.</p>
                  </div>
                )}
              </div>

              {showPixForm && !pixError && (
                <fieldset disabled={readOnly} className="owner-readonly-fieldset">
                  <PayoutForm
                    suppressSuccessNotice={willCollapsePixForm}
                    onError={() => setOpenCard('pix')}
                    onSaved={() => {
                      setEditingPix(false);
                      if (willCollapsePixForm) toast('ok', 'Chave Pix salva.', 'pix-saved');
                      void destinationApi.reload();
                    }}
                  />
                </fieldset>
              )}

              <div className={styles.footer}>
                {!pixError && hasPix && canToggle && (
                  <div className={`${styles.actions} ${styles.actionsCentered}`}>
                    <button type="button" className="btn" aria-expanded={editingPix} onClick={() => setEditingPix((v) => !v)}>
                      {editingPix ? 'Fechar edição' : 'Alterar chave Pix'}
                    </button>
                  </div>
                )}
              </div>
            </AccordionCard>
          )}

          {showPix && isDual && streamerPixState && (
            <AccordionCard
              id="streamer-pix"
              mark={streamerPixState.hasPix ? <Check size={16} /> : '2'}
              done={streamerPixState.hasPix}
              title="Chave Pix de streamer"
              pill={streamerPixState.pill}
              open={openCard === 'streamer-pix'}
              onToggle={() => toggleCard('streamer-pix')}
            >
              <StreamerPixPanel
                pixState={streamerPixState}
                pixError={streamerPixApi.error}
                readOnly={readOnly}
                isDual
                onAttention={() => setOpenCard('streamer-pix')}
                onReloadPix={streamerPixApi.reload}
                onPixUpdated={handleStreamerPixUpdated}
                onGoSupport={onGoSupport}
              />
            </AccordionCard>
          )}

          {stripeError && (
            <AccordionCard id="stripe" mark={stripeStepNumber} done={false} open={openCard === 'stripe'} onToggle={() => toggleCard('stripe')}
              title={showPix ? 'Cadastro adicional de recebimento' : 'Conta Stripe de teste'} pill={{ tone: 'red', label: 'Indisponível' }}>
              <BlockError
                what={showPix ? 'o cadastro adicional de recebimento' : 'o cadastro no Stripe'}
                error={stripeApi.error}
                onRetry={() => void stripeApi.reload()}
              />
            </AccordionCard>
          )}

          {stripeEnabled && stripeStatus && (
            <StripeOnboardingStep
              status={stripeStatus}
              stepNumber={stripeStepNumber}
              onReload={stripeApi.reload}
              renew={renew}
              open={openCard === 'stripe'}
              onToggle={() => toggleCard('stripe')}
              onAttention={() => setOpenCard('stripe')}
            />
          )}
        </div>
      )}

      {showPayoutsMovedNotice && (
        <Alert inline kind="info">
          <span>
            Seus repasses ficam no fim do <b>Resumo</b>, na grade{' '}
            <b>{isDual ? 'Meus repasses' : isStreamerOnly ? 'Meus repasses dos cupons' : 'Meus repasses do aluguel'}</b>
            {isDual ? ' (uma grade para o aluguel e outra para os cupons).' : '.'}{' '}
            {onGoSummary && (
              <button type="button" className={styles.inlineAction} onClick={onGoSummary}>Ir para o Resumo</button>
            )}
          </span>
        </Alert>
      )}
    </div>
  );
}

export default PayoutSetup;
