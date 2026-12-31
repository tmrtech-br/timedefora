'use client';
import Link from 'next/link';
import NotFoundView from '@/components/NotFoundView';
import QueueModalButton from '@/components/QueueModalButton';
import DateFilter from '@/components/DateFilter';
import { useParams, useRouter } from 'next/navigation';
import { useEffect, useState } from 'react';
import { AlertTriangle, CalendarCheck2, CalendarClock, Clock3, Gamepad2, Globe2, Heart, ListOrdered, UserRound } from 'lucide-react';
import PolicyConsent from '@/components/PolicyConsent';
import Stars from '@/components/Stars';
import type { PublicStreamChannel } from '@/components/PublicStream';
import PublicStreamCard from '@/components/PublicStreamCard';
import NowAvailability, { type NowStatus } from '@/components/NowAvailability';
import { Alert, Field, Skeleton, Switch } from '@/components/ui';
import { toast } from '@/components/Toaster';
import { BusyButton, BusyOverlay } from '@/components/busy/Busy';
import { ApiError, del, get, post, put, safeErrorMessage } from '@/lib/api';
import { SESSION_TIMEOUT_MS, useAuth } from '@/lib/auth';
import { useApi, useServerClock } from '@/lib/hooks';
import { dateTime, moneyWithCents, time } from '@/lib/format';
import type { GameCard as G, QueueItem, Reservation } from '@/lib/types';
import { useFeatures } from '@/lib/features';
import { MINIMUM_BOOKING_MINUTES, MINIMUM_DURATION_MESSAGE, validBookingMinutes } from '@/lib/bookingDuration.mjs';
import { getGamePreview } from '@/lib/gamePreview';
import styles from './game-detail.module.css';

type ConsoleAvail = { console_id: string; console_name: string; owner_label?: string | null; messages: string[]; queue_size: number; playing_now: string | null;
  current_window: { starts_at: string; ends_at: string; remaining_minutes: number } | null; next_window: { starts_at: string } | null;
  scheduled_windows?: { starts_at: string; ends_at: string }[];
  last_free_minutes?: number; queue_max_minutes?: number; packages: { minutes: number; price_cents: number; fits: boolean; estimated_start_at: string | null; estimated_end_at: string | null }[];
  queue: QueueItem[]; now_status?: NowStatus };
type Detail = G & { rate_cents_per_minute: number; description: string; age_rating: string | null; requirements: string; min_minutes: number; max_minutes: number;
  packages: { minutes: number; price_cents: number; promotion: boolean }[]; availability: { server_time: string; notice: string; consoles: ConsoleAvail[] };
  public_stream: PublicStreamChannel;
  is_favorite: boolean; commercially_licensed: boolean; cancellation_policy: { title: string; body: string; version: string } | null; cancellation_accepted?: boolean };
type Quote = { available: boolean; error?: boolean; message?: string; console_name?: string; starts_at?: string; ends_at?: string; price_cents?: number; estimate_notice?: string; timezone?: string };

/** Componente à parte: o estado do botão não pertence à página. */
function SessionError({ error, retry }: { error: ApiError | null; retry: () => Promise<void> }) {
  const [busy, setBusy] = useState(false);
  return <div className="stack" style={{ justifyItems: 'start', alignItems: 'flex-start' }}>
    <Alert kind="error" inline>{safeErrorMessage(error, 'Não foi possível verificar sua sessão. Tente novamente.')}</Alert>
    <BusyButton className="btn" busy={busy} busyLabel="Verificando…" disabled={busy}
      onClick={async () => {
        setBusy(true);
        // A checagem não é abortada: sem este limite, um servidor mudo deixaria o botão preso.
        await Promise.race([retry(), new Promise((resolve) => setTimeout(resolve, SESSION_TIMEOUT_MS))]);
        setBusy(false);
      }}>Tentar novamente</BusyButton>
  </div>;
}

export default function GamePage() {
  const { slug } = useParams<{ slug: string }>();
  const router = useRouter();
  const { me, loading: authLoading, sessionStatus, sessionError, refresh: refreshAuth } = useAuth();
  const [queueDate, setQueueDate] = useState('');
  // Visitante usa a URL que a CDN pode guardar; quem tem conta usa a outra, que nunca é guardada.
  // Card 594: com a sessão em erro (diferente de 401) não se sabe quem é, então não busca como visitante.
  const sessionUnknown = !me && sessionStatus === 'error';
  const { data: g, error, reload } = useApi<Detail>(
    authLoading || sessionUnknown ? null : queueDate ? `/catalog/games/${slug}?date=${queueDate}` : `/catalog/games/${slug}${me ? '' : '?part=public'}`,
    10000
  );
  const [preview, setPreview] = useState<G>();
  useEffect(() => { setPreview(getGamePreview(slug)); }, [slug]);
  const [chosenMinutes, setMinutes] = useState<string | null>(null);   // null = ainda não escolheu
  const [selectedMode, setMode] = useState<'queue' | 'scheduled' | null>(null);
  const [startDate, setStartDate] = useState('');
  const [endDate, setEndDate] = useState('');
  const [startTime, setStartTime] = useState('');
  const [endTime, setEndTime] = useState('');
  const startLocal = startDate && startTime ? `${startDate}T${startTime}` : '';
  const endLocal = endDate && endTime ? `${endDate}T${endTime}` : '';
  const [coupon, setCoupon] = useState('');
  const features = useFeatures();
  const queueEnabled = features?.queue_mode_enabled !== false;
  const scheduledEnabled = features?.scheduled_mode_enabled !== false;
  const mode = (selectedMode === 'queue' && queueEnabled) || (selectedMode === 'scheduled' && scheduledEnabled)
    ? selectedMode : queueEnabled ? 'queue' : scheduledEnabled ? 'scheduled' : null;
  const [showPolicy, setShowPolicy] = useState(false);
  const [quoteResult, setQuote] = useState<{ key: string; value: Quote } | null>(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState('');
  const [fav, setFav] = useState(false);
  const [favBusy, setFavBusy] = useState(false);
  const [failedArt, setFailedArt] = useState<string[]>([]);
  const [confirmAdult, setConfirmAdult] = useState(false);
  const [reserving, setReserving] = useState<'queue' | 'scheduled' | null>(null);
  const [fullText, setFullText] = useState(false);
  // Horário clicado: o fim entra na hora e é encurtado se o servidor disser que o tempo livre é menor.
  const [pending, setPending] = useState<{ start: string; length: number } | null>(null);
  useEffect(() => { if (g) setFav(g.is_favorite); }, [g]);
  const now = useServerClock(g?.availability.server_time);
  const currentMinute = Math.ceil(now() / 60000) * 60000;
  const localInput = (timestamp: number) => new Date(timestamp - 3 * 3600000).toISOString().slice(0, 16);
  const todayDate = g?.availability.server_time ? localInput(Date.parse(g.availability.server_time)).slice(0, 10) : '';
  const todayStart = todayDate ? Date.parse(todayDate + 'T00:00:00-03:00') : 0;
  const todayEnd = todayStart ? todayStart + 86400000 : 0;
  const windows = (todayEnd ? g?.availability.consoles.flatMap((console) => (console.scheduled_windows ?? []).map((window) => ({
    start: Math.max(currentMinute, todayStart, Date.parse(window.starts_at)),
    end: Math.min(todayEnd, Date.parse(window.ends_at)),
  }))).filter(({ start, end }) => end - start >= MINIMUM_BOOKING_MINUTES * 60000) : []) ?? [];
  const startAt = startLocal ? Date.parse(startLocal + ':00-03:00') : NaN;
  const assignmentEnd = startDate === todayDate ? windows.reduce((limit, window) => startAt >= window.start && startAt + MINIMUM_BOOKING_MINUTES * 60000 <= window.end
    ? Math.max(limit, window.end) : limit, 0) : 0;
  const startParameter = startLocal + ':00-03:00';
  const limitQuery = new URLSearchParams({ mode: 'scheduled', minutes: '10', start_at: startParameter, duration_limit: 'true' });
  const limit = useApi<{ start_at?: string; max_minutes?: number; message?: string }>(
    mode === 'scheduled' && assignmentEnd ? `/catalog/games/${slug}/quote?${limitQuery}` : null, 10000);
  // Sem `start_at` o servidor respondeu só com o motivo (ex.: vendas pausadas): também é uma resposta.
  const limitReady = Boolean(limit.data) && (!limit.data!.start_at || limit.data!.start_at === startParameter);
  const latestEnd = assignmentEnd && limitReady && limit.data!.max_minutes
    ? Math.min(assignmentEnd, todayEnd, startAt + limit.data!.max_minutes * 60000) : 0;
  const effectiveLatestEnd = latestEnd ? Math.min(latestEnd, todayEnd - 60000) : 0;
  const startWindows = startDate === todayDate ? windows.filter(({ start, end }) => localInput(start).slice(0, 10) <= startDate
    && localInput(Math.min(end, todayEnd - 60000) - MINIMUM_BOOKING_MINUTES * 60000).slice(0, 10) >= startDate) : [];
  const firstTime = startWindows.map(({ start }) => localInput(start)).sort()[0];
  const lastTime = startWindows.map(({ end }) => localInput(Math.min(end, todayEnd - 60000) - MINIMUM_BOOKING_MINUTES * 60000)).sort().at(-1);
  const earliestEndInput = effectiveLatestEnd && startAt + MINIMUM_BOOKING_MINUTES * 60000 <= effectiveLatestEnd ? localInput(startAt + MINIMUM_BOOKING_MINUTES * 60000) : '';
  const latestEndInput = effectiveLatestEnd ? localInput(effectiveLatestEnd) : '';
  const scheduledMinutes = startLocal && endLocal
    ? (Date.parse(endLocal + ':00-03:00') - Date.parse(startLocal + ':00-03:00')) / 60000 : 0;
  const scheduledInRange = validBookingMinutes(scheduledMinutes) && Boolean(earliestEndInput)
    && endDate === todayDate && endLocal >= earliestEndInput && endLocal <= latestEndInput;
  // Sem tarifa por minuto da plataforma, o servidor só reserva as durações ofertadas (mesma regra do modo por minutos).
  const offered = g?.rate_cents_per_minute ? [] : (g?.packages ?? []).map((p) => p.minutes);
  const scheduledValid = scheduledInRange && (!offered.length || offered.includes(scheduledMinutes));
  // Cabe o tempo pedido ou o maior que couber no intervalo livre (duração ofertada; com tarifa por minuto, de 5 em 5).
  const free = pending?.start === startLocal && effectiveLatestEnd ? Math.floor((effectiveLatestEnd - startAt) / 60000) : 0;
  const fitting = !free ? 0 : offered.length ? offered.filter((value) => value <= Math.min(pending!.length, free)).at(-1) ?? 0
    : pending!.length <= free ? pending!.length : Math.floor(free / 5) * 5;
  if (fitting >= MINIMUM_BOOKING_MINUTES) {
    const end = localInput(startAt + fitting * 60000);
    setEndDate(end.slice(0, 10)); setEndTime(end.slice(11)); setPending(null);
  } else if (free && endTime) { setEndDate(''); setEndTime(''); }
  const clock = (timestamp: number) => timestamp === todayEnd ? '23:59' : localInput(timestamp).slice(11);
  // Períodos em que o console pode ser alugado hoje.
  const rentable = [...windows].sort((a, b) => a.start - b.start).reduce<{ start: number; end: number }[]>((all, window) => {
    const last = all.at(-1);
    if (last && window.start <= last.end) last.end = Math.max(last.end, window.end); else all.push({ ...window });
    return all;
  }, []).map(({ start, end }) => `das ${clock(start)} às ${clock(end)}`).join(' e ');
  const nextSlot = (g?.availability.consoles.flatMap((c) => c.now_status?.slots ?? []) ?? [])
    .filter((slot) => Date.parse(slot) >= currentMinute).sort((a, b) => Date.parse(a) - Date.parse(b))[0];
  const knowsSlots = Boolean(g?.availability.consoles.length && g.availability.consoles.every((c) => c.now_status));
  function durationProblem() {
    if (scheduledMinutes < MINIMUM_BOOKING_MINUTES) return MINIMUM_DURATION_MESSAGE;
    if (!scheduledInRange) return `Escolha um fim após o início e até ${dateTime(new Date(effectiveLatestEnd).toISOString())}.`;
    const fits = offered.filter((value) => startAt + value * 60000 <= effectiveLatestEnd);
    const lower = fits.filter((value) => value < scheduledMinutes).at(-1);
    const upper = fits.find((value) => value > scheduledMinutes);
    const times = [lower, upper].flatMap((value) => value ? [clock(startAt + value * 60000)] : []).join(' ou ');
    if (!times) return 'Não há duração disponível a partir desse início: escolha outro horário.';
    if (scheduledMinutes > Math.max(...offered)) return `A duração máxima é ${Math.max(...offered)} minutos: termine até ${times}.`;
    const steps = [lower, upper].every((value) => !value || value % 5 === 0) && scheduledMinutes % 5 !== 0;
    return `${steps ? 'A duração precisa ser de 5 em 5 minutos' : 'Duração indisponível'}: termine às ${times}.`;
  }
  const activeQueueDate = queueDate || todayDate;
  const maximum = Math.max(0, ...(g?.availability.consoles.map((c) => c.queue_max_minutes || 0) ?? []));
  const packageMinutes = [...new Set(g?.availability.consoles.flatMap((c) => c.packages.filter((p) => p.fits && validBookingMinutes(p.minutes)).map((p) => p.minutes)) ?? [])].sort((a, b) => a - b);
  const hasQueueMax = Boolean(g?.availability.consoles.some((c) => c.queue_max_minutes !== undefined));
  const byMinute = Boolean(g?.rate_cents_per_minute && hasQueueMax);
  // Card 509: sem tarifa por minuto da plataforma (console de proprietário ou pacotes), o servidor só
  // aceita as durações ofertadas; o campo é o mesmo, limitado a elas.
  const allowedMinutes = (value: number) => validBookingMinutes(value)
    && (byMinute ? value <= maximum : packageMinutes.includes(value));
  // O campo abre com 10 (protótipo do dono) quando 10 pode ser reservado.
  const minutes = chosenMinutes ?? (allowedMinutes(10) ? '10' : '');
  const enteredMinutes = Number(minutes);
  const queueMinutesValid = allowedMinutes(enteredMinutes);
  const lowestMinutes = byMinute ? MINIMUM_BOOKING_MINUTES : packageMinutes[0] ?? MINIMUM_BOOKING_MINUTES;
  const highestMinutes = byMinute ? maximum : packageMinutes.at(-1) ?? 0;
  // Faixas seguidas de 5 em 5 (uma por proprietário); o mínimo ou o máximo de um deles pode ser um valor fora do passo.
  const ranges = byMinute ? [] : packageMinutes.reduce<number[][]>((all, value) => {
    const last = all.at(-1);
    if (last && value - last.at(-1)! <= 5) last.push(value); else all.push([value]);
    return all;
  }, []);
  const offStep = byMinute ? [] : packageMinutes.filter((value) => value % 5 !== 0);
  const inSteps = ranges.length > 0 && offStep.length <= 3 && ranges.every((range) => range.filter((value) => value % 5 === 0).length >= 2);
  const span = ranges.map((range) => `de ${range[0]} a ${range.at(-1)!.toLocaleString('pt-BR')}`).join(' ou ');
  const minutesHint = !highestMinutes ? '0 minutos disponíveis neste dia.'
    : byMinute ? `De ${lowestMinutes} a ${highestMinutes.toLocaleString('pt-BR')} minutos.`
      : inSteps ? `${span.replace('de', 'De')} minutos${offStep.length ? `: ${offStep.join(', ')} ou de 5 em 5` : ', de 5 em 5'}.`
        : `Disponíveis: ${packageMinutes.join(', ')} minutos.`;
  // As setas partem do primeiro múltiplo de 5, para não somar 5 a um mínimo como 12.
  const stepBase = inSteps ? packageMinutes.find((value) => value % 5 === 0)! : lowestMinutes;
  const minutesError = enteredMinutes < MINIMUM_BOOKING_MINUTES ? MINIMUM_DURATION_MESSAGE
    : byMinute || !highestMinutes ? 'Informe uma quantidade inteira de minutos disponível.' : `Valor indisponível. ${minutesHint}`;
  const selectedMinutes = mode === 'queue' ? (queueMinutesValid ? enteredMinutes : 0) : mode === 'scheduled' && scheduledValid ? scheduledMinutes : 0;
  const quoteKey = mode && Number.isSafeInteger(selectedMinutes) && selectedMinutes > 0
    ? new URLSearchParams({
        minutes: String(selectedMinutes),
        mode,
        ...(mode === 'scheduled' ? { start_at: startLocal + ':00-03:00' } : {}),
        ...(mode === 'queue' && queueDate ? { date: queueDate } : {}),
      }).toString()
    : '';
  useEffect(() => {
    if (!quoteKey) return;
    const controller = new AbortController();
    const failed = () => setQuote({ key: quoteKey, value: { available: false, error: true, message: 'Não foi possível consultar o próximo horário disponível. Tente novamente.' } });
    let deadline = 0;
    const timer = window.setTimeout(() => {
      // Sem resposta, a tela não pode ficar em "consultando".
      deadline = window.setTimeout(() => { controller.abort(); failed(); }, 15000);
      get<Quote>(`/catalog/games/${slug}/quote?${quoteKey}`, { signal: controller.signal }).then((value) => {
        window.clearTimeout(deadline);
        if (!controller.signal.aborted) setQuote({ key: quoteKey, value });
      }).catch((e) => {
        if (controller.signal.aborted || (e instanceof DOMException && e.name === 'AbortError')) return;
        window.clearTimeout(deadline);
        failed();
      });
    }, 180);
    return () => { controller.abort(); window.clearTimeout(timer); window.clearTimeout(deadline); };
  }, [quoteKey, slug]);
  const quote = quoteResult?.key === quoteKey ? quoteResult?.value : undefined;
  const quoteLoading = Boolean(quoteKey) && !quote;


  async function reserve() {
    if (!mode || !quote?.available) return;
    if (!me) return router.push(`/entrar?proximo=/jogos/${slug}`);
    if (!me.email_verified) return router.push('/verificar-email');
    setBusy(true); setReserving(mode); setErr('');
    try {
      const body: Record<string, unknown> = { game_id: g!.id, minutes: selectedMinutes, mode, accept_policy: true, coupon_code: coupon || null };
      if (mode === 'scheduled') body.start_at = new Date(startLocal + ':00-03:00').toISOString();
      if (mode === 'queue' && queueDate) body.date = queueDate;
      const r = await post<Reservation>('/reservations', body);
      router.push(`/checkout/${r.id}`);
    } catch (e) {
      if (e instanceof ApiError && e.code === 'terms_required') {
        await refreshAuth();
        return router.push(`/aceite-termos?proximo=/jogos/${slug}`);
      }
      setErr(e instanceof ApiError ? e.message : 'Erro ao reservar.'); reload();
    }
    finally { setBusy(false); setReserving(null); }
  }
  async function toggleFav() {
    if (!me) return router.push(`/entrar?proximo=/jogos/${slug}`);
    if (!g || favBusy) return;
    const next = !fav;
    setFavBusy(true);
    try {
      await (fav ? del(`/me/favorites/${g.id}`) : put(`/me/favorites/${g.id}`));
      setFav(next);
      toast('ok', next ? 'Jogo adicionado aos favoritos.' : 'Jogo removido dos favoritos.');
    } catch (e) {
      toast('error', e instanceof ApiError ? e.message : 'Não foi possível atualizar os favoritos. Tente novamente.');
    } finally {
      setFavBusy(false);
    }
  }
  // Card 500 (QA): o horário clicado no bloco ao lado preenche o formulário.
  function showForm(next: 'queue' | 'scheduled') {
    setMode(next);
    document.getElementById('reservar')?.scrollIntoView({ block: 'nearest' });
  }
  function chooseSlot(iso: string) {
    const start = localInput(Date.parse(iso));
    // Só leva o tempo que a pessoa escolheu: o 10 inicial do campo não encurta o horário clicado.
    const length = chosenMinutes && queueMinutesValid ? enteredMinutes : 30;
    setStartDate(start.slice(0, 10)); setStartTime(start.slice(11));
    const end = localInput(Date.parse(iso) + length * 60000);
    setEndDate(end.slice(0, 10)); setEndTime(end.slice(11));
    setPending({ start, length });
    showForm('scheduled');
  }
  if (sessionUnknown) return <SessionError error={sessionError} retry={refreshAuth} />;
  if (error && 'status' in error && error.status === 404) return <NotFoundView />;
  if (error && !g) return <div className="stack" style={{ justifyItems: 'start', alignItems: 'flex-start' }}>
    <Alert kind="error" inline>{safeErrorMessage(error)}</Alert>
    <button type="button" className="btn" onClick={reload}>Tentar novamente</button>
  </div>;
  // Card 506: fora dos ramos e sempre na mesma posição, para não desmontar antes do mínimo de 500 ms.
  const loading = <BusyOverlay active={!g || g.slug !== slug && !!g.slug} level={2} backOnCancel title="Disponibilidade" message="Carregando disponibilidade e fila…" />;
  if (!g || g.slug !== slug && !!g.slug) return <>{loading}<div className="stack">
    {preview?.slug === slug && <section className="card stack">
      <h1 style={{ margin: 0 }}>{preview.title}</h1>
      {preview.short_description && <p className="small muted">{preview.short_description}</p>}
    </section>}
    <div role="status" aria-label="Carregando disponibilidade"><Skeleton h={240} /></div>
  </div></>;
  const total = quote?.available ? quote.price_cents : byMinute && selectedMinutes > 0
    ? g.rate_cents_per_minute * selectedMinutes : undefined;
  const rate = total !== undefined && selectedMinutes > 0 ? total / selectedMinutes : undefined;
  // A transmissão ao vivo ocupa o lugar do bloco. Servidor sem o estado "agora" (versão anterior) não mostra o bloco.
  const live = g.public_stream?.status === 'live';
  const showNow = !live && g.availability.consoles.every((c) => c.now_status);
  const artwork = [g.cover_url, g.banner_url].find((url) => url && !failedArt.includes(url));
  const owners = [...new Set(g.availability.consoles.map((c) => c.owner_label?.trim()).filter((n): n is string => !!n))];
  const banner = g.banner_url && !failedArt.includes(g.banner_url) ? g.banner_url : null;
  return (
    <>
    {loading}
    <div className={`stack ${styles.page}`}>
      {error && <Alert kind="warn" inline>Reconectando… a disponibilidade pode estar desatualizada.</Alert>}
      {g.is_demo && <Alert kind="warn">Jogo de demonstração: console e pagamento <b>simulados</b>. Exploração comercial ainda não autorizada.</Alert>}
      <div className={`game-top${g.coming_soon ? " game-top-full" : ""}`}>
      <section className={`game-hero ${styles.hero}${banner ? ' has-banner' : ''}`}
        style={banner ? { '--game-banner': `url(${JSON.stringify(banner)})` } as React.CSSProperties : undefined}>
        {artwork ? <img src={artwork} alt={`Capa de ${g.title}`} onError={() => setFailedArt((urls) => [...urls, artwork])} />
          : <div className="game-art-placeholder" aria-hidden><Gamepad2 size={36} /></div>}
        <div className={`stack ${styles.heroText}`}>
          <div className="spread"><h1 style={{ margin: 0, fontSize: 24 }}>{g.title}</h1>
            <BusyButton className="btn" busy={favBusy} busyLabel="Salvando…" disabled={favBusy} onClick={toggleFav} aria-pressed={fav}><Heart size={16} fill={fav ? '#c13eff' : 'none'} />{fav ? 'Favorito' : 'Favoritar'}</BusyButton></div>
          {g.description && <p className={[styles.description, !fullText && g.description.length > 160 && styles.clamped].filter(Boolean).join(' ')} style={{ margin: 0, color: '#ddd7ee' }}>{g.description}</p>}
          {g.description && g.description.length > 160 && <button type="button" className={`btn sm primary ${styles.more}`} aria-expanded={fullText} onClick={() => setFullText((v) => !v)}>{fullText ? 'Ler menos' : 'Ler mais'}</button>}
          <div className={`row ${styles.meta}`}>
            {g.platforms.map((p) => <span key={p.code} className="pill"><Gamepad2 size={13} />{p.name}</span>)}
            {g.genres.map((x) => <span key={x} className="pill purple">{x}</span>)}
            {g.age_rating && <span className="pill amber">Classificação {g.age_rating}</span>}
            {!g.coming_soon && g.rating != null && features?.catalog_ratings_enabled !== false && (g.rating_count === 0 ? <span className="pill amber">Novo</span> : (
              <span className="pill amber" aria-label={`Avaliação: ${g.rating.toLocaleString('pt-BR', { minimumFractionDigits: 1, maximumFractionDigits: 1 })} de 5 estrelas`}>
                <Stars value={g.rating} size={13} />
                <span>{g.rating.toLocaleString('pt-BR', { minimumFractionDigits: 1, maximumFractionDigits: 1 })}</span>
              </span>
            ))}
            {owners.map((name) => <span key={name} className="pill cyan" title={`Proprietário: ${name}`}><UserRound size={13} aria-hidden />Proprietário: {name}</span>)}
            <span className={`pill ${g.status === 'available' ? 'green' : g.status === 'unavailable' ? 'red' : 'cyan'}`}>{g.status_label}</span>
            {g.requirements && <span className="small muted">Requisitos de conexão: {g.requirements}</span>}
          </div>
        </div>
      </section>
      {!g.coming_soon && <section className="card game-availability" aria-labelledby="t-disp">
        <h2 id="t-disp"><CalendarClock size={18} aria-hidden /> Disponibilidade e fila</h2>
        <p className="small muted">{g.availability.notice}</p>
        {g.availability.consoles.map((c) => {
          const consoleOwner = c.owner_label?.trim() || null;
          return (
            <div key={c.console_id} className="card game-availability-console">
              <div className="spread"><h3 style={{ margin: 0 }}><Gamepad2 size={16} aria-hidden /> {c.console_name}</h3>
                <span className="pill"><ListOrdered size={13} />{c.queue_size} na fila</span></div>
              {consoleOwner && (
                <div className="console-owner" title={`Proprietário: ${consoleOwner}`}>
                  <UserRound aria-hidden />
                  <span className="game-owner-label">Proprietário:</span>{' '}
                  <span className="game-owner-name">{consoleOwner}</span>
                </div>
              )}
              {c.messages.length > 0 && <ul className="game-availability-notes small">
                {c.messages.filter((m) => !m.startsWith('Restam ')).map((m) => <li key={m}>{m.startsWith('Atenção') ? <b><AlertTriangle size={12} /> {m}</b> : m}</li>)}
              </ul>}
              {c.queue.length > 0 && <div className="game-queue-details"><QueueModalButton consoleName={c.console_name} items={c.queue} /></div>}
            </div>
          );
        })}
      </section>}
      </div>

      {g.coming_soon ? <section className="card soon-panel" id="reservar" aria-labelledby="t-soon">
        <span className="soon-ribbon static">Em breve</span>
        <h2 id="t-soon">{g.title} chega em breve à timedefora</h2>
        <p className="muted">Estamos preparando os consoles para este jogo. Favorite para acompanhar e ser um dos primeiros a jogar quando abrirmos as reservas.</p>
        <div className="row"><BusyButton className="btn primary" busy={favBusy} busyLabel="Salvando…" disabled={favBusy} onClick={toggleFav} aria-pressed={fav}><Heart size={16} fill={fav ? '#fff' : 'none'} />{fav ? 'Nos favoritos' : 'Favoritar e acompanhar'}</BusyButton>
          <Link className="btn" href="/jogos">Ver jogos disponíveis</Link></div>
      </section> : <div className={`grid2 ${styles.bookingGrid}${showNow ? ` ${styles.withNow}` : ''}`}>
        <section className={`card ${styles.booking}`} id="reservar" aria-labelledby="t-reservar">
          <h2 id="t-reservar" className={styles.bookingTitle}><Clock3 size={20} aria-hidden />Escolha seu tempo</h2>
          {g.availability.consoles.length === 0 && <Alert kind="warn">Nenhum console disponível para este jogo no momento.</Alert>}
          {!queueEnabled && !scheduledEnabled && <Alert kind="warn">Compras temporariamente indisponíveis.</Alert>}
          <div className={styles.tabs} role="radiogroup" aria-label="Tipo de reserva">
            {queueEnabled && <label className={styles.tab}><input type="radio" name="booking-mode" checked={mode === 'queue'} onChange={() => setMode('queue')} /><span>Informar minutos</span></label>}
            {scheduledEnabled && <label className={styles.tab}><input type="radio" name="booking-mode" checked={mode === 'scheduled'} onChange={() => setMode('scheduled')} /><span>Digitar início e fim</span></label>}
          </div>
          <div className="booking-line">
          {mode === 'queue' && <fieldset className="stack booking-fields booking-queue" aria-label="Informar minutos">
                <DateFilter label="Data" min={todayDate || undefined}
                  value={activeQueueDate}
                  onChange={(date) => { setQueueDate(!date || date === todayDate ? '' : date); setMinutes(null); }} />
                <div className="booking-minutes">
                <Field label="Quantidade de minutos" hint={minutesHint}
                  error={mode === 'queue' && minutes && !queueMinutesValid ? minutesError : undefined}>
                  <input type="number" inputMode="numeric" min={stepBase} max={highestMinutes} step={inSteps ? 5 : 1} disabled={!highestMinutes} value={minutes} onChange={(e) => setMinutes(e.target.value)} />
                </Field>
                <div className="booking-chips" role="group" aria-label="Atalhos de duração">
                  {[10, 30, 60, 120].map((value) => <button key={value} type="button" className="btn sm" disabled={!allowedMinutes(value)}
                    aria-pressed={minutes === String(value)} onClick={() => setMinutes(String(value))}>{value} min</button>)}
                </div>
                </div>
                {mode === 'queue' && !byMinute && !packageMinutes.length && <p className="small muted">Nenhuma duração disponível para entrar na fila.</p>}
          </fieldset>}
          {mode === 'scheduled' && <fieldset className="stack booking-fields booking-scheduled" aria-label="Digitar início e fim">
                <div className="booking-dates">
                  <DateFilter label="Data inicial" min={todayDate || undefined} max={todayDate || undefined}
                    disabled={!windows.length}
                    isDateDisabled={(day) => day !== todayDate || !windows.some(({ start, end }) => localInput(start).slice(0, 10) <= day
                      && localInput(Math.min(end, todayEnd - 60000) - MINIMUM_BOOKING_MINUTES * 60000).slice(0, 10) >= day)}
                    value={startDate} onChange={(date) => { setStartDate(date); setEndDate(''); setEndTime(''); setPending(null); }} />
                  <label className="field">Hora inicial<input type="time" step={60} disabled={!startDate || !startWindows.length} min={firstTime?.startsWith(startDate) ? firstTime.slice(11) : undefined}
                    max={lastTime?.startsWith(startDate) ? lastTime.slice(11) : undefined} value={startTime}
                    onChange={(e) => { setStartTime(e.target.value); setEndDate(''); setEndTime(''); setPending(null); }} /></label>
                  <DateFilter label="Data final" min={earliestEndInput.slice(0, 10)} max={todayDate || undefined}
                    disabled={!earliestEndInput} value={endDate} onChange={(date) => { setEndDate(date); setPending(null); }} />
                  <label className="field">Hora final<input type="time" step={60} disabled={!earliestEndInput || !endDate}
                    min={endDate && earliestEndInput.startsWith(endDate) ? earliestEndInput.slice(11) : undefined}
                    max={endDate && latestEndInput.startsWith(endDate) ? latestEndInput.slice(11) : undefined} value={endTime} onChange={(e) => { setEndTime(e.target.value); setPending(null); }} /></label>
                </div>
                <p className="small dim">Horário de Brasília.</p>
                {mode === 'scheduled' && !windows.length && <p className="small muted">0 minutos disponíveis neste dia.</p>}
                {mode === 'scheduled' && knowsSlots && (nextSlot
                  ? <div className="booking-next small" role="status"><span>Próximo horário disponível hoje: <b>{clock(Date.parse(nextSlot))}</b></span>
                    <button type="button" className="btn sm" onClick={() => chooseSlot(nextSlot)}>Usar esse horário</button></div>
                  : <p className="small muted" role="status">Sem horário livre hoje.</p>)}
                {mode === 'scheduled' && startLocal && windows.length > 0 && (!assignmentEnd || (limitReady && !earliestEndInput)) && <p className="small" role="status" style={{ color: '#ffb366' }}>
                  {!assignmentEnd ? `Nesse dia o console pode ser alugado ${rentable} (horário de Brasília). O último início é ${lastTime?.slice(11)}.`
                    : limit.data?.max_minutes === undefined && limit.data?.message ? limit.data.message
                      : `Esse horário está ocupado no console. Nesse dia ele pode ser alugado ${rentable} (horário de Brasília).`}</p>}
                {mode === 'scheduled' && assignmentEnd > 0 && !limitReady && (limit.error
                  ? <div className="booking-next small" role="alert"><span>Não foi possível consultar a disponibilidade.</span>
                    <button type="button" className="btn sm" onClick={() => void limit.reload()}>Tentar novamente</button></div>
                  : <p className="small muted" role="status">Consultando o horário disponível…</p>)}
                {mode === 'scheduled' && free > 0 && fitting < MINIMUM_BOOKING_MINUTES && <p className="small muted" role="status">Não há duração disponível a partir desse início: escolha outro horário.</p>}
                {mode === 'scheduled' && effectiveLatestEnd > 0 && endLocal && !scheduledValid && <p className="small muted" role="alert">{durationProblem()}</p>}
          </fieldset>}
          {features?.coupons_enabled !== false && <Field label="Cupom (opcional)"><input value={coupon} onChange={(e) => setCoupon(e.target.value.toUpperCase())} maxLength={30} /></Field>}
          </div>
          {selectedMinutes > 0 && <div className="card checkout-total" aria-live="polite">
            <div className={`spread ${styles.summaryHead}`}>
              <div><b>{selectedMinutes.toLocaleString('pt-BR')} {selectedMinutes === 1 ? 'minuto' : 'minutos'}</b>
                {rate !== undefined && <span className="small muted">{moneyWithCents(rate)} por minuto</span>}</div>
              <strong>Total: {total !== undefined ? moneyWithCents(total) : '—'}</strong>
            </div>
            {quoteLoading && <p className="small muted" role="status">Consultando próximo horário disponível…</p>}
            {quote?.available && quote.starts_at && quote.ends_at && <dl className={`kv small ${styles.agenda}`}>
              <dt><CalendarClock size={18} aria-hidden />{mode === 'queue' ? 'Próximo horário disponível' : 'Início'}</dt>
              <dd>{dateTime(quote.starts_at)}</dd>
              <dt><CalendarCheck2 size={18} aria-hidden />{mode === 'queue' ? 'Término estimado' : 'Término'}</dt><dd>{dateTime(quote.ends_at)}</dd>
              {quote.console_name && <><dt><Gamepad2 size={18} aria-hidden />Console</dt><dd>{quote.console_name}</dd></>}
              <dt><Globe2 size={18} aria-hidden />Fuso da agenda</dt><dd>Horário de Brasília</dd>
            </dl>}
            {quote?.available && quote.estimate_notice && <p className="small muted">{quote.estimate_notice}</p>}
          </div>}
          {quote && !quote.available && (quote.error
            ? <Alert kind="error">{quote.message || 'Não foi possível consultar o próximo horário disponível.'}</Alert>
            : <p role="status" className="small muted">{quote.message}</p>)}
          <div className={`stack ${styles.submit}`}>
            {me && me.adult_confirmed === false && (
              <Switch
                className={styles.adultConsent}
                checked={confirmAdult}
                onChange={setConfirmAdult}
                label={<>Declaro ter <b>18 anos ou mais</b> (a contratação é exclusiva para maiores de 18 anos).</>}
              />
            )}
            {err && <Alert kind="error">{err}</Alert>}
            <BusyButton className="btn primary block" busy={busy} busyLabel="Reservando…" disabled={Boolean(me) && (busy || !quote?.available || (me?.adult_confirmed === false && !confirmAdult))} onClick={async () => {
              if (!me) return router.push(`/cadastrar?proximo=${encodeURIComponent(`/jogos/${g.slug}`)}`);
              if (!me.email_verified) return router.push('/verificar-email');
              if (me.adult_confirmed === false) {
                if (!confirmAdult) { setErr('Confirme ter 18 anos ou mais para continuar.'); return; }
                setBusy(true); setErr('');
                try {
                  await post('/me/confirm-adult', { confirm_adult: true });
                  await refreshAuth();
                } catch (e) {
                  setErr(e instanceof ApiError ? e.message : 'Não foi possível confirmar a maioridade.');
                  setBusy(false);
                  return;
                }
                setBusy(false);
              }
              if (g.cancellation_accepted) void reserve();
              else if (g.cancellation_policy) setShowPolicy(true);
              else setErr('A política de agendamento está indisponível.');
            }}>
              {me ? 'Reservar e ir para o pagamento' : 'Entrar para reservar'}
            </BusyButton>
            <p className="small dim">A reserva fica provisória por alguns minutos até o pagamento ser confirmado.</p>
            {showPolicy && g.cancellation_policy && <PolicyConsent key={g.cancellation_policy.version}
              policy={g.cancellation_policy} action="Reservar e ir para o pagamento" onClose={() => setShowPolicy(false)}
              onConfirm={() => { setShowPolicy(false); void reserve(); }} />}
            <BusyOverlay level={3} active={reserving === 'scheduled'} title="Confirmando a reserva" message="Criando sua reserva…" />
            <BusyOverlay level={2} active={reserving === 'queue'} title="Entrando na fila" message="Colocando você na fila…" />
          </div>
        </section>

        {g.public_stream?.status === 'live' && <PublicStreamCard title={g.title} channel={g.public_stream} />}
        {showNow && <NowAvailability statuses={g.availability.consoles.map((c) => c.now_status!)} now={now()}
          selected={mode === 'scheduled' && startLocal ? startParameter : ''}
          onNow={queueEnabled ? () => { setQueueDate(''); showForm('queue'); } : undefined}
          onSlot={scheduledEnabled ? chooseSlot : undefined}
          onQueue={queueEnabled ? () => { setQueueDate(''); showForm('queue'); } : undefined} />}
      </div>}

    </div>
    </>
  );
}
