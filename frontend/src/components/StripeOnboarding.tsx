'use client';
import {
  BadgeCheck,
  CalendarCheck,
  CalendarPlus,
  Check,
  ChevronDown,
  Clock,
  ExternalLink,
  Info,
  Landmark,
  Link2,
  Loader2,
  Mail,
  User,
} from 'lucide-react';
import Link from 'next/link';
import { useEffect, useRef, useState } from 'react';
import { BusyButton } from '@/components/busy/Busy';
import DigitCodeField from '@/components/DigitCodeField';
import { PayoutForm } from '@/components/owner/PayoutForm';
import SamePixDialog from '@/components/SamePixDialog';
import StreamerPixPanel, { PixDetailsBox, PixSecurityBox, type PixMetaRow } from '@/components/streamer/StreamerPixCard';
import { toast } from '@/components/Toaster';
import { Alert, BlockError, ModalShell, Skeleton } from '@/components/ui';
import { api as request, ApiError, post } from '@/lib/api';
import { useAuth } from '@/lib/auth';
import {
  buildStripeAccountDetailRows,
  computeDifferentDestinationsNotice,
  formatClosedOwnerPixSummary,
  formatClosedStreamerPixSummary,
  OWNER_PIX_CARD_TITLE,
  resolvePixComparison,
  shouldRenderSamePixDialog,
  STREAMER_PIX_CARD_TITLE,
  STRIPE_STATUS_LABEL,
  type StripeBankSummary,
  type StripeDetailIconId,
  USE_SAME_PIX_BUTTON_LABEL,
} from '@/lib/bankingConfig.mjs';
import { dateTime } from '@/lib/format';
import { useApi } from '@/lib/hooks';
import {
  computeStreamerOnlySummary,
  formatStreamerPixDate,
  resolveStreamerPixState,
  type StreamerPixResponse,
} from '@/lib/streamerPix.mjs';
import {
  computePayoutSummary,
  formatCountdown,
  openStripeRedirect,
  RESEND_COOLDOWN_SECONDS,
  shouldShowPayoutSkeleton,
  stripeToastForError,
  stripeToastForSync,
} from '@/lib/stripeOnboarding.mjs';
import { notifyStreamerAccessChanged } from '@/lib/useStreamerAccess';
import styles from './PayoutSetup.module.css';

export type StripeView = { enabled: boolean; status: 'pending' | 'restricted' | 'active' | null; streamer_terms_required?: boolean; streamer_pix_required?: boolean };
type Destination = { kind: 'pix' | 'bank'; masked: string; updated_at: string };

const STRIPE_PILL: Record<'pending' | 'restricted' | 'active', { tone: string; label: string }> = {
  pending: { tone: 'amber', label: STRIPE_STATUS_LABEL.pending },
  restricted: { tone: 'amber', label: STRIPE_STATUS_LABEL.restricted },
  active: { tone: 'green', label: STRIPE_STATUS_LABEL.active },
};

/**
 * Depois da volta do Stripe, a conferência dele pode demorar: relê nestes intervalos enquanto não ativa (45 s ao todo).
 * São 8 consultas, abaixo do limite do servidor (12 a cada 10 min), e sobram algumas para o botão manual.
 */
const VERIFY_DELAYS_MS = [3000, 3000, 4000, 5000, 7000, 10000, 13000];
/** Prazo total da confirmação, contado do início, mesmo que o Stripe ou a rede não respondam. */
const VERIFY_LIMIT_MS = 50_000;
const SYNC_TIMEOUT_MS = 12_000;

/** checking: consultando o Stripe; waiting: parou sem ativar; failed: parou sem conseguir consultar;
 *  limited: o servidor pediu para esperar. */
type Verification = 'checking' | 'waiting' | 'failed' | 'limited' | null;

/** Uma consulta da situação, com tempo limite próprio. */
function syncStripe(controller: AbortController, returned = false) {
  const timer = window.setTimeout(() => controller.abort(), SYNC_TIMEOUT_MS);
  return request<StripeView>(`/me/stripe-account/sync${returned ? '?returned=true' : ''}`,
    { method: 'POST', json: {}, signal: controller.signal }).finally(() => window.clearTimeout(timer));
}

/** Tira `?retorno=1` do endereço: recarregar a página não repete a confirmação. */
function clearReturnParam() {
  const url = new URL(window.location.href);
  if (!url.searchParams.has('retorno')) return;
  url.searchParams.delete('retorno');
  window.history.replaceState(null, '', url.pathname + url.search + url.hash);
}

function verificationText(verification: Verification, status: StripeView['status']) {
  if (verification === 'checking') return 'Confirmando seu cadastro no Stripe...';
  if (!verification || status === 'active') return '';
  if (verification === 'limited') {
    return 'Muitas consultas seguidas ao Stripe. Aguarde alguns minutos antes de atualizar a situação.';
  }
  if (verification === 'failed') {
    return 'Não foi possível confirmar agora. Pode levar alguns minutos; você pode sair desta tela ou atualizar a situação.';
  }
  return `Cadastro ainda ${status === 'restricted' ? 'em análise' : 'pendente'} no Stripe. Pode levar alguns minutos; você pode sair desta tela.`;
}

type StripeStepProps = {
  status: 'pending' | 'restricted' | 'active';
  stepNumber: number;
  onReload: () => Promise<unknown> | void;
  renew?: boolean;
  open: boolean;
  onToggle: () => void;
  /** Erro ou link manual que o usuário precisa ver: abre o cartão. */
  onAttention: () => void;
  verification?: Verification;
  refreshing?: boolean;
  onRefresh?: () => void;
  onBankLoaded?: (bank: StripeBankSummary | null) => void;
  /** Card 617: layout do portal do streamer (dados ao lado da situação e textos longos recolhidos). */
  streamer?: boolean;
};

/** Frase curta do painel de situação (card 617). */
const STRIPE_STATUS_HINT: Record<'pending' | 'restricted' | 'active', string> = {
  pending: 'Falta concluir o cadastro no Stripe de teste.',
  restricted: 'O Stripe ainda pede informações ou está conferindo.',
  active: 'Cadastro concluído no Stripe de teste.',
};

/** Passo 2 (ou passo único para streamer): cadastro adicional no Stripe de teste com código 8 dígitos estilo MFA. */
export function StripeOnboardingStep({ status, stepNumber, onReload, renew = false, open, onToggle, onAttention, verification = null, refreshing = false, onRefresh, onBankLoaded, streamer = false }: StripeStepProps) {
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

  // Enquanto confere, o selo anterior fica neutro e nenhuma ação de cadastro aparece.
  const checking = verification === 'checking';
  const done = !checking && status === 'active';
  const pill = checking ? { tone: '', label: 'Confirmando', busy: true } : STRIPE_PILL[status];

  const rules = (
    <>
      <ul aria-label="Regra de repasse pelo Stripe">
        <li><b>Quando:</b> automático, uma vez por semana, no dia e horário definidos pela Time de Fora. O prazo vigente após a aprovação vale para repasses pendentes, inclusive de vendas anteriores, e exige no mínimo 24 horas depois de a sessão terminar sem incidente.</li>
        <li><b>Como:</b> transferência para a sua conta Stripe. Sua parte de cada sessão segue o percentual vigente na data da venda; se a mesma pessoa for proprietário e streamer da venda, as duas partes vão juntas.</li>
        <li><b>O que trava:</b> com a conta Stripe incompleta ou restrita, os valores ficam retidos e identificados até regularizar. Venda estornada não é repassada.</li>
      </ul>
      <p>Modo de teste: nenhuma transferência de dinheiro real. Vale só para vendas pagas pelo Stripe de teste, que não entram no repasse por Pix.</p>
    </>
  );
  const requirements = (
    <ul>
      <li>CPF, dados bancários e selfie, informados diretamente no Stripe</li>
      <li>Validação em tempo real no ambiente de testes</li>
      <li>Seus dados estão seguros e não são salvos pela Time de Fora</li>
    </ul>
  );

  const refreshButton = !done && !checking && onRefresh && (verification || status === 'restricted') ? (
    <BusyButton type="button" className="btn" busy={refreshing} busyLabel="Atualizando..." disabled={refreshing} onClick={onRefresh}>
      Atualizar situação
    </BusyButton>
  ) : null;
  const completeButton = !done && !checking && !asking ? (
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
  ) : null;
  const actionRow = (children: React.ReactNode) => <div className={`${styles.actions} ${styles.actionsCentered}`}>{children}</div>;

  const footer = (
    <div className={styles.footer}>
      {streamer && !asking
        ? (refreshButton || completeButton) && actionRow(<>{refreshButton}{completeButton}</>)
        : refreshButton && actionRow(refreshButton)}

      {!done && !checking && asking && (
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

      {!streamer && completeButton && actionRow(completeButton)}

      {!done && !checking && asking && (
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

      {!done && !checking && blockedUrl && actionRow(
        <a href={blockedUrl} target="_blank" rel="noopener noreferrer" className="btn primary">
          <ExternalLink size={16} aria-hidden="true" />
          Continuar para o Stripe
        </a>,
      )}
    </div>
  );

  return (
    <AccordionCard id="stripe" mark={done ? <Check size={16} /> : stepNumber} done={done} title="Conta Stripe de teste"
      pill={pill}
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

      {streamer ? (
        <>
          {/* Com o código pedido ou o link manual, a situação ocupa a largura toda. */}
          <div className={styles.statusArea}>
            <div className={`${styles.split} ${asking || blockedUrl ? styles.splitStacked : ''}`}>
              {open && !checking && <AccountDetails key={status} onBankLoaded={onBankLoaded} streamer />}
              <div className={`${styles.box} ${styles.sideStatus}`}>
                <h3>Situação da conta <span className={`pill ${pill.tone}`}>{pill.label}</span></h3>
                {!checking && <p>{STRIPE_STATUS_HINT[status]}</p>}
                {footer}
              </div>
            </div>
          </div>
          <RulesAccordion title="Repasse pelo Stripe (modo teste)">{rules}</RulesAccordion>
          {!done && <RulesAccordion title="Requisitos do cadastro no Stripe">{requirements}</RulesAccordion>}
        </>
      ) : (
        <>
          {open && !checking && <AccountDetails key={status} onBankLoaded={onBankLoaded} />}

          <div className={styles.rules}>
            <div className={styles.box}>
              <h3><Info size={16} aria-hidden="true" />Repasse pelo Stripe (modo teste)</h3>
              {rules}
            </div>
          </div>

          <div className={styles.extra}>
            {!done && (
              <div className={styles.box}>
                <h3><Info size={16} aria-hidden="true" />Requisitos do cadastro no Stripe</h3>
                {requirements}
              </div>
            )}
          </div>

          {footer}
        </>
      )}
    </AccordionCard>
  );
}

/** Texto longo recolhido, em largura total (card 617). */
function RulesAccordion({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <details className={styles.acc}>
      <summary>
        <Info size={16} aria-hidden="true" />
        <span>{title}</span>
        <ChevronDown className={styles.accChevron} size={18} aria-hidden="true" />
      </summary>
      <div>{children}</div>
    </details>
  );
}

/** Cartão em acordeão. O conteúdo fica montado quando retraído, então nada digitado se perde. */
function AccordionCard({ id, mark, done, title, pill, closedSubtitle, open, onToggle, overlay, children }: {
  id: 'pix' | 'streamer-pix' | 'stripe' | 'extrato';
  mark: React.ReactNode;
  done: boolean;
  title: string;
  pill: { tone: string; label: string; busy?: boolean };
  closedSubtitle?: string | null;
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
          <span className={styles.headerText}>
            <span className={styles.titleRow}>
              <span id={`${id}-titulo`}>{title}</span>
              <span className={`pill ${pill.tone}`}>
                {pill.busy && <Loader2 className="spin" size={12} aria-hidden="true" />}
                {pill.label}
              </span>
            </span>
            {!open && closedSubtitle && (
              <span className={styles.closedMeta}>{closedSubtitle}</span>
            )}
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
  ownerTermsPending?: boolean;
  streamerPix?: { hasPix?: boolean | null; masked?: string | null; keyType?: string | null; sameAsOwnerPix?: boolean | null } | null;
  streamerTermsPending?: boolean;
  streamerArchived?: boolean;
  onGoSupport?: () => void;
  onGoSummary?: () => void;
};

/** Card 597: tela de recebimento usada nas Configurações de recebimento (proprietário e streamer) e em /recebimentos. */
export function PayoutSetup({
  showPix = false,
  readOnly = false,
  returned = false,
  renew = false,
  profile,
  ownerTermsPending = false,
  streamerPix = null,
  streamerTermsPending = false,
  streamerArchived = false,
  onGoSupport,
}: PayoutSetupProps) {
  const { me } = useAuth();
  const isStreamerOnly = profile === 'streamer' && !showPix;
  const isDual = profile === 'dual' && !readOnly;
  const showStreamerPix = isStreamerOnly || isDual;
  const shouldFetchStreamerPix = showStreamerPix && !readOnly && !streamerArchived && !streamerTermsPending && me?.email_verified !== false;
  const destinationApi = useApi<Destination | null>(showPix ? '/owner/payout-destination' : null);
  const streamerPixApi = useApi<StreamerPixResponse>(shouldFetchStreamerPix ? '/streamer/pix' : null);
  const stripeApi = useApi<StripeView>(readOnly ? null : '/me/stripe-account');
  const [editingPix, setEditingPix] = useState(false);
  const [samePixOpen, setSamePixOpen] = useState(false);
  const [stripeBank, setStripeBank] = useState<StripeBankSummary | null>(null);
  // Um cartão aberto por vez; começam retraídos, salvo na volta do Stripe.
  const [openCard, setOpenCard] = useState<'pix' | 'streamer-pix' | 'stripe' | 'extrato' | null>(returned || renew ? 'stripe' : null);
  const toggleCard = (card: 'pix' | 'streamer-pix' | 'stripe' | 'extrato') => setOpenCard((current) => (current === card ? null : card));
  const syncHandled = useRef(false);
  const [verification, setVerification] = useState<Verification>(returned ? 'checking' : null);
  const [refreshing, setRefreshing] = useState(false);
  const alive = useRef(true);
  const recheckTimer = useRef<number | null>(null);
  const deadlineTimer = useRef<number | null>(null);
  const inflight = useRef<AbortController | null>(null);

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
        same_as_owner_pix: streamerPix.sameAsOwnerPix ?? null,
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
      if (deadlineTimer.current !== null) window.clearTimeout(deadlineTimer.current);
      inflight.current?.abort();
    };
  }, []);

  useEffect(() => {
    if (returned || renew) setOpenCard('stripe');
  }, [returned, renew]);

  useEffect(() => {
    if (!returned || syncHandled.current || readOnly || !stripeApi.data?.enabled) return;
    syncHandled.current = true;

    let marked = false;   // o servidor já registrou que a pessoa voltou do Stripe
    let finished = false;
    let answered: StripeView['status'] = null;   // última situação que o Stripe devolveu
    // Sem aviso repetido: fala ao ativar ou uma única vez, quando para de consultar.
    const finish = (result: Verification, notice: { kind: 'ok' | 'error' | 'warn' | 'info'; text: string } | null) => {
      if (finished || !alive.current) return;
      finished = true;
      if (recheckTimer.current !== null) window.clearTimeout(recheckTimer.current);
      if (deadlineTimer.current !== null) window.clearTimeout(deadlineTimer.current);
      inflight.current?.abort();
      setVerification(result);
      if (notice) toast(notice.kind, notice.text, 'stripe-sync');
      clearReturnParam();
    };
    deadlineTimer.current = window.setTimeout(() => finish(answered ? 'waiting' : 'failed', answered
      ? stripeToastForSync(answered)
      : { kind: 'warn', text: 'O Stripe está demorando para responder. Atualize a situação em alguns minutos.' }), VERIFY_LIMIT_MS);

    const check = (attempt: number) => {
      if (finished || !alive.current) return;
      const next = (failure?: unknown) => {
        if (finished || !alive.current) return;
        const limited = (failure as ApiError | undefined)?.status === 429;
        if (attempt < VERIFY_DELAYS_MS.length && !limited) {
          recheckTimer.current = window.setTimeout(() => check(attempt + 1), VERIFY_DELAYS_MS[attempt]);
          return;
        }
        finish(limited ? 'limited' : failure ? 'failed' : 'waiting',
          failure ? stripeToastForError(failure, 'sync') : stripeToastForSync(answered));
      };
      const controller = new AbortController();
      inflight.current = controller;
      void syncStripe(controller, !marked).then(
        async (synced) => {
          if (finished) return;
          marked = true;
          answered = synced?.status ?? null;
          await stripeApi.reload();
          if (answered !== 'active') return next();
          finish(null, stripeToastForSync('active'));
        },
        (err) => next(err),
      );
    };
    check(0);
  }, [returned, readOnly, stripeApi.data?.enabled, stripeApi.reload]);

  async function refreshStripe() {
    setRefreshing(true);
    try {
      const synced = await syncStripe(new AbortController());
      await stripeApi.reload();
      setVerification(synced?.status === 'active' ? null : 'waiting');
      const notice = stripeToastForSync(synced?.status);
      if (notice) toast(notice.kind, notice.text, 'stripe-sync');
    } catch (err) {
      if ((err as ApiError | undefined)?.status === 429) setVerification('limited');
      const mapped = stripeToastForError(err, 'sync');
      toast(mapped.kind, mapped.text, 'stripe-sync');
    } finally {
      setRefreshing(false);
    }
  }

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
  // Região sempre montada no mesmo lugar, vazia até haver o que dizer: assim o leitor de tela anuncia o texto.
  const notice = !loading && stripeEnabled ? verificationText(verification, stripeStatus) : '';
  const announcer = (
    <div role="status" aria-live="polite" className={notice ? styles.returnNotice : 'sr-only'}>
      {notice && verification === 'checking' && <Loader2 className="spin" size={16} aria-hidden="true" />}
      {notice}
    </div>
  );
  if (loading) {
    return (
      <div className={styles.layout}>
        {announcer}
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

  const showPixForm = !readOnly && !pixError && (!hasPix || editingPix);
  // Após salvar a chave Pix do aluguel o formulário recolhe no padrão do card de cupons,
  // então o aviso de sucesso é sempre emitido pelo toast sem duplicação.
  const willCollapsePixForm = true;
  const stripeCard = stripeError || stripeEnabled;
  const pixPill = pixError ? { tone: 'red', label: 'Indisponível' } : hasPix ? { tone: 'green', label: 'Cadastrada' } : { tone: 'amber', label: 'Não cadastrada' };
  const activeSummary = streamerSummary ?? summary;
  const showTermsBanner = termsRequired && (!isStreamerOnly || streamerPixState?.status !== 'terms_required');
  const showStreamerPixRequiredBanner = Boolean(
    !readOnly && stripeApi.data?.streamer_pix_required && !streamerPixState?.hasPix,
  );
  // Cada cartão já mostra seu próprio status; oculta "Tudo pronto: chave Pix ativa ... e cadastro concluído no Stripe de teste"
  // e, no streamer puro, também a faixa do "Passo 1 concluído".
  const hideStepBanner = Boolean(
    isStreamerOnly && stripeEnabled && stripeStatus !== 'active' && streamerPixState?.status === 'ready' && streamerPixState.hasPix,
  );
  const hideAllReadyBanner = Boolean(
    stripeEnabled
    && stripeStatus === 'active'
    && !pixError
    && !stripeError
    && ((showPix && hasPix) || (isStreamerOnly && streamerPixState?.status === 'ready' && streamerPixState.hasPix)),
  );
  const hideSummaryBanner = hideStepBanner || hideAllReadyBanner;
  const ownerUpdatedDateLabel = hasPix ? formatStreamerPixDate(destination?.updated_at) : null;
  const ownerPixMetaRows: PixMetaRow[] = [
    {
      label: 'Chave',
      Icon: Landmark,
      value: hasPix && destination ? destination.masked : 'Ainda não cadastrada',
    },
    ...(hasPix && ownerUpdatedDateLabel
      ? [{ label: 'Última atualização', Icon: CalendarCheck, value: ownerUpdatedDateLabel }]
      : []),
    { label: 'Situação', Icon: BadgeCheck, value: 'Obrigatória para receber' },
  ];
  const handleStreamerPixUpdated = (next: StreamerPixResponse) => {
    streamerPixApi.setData(next);
    if (!readOnly) void stripeApi.reload();
  };

  const activeStreamerData = fetchedStreamerPix ?? (shouldFetchStreamerPix ? null : fallbackStreamerPix);
  const ownerPixMasked = hasPix ? (destination?.masked ?? null) : null;
  const streamerRawMasked = streamerPixState?.hasPix ? (activeStreamerData?.pix_masked ?? null) : null;
  const sameAsOwnerPix = isDual && hasPix && streamerPixState?.hasPix
    ? (activeStreamerData?.same_as_owner_pix ?? null)
    : null;
  const samePixKeys = isDual && hasPix && streamerPixState?.hasPix && resolvePixComparison(sameAsOwnerPix) === 'same';
  const ownerClosedSummary = !pixError ? formatClosedOwnerPixSummary(destination) : null;
  const streamerClosedSummary = streamerPixState
    ? formatClosedStreamerPixSummary({
        hasPix: streamerPixState.hasPix,
        maskedDisplay: streamerPixState.maskedDisplay,
        sameAsOwner: samePixKeys,
      })
    : null;
  const differentDestinationsNotice = computeDifferentDestinationsNotice({
    showPix,
    isDual,
    ownerPixMasked,
    streamerPixMasked: streamerRawMasked,
    sameAsOwnerPix,
    stripeEnabled,
    stripeStatus,
    stripeBank,
  });
  const canShowSamePixSection = Boolean(
    showPix && isDual && !readOnly && !pixError && streamerPixState?.status === 'ready',
  );
  const canUseSamePix = canShowSamePixSection && !ownerTermsPending;
  const keepSamePixDialogMounted = shouldRenderSamePixDialog({
    showPix,
    isDual,
    readOnly,
    samePixOpen,
    hasStreamerPixState: Boolean(streamerPixState),
  });

  const destinationsAlert = differentDestinationsNotice && (
    <Alert inline kind="info">
      <span>{differentDestinationsNotice}</span>
    </Alert>
  );

  return (
    <div className={`${styles.layout} ${isStreamerOnly ? styles.compact : ''}`}>
      {announcer}
      {/* Durante a confirmação o resumo ainda traria a situação antiga. */}
      {!(stripeEnabled && verification === 'checking') && !hideSummaryBanner && (
        <Alert inline kind={activeSummary.kind}>
          <span>
            {activeSummary.text}
            {isStreamerOnly && streamerPixState?.status === 'terms_required' && (
              <> <Link className="link-purple" href="/streamer">Ler e aceitar os termos</Link></>
            )}
          </span>
        </Alert>
      )}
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
      {stripeEnabled && isStreamerOnly && <p>Mantenha sua chave Pix em dia e conclua o cadastro Stripe quando disponível para receber seus repasses de cupons sem retenção.</p>}

      {canShowSamePixSection && ownerTermsPending && (
        <Alert inline kind="warn">
          <span>
            Aceite a versão vigente dos termos do proprietário para usar a mesma chave Pix no aluguel e nas comissões de cupons.{' '}
            <Link className="link-purple" href="/proprietario/termos">Ler e aceitar termos</Link>
          </span>
        </Alert>
      )}

      {canUseSamePix && (
        <div className={styles.actions}>
          <button type="button" className="btn" onClick={() => setSamePixOpen(true)}>
            <Link2 size={16} aria-hidden="true" />
            {USE_SAME_PIX_BUTTON_LABEL}
          </button>
        </div>
      )}


      {(hasPixCard || stripeCard) && (
        <div className={styles.cards}>
          {isStreamerOnly && streamerPixState && (
            <AccordionCard
              id="pix"
              mark={streamerPixState.hasPix ? <Check size={16} /> : '1'}
              done={streamerPixState.hasPix}
              title={STREAMER_PIX_CARD_TITLE}
              pill={streamerPixState.pill}
              closedSubtitle={streamerClosedSummary}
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
            <AccordionCard
              id="pix"
              mark={hasPix ? <Check size={16} /> : '1'}
              done={hasPix}
              title={OWNER_PIX_CARD_TITLE}
              pill={pixPill}
              closedSubtitle={ownerClosedSummary}
              open={openCard === 'pix'}
              onToggle={() => toggleCard('pix')}
            >
              {destinationApi.error ? (
                <BlockError what="a chave Pix" error={destinationApi.error} onRetry={() => void destinationApi.reload()} />
              ) : (
                <>
                  <p className={`small muted ${styles.intro}`}>
                    {isDual
                      ? 'Chave Pix usada exclusivamente para o aluguel dos seus consoles (separada da chave Pix das comissões de cupons).'
                      : 'Os repasses do aluguel dos seus consoles são feitos para a chave Pix cadastrada abaixo.'}
                  </p>

                  <PixDetailsBox rows={ownerPixMetaRows} />

                  <PixSecurityBox />

                  <div className={styles.rules}>
                    <div className={styles.box}>
                      <h3><Info size={16} aria-hidden="true" />Repasse por Pix</h3>
                      <ul className="owner-payout-rules" aria-label="Regra de repasse">
                        <li><b>Quando:</b> o prazo vigente após a aprovação vale para repasses pendentes, inclusive de vendas anteriores; a sessão deve ter terminado sem incidente há pelo menos 24 horas.</li>
                        <li><b>Como:</b> apenas por Pix. Sua parte de cada sessão é apurada conforme o percentual vigente registrado na data da venda.</li>
                        <li><b>O que trava:</b> só conta sessão concluída sem problemas. Sem chave Pix cadastrada em seu nome, os valores permanecem identificados e disponíveis para regularização, e o console não pode ser publicado (a chave é obrigatória).</li>
                      </ul>
                    </div>
                  </div>

                  {stripeEnabled && (
                    <div className={styles.extra}>
                      <div className={styles.box}>
                        <h3><Info size={16} aria-hidden="true" />Chave Pix sempre obrigatória</h3>
                        <p>A conta Stripe é adicional e nunca substitui o Pix, mesmo depois de ativa. Sem chave Pix em seu nome, o console não pode ser publicado.</p>
                      </div>
                    </div>
                  )}

                  {showPixForm && (
                    <fieldset disabled={readOnly} className="owner-readonly-fieldset">
                      <PayoutForm
                        actionsClassName={styles.actions}
                        suppressSuccessNotice={willCollapsePixForm}
                        onCancel={hasPix ? () => setEditingPix(false) : undefined}
                        onError={() => setOpenCard('pix')}
                        onSaved={() => {
                          setEditingPix(false);
                          if (willCollapsePixForm) toast('ok', 'Chave Pix salva.', 'pix-saved');
                          void destinationApi.reload();
                          if (shouldFetchStreamerPix) void streamerPixApi.reload();
                          if (isDual) notifyStreamerAccessChanged();
                        }}
                      />
                    </fieldset>
                  )}

                  {!readOnly && hasPix && !editingPix && (
                    <div className={styles.actions}>
                      <button type="button" className="btn" onClick={() => setEditingPix(true)}>
                        Alterar chave Pix
                      </button>
                    </div>
                  )}
                </>
              )}
            </AccordionCard>
          )}

          {showPix && isDual && streamerPixState && (
            <AccordionCard
              id="streamer-pix"
              mark={streamerPixState.hasPix ? <Check size={16} /> : '2'}
              done={streamerPixState.hasPix}
              title={STREAMER_PIX_CARD_TITLE}
              pill={streamerPixState.pill}
              closedSubtitle={streamerClosedSummary}
              open={openCard === 'streamer-pix'}
              onToggle={() => toggleCard('streamer-pix')}
            >
              <StreamerPixPanel
                pixState={streamerPixState}
                pixError={streamerPixApi.error}
                readOnly={readOnly}
                isDual
                sameAsOwner={samePixKeys}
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
              verification={verification}
              refreshing={refreshing}
              onRefresh={() => void refreshStripe()}
              onBankLoaded={setStripeBank}
              streamer={isStreamerOnly}
            />
          )}
          {stripeEnabled && (
            <AccordionCard id="extrato" mark="R$" done={false} title="Extrato Stripe de teste"
              pill={{ tone: 'amber', label: 'Teste' }} open={openCard === 'extrato'} onToggle={() => toggleCard('extrato')}>
              {openCard === 'extrato' && <StripeStatement />}
            </AccordionCard>
          )}
        </div>
      )}

      {destinationsAlert}

      {keepSamePixDialogMounted && streamerPixState && (
        <SamePixDialog
          mfaState={streamerPixState.mfaState}
          ownerTermsPending={ownerTermsPending}
          onClose={() => setSamePixOpen(false)}
          onOwnerSaved={destinationApi.reload}
          onStreamerSaved={handleStreamerPixUpdated}
          onReloadStreamer={streamerPixApi.reload}
        />
      )}
    </div>
  );
}

const STRIPE_DETAIL_ICONS: Record<StripeDetailIconId, React.ComponentType<{ size?: number; className?: string; 'aria-hidden'?: boolean | 'true' | 'false' }>> = {
  user: User,
  mail: Mail,
  status: BadgeCheck,
  created: CalendarPlus,
  activated: CalendarCheck,
  bank: Landmark,
  next_payout: Clock,
};

type AccountData = {
  has_account: boolean;
  status: 'pending' | 'restricted' | 'active';
  name: string | null;
  email: string | null;
  created_at: string | null;
  bank: { name: string | null; last4: string } | null;
  activated_at: string | null;
  next_payout_at: string;
  stripe_failed: boolean;
};

/** O que foi cadastrado no Stripe, já mascarado pelo servidor. Só o titular recebe. */
function AccountDetails({ onBankLoaded, streamer = false }: { onBankLoaded?: (bank: StripeBankSummary | null) => void; streamer?: boolean }) {
  const api = useApi<AccountData>('/me/stripe-account/details');
  useEffect(() => {
    if (!api.data || !onBankLoaded) return;
    onBankLoaded(api.data.has_account ? api.data.bank : null);
  }, [api.data, onBankLoaded]);
  // Sem permissão (equipe sem Financeiro) ou fora do teste: não mostra nada.
  if (api.error && (api.error.status === 403 || api.error.status === 404)) return null;
  if (api.error) return <BlockError what="os dados do cadastro" error={api.error} onRetry={() => void api.reload()} />;
  const data = api.data;
  if (!data) return <p role="status">Carregando dados do cadastro...</p>;
  if (!data.has_account) {
    if (!streamer) return null;
    return (
      <div className={styles.box}>
        <h3><Info size={16} aria-hidden="true" />Dados do cadastro no Stripe</h3>
        <p>Ainda não há cadastro no Stripe. Seus dados aparecem aqui depois.</p>
      </div>
    );
  }
  const rows = buildStripeAccountDetailRows(data, dateTime);
  return (
    <div className={`${styles.box} ${styles.details} ${streamer ? styles.detailsWide : ''}`}>
      <h3><Info size={16} aria-hidden="true" />Dados do cadastro no Stripe</h3>
      <dl aria-label="Dados do cadastro no Stripe">
        {rows.map((row) => {
          const Icon = STRIPE_DETAIL_ICONS[row.icon];
          return (
            <div key={row.id} className={styles.detailRow}>
              <dt className={styles.detailTerm}>
                <Icon size={15} className={styles.detailIcon} aria-hidden="true" />
                <span>{row.label}</span>
              </dt>
              <dd className={styles.detailValue}>
                {streamer && row.id === 'status' ? <span className={`pill ${STRIPE_PILL[data.status]?.tone ?? ''}`}>{row.value}</span> : row.value}
              </dd>
            </div>
          );
        })}
      </dl>
      {data.stripe_failed && <p role="status">O Stripe não respondeu agora; alguns dados podem estar faltando.</p>}
    </div>
  );
}

type Statement = {
  batches: {
    slot: string; calculated: boolean; sent_cents: number; offset_cents: number; held_cents: number;
    sales_count: number; reasons: string[];
  }[];
  last_batch_slot: string | null;
  transfers: {
    created_at: string; sold_at: string | null; slot: string | null; batch_open: boolean;
    amount_cents: number; offset_cents: number;
  }[];
  recoveries: { created_at: string; status: 'debt' | 'sending' | 'reversed'; amount_cents: number; open_cents: number }[];
  truncated: { batches: boolean; transfers: boolean; recoveries: boolean };
};

const statementMoney = (cents: number) => new Intl.NumberFormat('pt-BR', { style: 'currency', currency: 'BRL' }).format(cents / 100);

const recoveryText = (r: Statement['recoveries'][number]) => {
  const value = statementMoney(r.amount_cents);
  if (r.status === 'sending') return `Devolução em andamento de ${value}`;
  if (r.status === 'reversed') return `Devolvido à Time de Fora: ${value}`;
  return r.open_cents > 0
    ? `Dívida de ${value}; falta abater ${statementMoney(r.open_cents)}`
    : `Dívida de ${value}, já quitada`;
};

function StripeStatement() {
  const api = useApi<Statement>('/me/stripe-statement');
  // Recusa definitiva: "tentar de novo" nunca funcionaria.
  if (api.error?.status === 403) return <p>Disponível só para o Financeiro.</p>;
  if (api.error?.status === 404) return <p>O extrato não está disponível para esta conta.</p>;
  if (api.error) return <BlockError what="o extrato" error={api.error} onRetry={() => void api.reload()} />;
  if (!api.data) return <p role="status">Carregando extrato...</p>;
  const { batches, last_batch_slot: lastSlot, transfers, recoveries, truncated } = api.data;
  const cut = (on: boolean | undefined, count: number, what: string) =>
    on && <p className="small muted">Mostrando {what}: {count} registros mais recentes.</p>;
  const lastIsEmpty = lastSlot && batches[0]?.slot !== lastSlot;
  return (
    <div className={styles.statement}>
      <p>Valores de teste, só seus. Um valor retido pode aparecer de novo no lote seguinte até ser enviado, então não some os retidos.</p>

      <h3>Repasses semanais</h3>
      {!lastSlot && <p>Ainda não houve repasse semanal. O primeiro aparece aqui depois de fechado.</p>}
      {lastIsEmpty && <p>No último repasse semanal ({dateTime(lastSlot)}) não houve valores seus.</p>}
      {batches.length > 0 && (
        <ul className={styles.statementList}>
          {batches.map((b) => (
            <li key={b.slot}>
              <strong>{dateTime(b.slot)}</strong>
              <p>Enviado: {statementMoney(b.sent_cents)} · Abatido de dívida: {statementMoney(b.offset_cents)} · Retido: {statementMoney(b.held_cents)} · Vendas enviadas: {b.sales_count}</p>
              {b.calculated && <p className="small muted">Repasse sem resumo guardado: valores calculados agora. O retido mostra só o que continua retido.</p>}
              {b.reasons.length > 0 && <ul aria-label="Motivos">{b.reasons.map((reason) => <li key={reason}>{reason}</li>)}</ul>}
            </li>
          ))}
        </ul>
      )}

      {cut(truncated?.batches, batches.length, 'os repasses')}

      <h3>Suas vendas enviadas</h3>
      <p className="small muted">Detalham os repasses acima; não some de novo. As marcadas como fora do repasse semanal não entram neles.</p>
      {transfers.length === 0 ? <p>Nenhuma transferência registrada.</p> : (
        <ul className={styles.statementList}>
          {transfers.map((t, i) => (
            <li key={i}>
              {t.sold_at ? `Venda de ${dateTime(t.sold_at)}` : 'Venda'}: enviado {statementMoney(t.amount_cents)}
              {t.offset_cents > 0 && `, abatido de dívida ${statementMoney(t.offset_cents)}`}
              {!t.slot ? ' (fora do repasse semanal)'
                : t.batch_open ? ' (repasse em andamento)' : ` (repasse de ${dateTime(t.slot)})`}
            </li>
          ))}
        </ul>
      )}

      {cut(truncated?.transfers, transfers.length, 'as vendas enviadas')}

      <h3>Devoluções e dívidas</h3>
      {recoveries.length === 0 ? <p>Nenhuma devolução ou dívida.</p> : (
        <ul className={styles.statementList}>
          {recoveries.map((r, i) => <li key={i}>{dateTime(r.created_at)}: {recoveryText(r)}.</li>)}
        </ul>
      )}
      {cut(truncated?.recoveries, recoveries.length, 'as devoluções e dívidas')}
    </div>
  );
}

export default PayoutSetup;
