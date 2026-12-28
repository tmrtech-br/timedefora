'use client';
import { useDetectionRefresh } from '@/lib/detectionRefresh';
import { useEffect, useRef, useState } from 'react';
import { MINIMUM_DURATION_MESSAGE, validBookingMinutes } from '@/lib/bookingDuration.mjs';
import { AlertTriangle, CalendarRange, CirclePlus, Clock3, Info, Library, Loader2, Pause, Pencil, RotateCcw, ShieldCheck, Sparkles, Tag, Timer } from 'lucide-react';
import { Alert, ErrorBox, Field, Loading, Modal, StatusPill } from '@/components/ui';
import { api, patch, post, put } from '@/lib/api';
import {
  AUTOFILL_FIELD_LABELS,
  applyIgdbMetadata,
  clearAutofilledFields,
  descriptionTranslationNotice,
  formatMetadataError,
  type AutofillFieldKey,
  type TitleMetadataResponse,
} from '@/lib/gameMetadataAutofill';
import gamesStyles from '@/components/admin/Games.module.css';
import { dateTime, money } from '@/lib/format';
import { useApi } from '@/lib/hooks';
import { DataTable, DropdownActions, fromLocalInput, NewRecord, useAction, useDelete } from '@/components/admin/common';
import { EMPTY_GAME, GameRegistrationFields, gameRegistrationBody } from '@/components/admin/Games';
import DateTimeField, { isLocalDateTime } from '@/components/admin/DateTimeField';
import { ConsolePicker, type OwnerConsole } from './shared';
import { useDraftValue } from './registrationDraft';
import InstalledGames, { inventoryExpired, type Inventory } from './InstalledGames';
import { resetDetectGuideAck } from './ConsoleStateGuide';
import { BusyButton } from '@/components/busy/Busy';
import { useActing } from '@/components/busy/useActing';

export type GameWindow = { id: string; title: string; starts_at: string; ends_at: string; status: string; game_status?: string };
type OwnedGame = { id: string; title: string; status?: string; only_deleted_console?: boolean; revision_status?: string; revision_notes?: string };
type Games = { games: { id: string; title: string }[]; assignments: GameWindow[]; drafts: OwnedGame[]; owned_games?: OwnedGame[]; inventory?: Inventory };

type GameDetail = { current: Record<string, unknown>; editable: Record<string, unknown>;
  revision: { status: string; notes: string; revision_id: string } | null };

function EditGameForm({ detail, path, onSaved }: { detail: GameDetail; path: string; onSaved: () => Promise<void> }) {
  const [form, setForm] = useState<Record<string, unknown>>(() => {
    const values = { ...EMPTY_GAME, ...detail.editable, genres: ((detail.editable.genres as string[]) ?? []).join(', ') };
    return Object.fromEntries(Object.entries(values).map(([k, v]) => [
      k,
      typeof EMPTY_GAME[k as keyof typeof EMPTY_GAME] === 'string' ? (v ?? '') : v,
    ]));
  });
  const { busy, msg, run } = useAction();
  const { isActing, act } = useActing();
  const saving = isActing('edit-game');
  return <form className="stack" onSubmit={(e) => {
    e.preventDefault();
    void act('edit-game', () => run(async () => { await patch(path, gameRegistrationBody(form)); await onSaved(); }));
  }}>
    {msg}
    {detail.revision?.status === 'rejected' && <Alert inline kind="info">Alteração recusada: {detail.revision.notes}</Alert>}
    <p className="small muted">Plataforma: {(detail.current.platform_codes as string[]).join(', ')}. Título, slug e plataforma identificam o jogo e permanecem bloqueados.</p>
    {detail.current.status === 'published' && <p className="small muted">A versão aprovada continua disponível para aluguel. A equipe confere as alterações antes de publicá-las. Um novo envio substitui a proposta pendente.</p>}
    <GameRegistrationFields f={form} set={(key, value) => setForm((f) => ({ ...f, [key]: value }))} owner identityLocked />
    <BusyButton busy={saving} busyLabel="Enviando…" type="submit" className="btn primary" disabled={busy || saving}>{detail.current.status === 'published' ? 'Enviar alteração para análise' : 'Salvar jogo para revisão'}</BusyButton>
  </form>;
}

function EditGame({ path, onSaved }: { path: string; onSaved: () => Promise<void> }) {
  const detail = useApi<GameDetail>(path);
  return detail.loading ? <Loading /> : detail.error ? <ErrorBox error={detail.error} onRetry={detail.reload} /> :
    detail.data && <EditGameForm key={detail.data.revision?.revision_id ?? 'draft'} detail={detail.data} path={path} onSaved={onSaved} />;
}
type Rate = { min_minutes: number; max_minutes: number; rate_unit: 'minute' | 'hour'; rate_cents: number; paused?: boolean };
const DEFAULT_RATE: Rate = { min_minutes: 10, max_minutes: 120, rate_unit: 'minute', rate_cents: 100 };
const sessionCost = (rate: Rate, minutes: number) => Math.round(rate.rate_unit === 'hour' ? rate.rate_cents * minutes / 60 : rate.rate_cents * minutes);

function Price({ consoleId, value, pending, locked, approved, onSaved, footer }: {
  consoleId: string; value: Rate | null; pending?: Rate; locked: boolean; approved: boolean; onSaved: () => void;
  /** Botão de avançar da etapa; some enquanto o preço está em edição (um botão principal por vez, card 503 O6). */
  footer?: React.ReactNode;
}) {
  const shown = pending ? { ...pending, paused: value?.paused } : value;
  const [rate, setRate] = useDraftValue<Rate>('rate', value ?? DEFAULT_RATE);
  const [reais, setReais] = useDraftValue('rateDisplay', ((value ?? DEFAULT_RATE).rate_cents / 100).toFixed(2).replace('.', ','));
  const [editing, setEditing] = useDraftValue('rateEditing', !value);
  const { busy, msg, run } = useAction();
  const { isActing, act } = useActing();
  const deletion = useDelete();
  const working = busy || isActing('save-price') || isActing('pause-price') || isActing('delete-price');
  return <div className="stack">{msg}{deletion.dialog}
    {shown && <div className={`owner-price${shown.paused ? ' paused' : ''}${pending ? ' pending' : ''}`}>
      <div className="owner-price-hero">
        <span className="owner-price-badge">{pending ? <><Clock3 size={13} aria-hidden /> Aguardando aprovação da equipe</>
          : shown.paused ? <><Pause size={13} aria-hidden /> Aluguel pausado</> : <><Tag size={13} aria-hidden /> Preço em vigor</>}</span>
        <div className="owner-price-value"><strong>{money(shown.rate_cents)}</strong><span>/ {shown.rate_unit === 'hour' ? 'hora' : 'minuto'}</span></div>
        <p>{pending && value ? <>Até a equipe aprovar, vale o preço atual: {money(value.rate_cents)} por {value.rate_unit === 'hour' ? 'hora' : 'minuto'},
          sessões de {value.min_minutes} a {value.max_minutes} min.</> : 'Valor que o jogador paga pelo tempo de uso do console.'}</p>
      </div>
      <dl className="owner-price-facts">
        <div><dt><Clock3 size={15} aria-hidden /> Cobrança</dt><dd>Por {shown.rate_unit === 'hour' ? 'hora' : 'minuto'}</dd></div>
        <div><dt><Timer size={15} aria-hidden /> Sessão mínima</dt><dd>{shown.min_minutes} min</dd>
          <small>{money(sessionCost(shown, shown.min_minutes))} por sessão</small></div>
        <div><dt><CalendarRange size={15} aria-hidden /> Sessão máxima</dt><dd>{shown.max_minutes} min</dd>
          <small>{money(sessionCost(shown, shown.max_minutes))} por sessão</small></div>
      </dl>
      <div className="row owner-price-actions">
        <button className="btn sm" disabled={working || locked || editing} onClick={() => setEditing(true)}><Pencil size={14} aria-hidden /> Alterar preço</button>
        <BusyButton busy={isActing('pause-price')} busyLabel="Salvando…" type="button" className="btn sm" disabled={working || !value} onClick={() => value && void act('pause-price', () => run(async () => { await patch(`/owner/consoles/${consoleId}/availability`, { paused: !value.paused }); onSaved(); },
          value.paused ? 'Aluguel retomado.' : 'Aluguel pausado: novas reservas bloqueadas.'))}>{value?.paused ? 'Retomar aluguel' : 'Pausar aluguel'}</BusyButton>
        {!approved && <BusyButton busy={isActing('delete-price')} busyLabel="Excluindo…" type="button" className="btn sm danger" disabled={working || locked} onClick={() => deletion.remove(`/owner/consoles/${consoleId}/availability`, 'Excluir o preço?',
          (request) => void act('delete-price', () => run(async () => { await request(); setEditing(true); onSaved(); }, 'Preço excluído.')))}>Excluir</BusyButton>}
      </div>
    </div>}
    {editing && <form className="stack" onSubmit={(e) => {
      e.preventDefault();
      const cents = Math.round(Number(reais.replace(',', '.')) * 100);
      void act('save-price', () => run(async () => {
        if (!validBookingMinutes(rate.min_minutes)) throw new Error(MINIMUM_DURATION_MESSAGE);
        const r = await put<{ pending?: boolean }>(`/owner/consoles/${consoleId}/availability`, { ...rate, rate_cents: cents });
        setEditing(false); onSaved();
        return r;
      }, approved ? 'Novo preço enviado para a validação da equipe (o atual continua valendo até lá).' : 'Preço salvo.'));
    }}>
      <div className="grid2">
        <Field label="Preço (R$)" help="Valor cobrado do jogador pelo tempo de uso."><input required inputMode="decimal" maxLength={10} value={reais} onChange={(e) => setReais(e.target.value.replace(/[^\d,.]/g, ''))} /></Field>
        <Field label="Cobrança" help="Se o preço vale por minuto ou por hora."><select value={rate.rate_unit} onChange={(e) => setRate({ ...rate, rate_unit: e.target.value === 'hour' ? 'hour' : 'minute' })}>
          <option value="minute">Por minuto</option><option value="hour">Por hora</option></select></Field>
        <Field label="Sessão mínima (min)" help="Menor tempo que o jogador pode reservar." error={!validBookingMinutes(rate.min_minutes) ? MINIMUM_DURATION_MESSAGE : undefined}><input required type="number" min={10} max={480} value={rate.min_minutes} onChange={(e) => setRate({ ...rate, min_minutes: Number(e.target.value) })} /></Field>
        <Field label="Sessão máxima (min)" help="Maior tempo que o jogador pode reservar."><input required type="number" min={rate.min_minutes} max={480} value={rate.max_minutes} onChange={(e) => setRate({ ...rate, max_minutes: Number(e.target.value) })} /></Field>
      </div>
      <div className="row"><BusyButton busy={isActing('save-price')} busyLabel="Salvando…" type="submit" className="btn primary" disabled={working || locked}>Salvar preço</BusyButton>
        {value && <button type="button" className="btn" onClick={() => setEditing(false)}>Cancelar</button>}</div>
    </form>}
    {footer && (!editing || locked) && <div className="owner-step-actions">{footer}</div>}
  </div>;
}

export function OwnerPrice({ console: current, onReviewChange, actions }: { console: OwnerConsole; onReviewChange: () => void; actions?: React.ReactNode }) {
  const rate = useApi<Rate | null>(`/owner/consoles/${current.id}/availability`);
  return <div className="card stack">
    {rate.loading ? <Loading /> : rate.error ? <ErrorBox error={rate.error} onRetry={rate.reload} /> :
      <Price consoleId={current.id} value={rate.data} pending={current.pending?.rate as Rate | undefined} locked={current.review_status === 'submitted'}
        approved={!!current.approved_at} footer={actions} onSaved={() => { void rate.reload(); onReviewChange(); }} />}
  </div>;
}

/** Cadastro de jogos e vínculo aos períodos do console. */
export default function OwnerGames({ consoles, selected, setSelected, onReviewChange, wizard = false, onSaveDraft, actions }: {
  consoles: OwnerConsole[] | null; selected: string; setSelected: (id: string) => void; onReviewChange: () => void; wizard?: boolean; onSaveDraft?: () => void;
  actions?: React.ReactNode;
}) {
  const current = consoles?.find((c) => c.id === selected);
  const games = useApi<Games>(current ? `/owner/consoles/${current.id}/games` : null, 5000);
  useDetectionRefresh(current?.id, games.reload);
  const [gameDraft, setGameDraft] = useDraftValue<Record<string, unknown>>('game', EMPTY_GAME);
  const [win, setWin] = useDraftValue('gameWindow', { game_id: '', starts_at: '', ends_at: '' });
  const [winKey, setWinKey] = useState(0);
  const [editingGame, setEditingGame] = useState<string>();
  const { busy, msg, run } = useAction();
  const { isActing, act } = useActing();
  const deletion = useDelete();
  type OwnerMetaState =
    | { status: 'idle' }
    | { status: 'loading'; title: string }
    | { status: 'found'; meta: TitleMetadataResponse; applied: AutofillFieldKey[]; skipped: AutofillFieldKey[] }
    | { status: 'not_found'; title: string }
    | { status: 'error'; title: string; kind: 'rate_limited' | 'unconfigured' | 'unavailable'; message: string };
  const [metaState, setMetaState] = useState<OwnerMetaState>({ status: 'idle' });
  const manualFieldsRef = useRef<Set<string>>(new Set());
  const autofilledFieldsRef = useRef<Set<string>>(new Set());
  const draftRef = useRef<Record<string, unknown>>(gameDraft);
  const metaSeqRef = useRef(0);
  const metaAbortRef = useRef<AbortController | null>(null);
  useEffect(() => { draftRef.current = gameDraft; }, [gameDraft]);
  useEffect(() => () => { metaAbortRef.current?.abort(); }, []);

  function setOwnerDraftField(key: string, value: unknown) {
    manualFieldsRef.current.add(key);
    setGameDraft((prev) => {
      const next = { ...prev, [key]: value };
      draftRef.current = next;
      return next;
    });
  }

  async function requestOwnerMetadata(rawTitle: string, platformCode: string) {
    const cleanTitle = rawTitle.trim();
    if (!cleanTitle) return;
    if (metaAbortRef.current) {
      metaAbortRef.current.abort();
      metaAbortRef.current = null;
    }
    const seq = ++metaSeqRef.current;
    const cleared = clearAutofilledFields(draftRef.current, autofilledFieldsRef.current, manualFieldsRef.current, EMPTY_GAME);
    autofilledFieldsRef.current = cleared.nextAutofilledKeys;
    draftRef.current = cleared.nextForm;
    setGameDraft(cleared.nextForm);
    setMetaState({ status: 'loading', title: cleanTitle });

    const controller = new AbortController();
    metaAbortRef.current = controller;
    const timeoutId = window.setTimeout(() => controller.abort(), 10_000);
    try {
      const qs = new URLSearchParams({ title: cleanTitle, source: 'igdb', platform: platformCode || 'PS5' });
      const meta = await api<TitleMetadataResponse>(`/owner/games/title-metadata?${qs.toString()}`, { signal: controller.signal });
      if (seq !== metaSeqRef.current || controller.signal.aborted) return;
      if (!meta.found) {
        setMetaState({ status: 'not_found', title: cleanTitle });
        return;
      }
      const result = applyIgdbMetadata(draftRef.current, meta, manualFieldsRef.current, autofilledFieldsRef.current, EMPTY_GAME);
      autofilledFieldsRef.current = result.nextAutofilledKeys;
      manualFieldsRef.current = result.nextManualKeys;
      draftRef.current = result.nextForm;
      setGameDraft(result.nextForm);
      setMetaState({ status: 'found', meta, applied: result.appliedFields, skipped: result.skippedManualFields });
    } catch (err) {
      if (seq !== metaSeqRef.current) return;
      const formatted = formatMetadataError(err);
      setMetaState({ status: 'error', title: cleanTitle, ...formatted });
    } finally {
      window.clearTimeout(timeoutId);
      if (metaAbortRef.current === controller) metaAbortRef.current = null;
    }
  }

  function clearOwnerAutofill() {
    metaAbortRef.current?.abort();
    metaSeqRef.current += 1;
    const cleared = clearAutofilledFields(draftRef.current, autofilledFieldsRef.current, manualFieldsRef.current, EMPTY_GAME);
    autofilledFieldsRef.current = cleared.nextAutofilledKeys;
    draftRef.current = cleared.nextForm;
    setGameDraft(cleared.nextForm);
    setMetaState({ status: 'idle' });
  }

  function renderOwnerMetaPanel() {
    if (metaState.status === 'idle') return null;
    if (metaState.status === 'loading') {
      return (
        <div className={gamesStyles.metaPanel} data-tone="loading" role="status" aria-live="polite">
          <div className={gamesStyles.metaRow}>
            <div className={gamesStyles.metaMain}>
              <Loader2 className="spin" size={18} aria-hidden />
              <div className={gamesStyles.metaCopy}>
                <div className={gamesStyles.metaTitleLine}>Buscando metadados para “{metaState.title}”…</div>
                <p className={gamesStyles.metaSub}>Você pode continuar editando qualquer campo manualmente.</p>
              </div>
            </div>
          </div>
        </div>
      );
    }
    if (metaState.status === 'found') {
      const { meta, applied, skipped } = metaState;
      const translationNotice = descriptionTranslationNotice(meta);
      return (
        <div className={gamesStyles.metaPanel} data-tone="found" role="status" aria-live="polite">
          <div className={gamesStyles.metaRow}>
            <div className={gamesStyles.metaMain}>
              <div className={gamesStyles.metaCopy}>
                <div className={gamesStyles.metaTitleLine}>
                  <Sparkles size={15} aria-hidden />
                  <span>Metadados aplicados</span>
                  {meta.external_id && <span className="pill purple">IGDB #{meta.external_id}</span>}
                </div>
                <p className={gamesStyles.metaSub}>
                  {applied.length ? `Campos preenchidos: ${applied.map((k) => AUTOFILL_FIELD_LABELS[k]).join(', ')}.` : 'Campos manuais preservados.'}
                </p>
                <div className={gamesStyles.metaRights}>
                  <ShieldCheck size={14} aria-hidden />
                  <span>{meta.rights_notice || 'Confira todos os campos antes de enviar para revisão.'}</span>
                </div>
              </div>
            </div>
            <div className={gamesStyles.metaActions}>
              <button type="button" className="btn sm" onClick={clearOwnerAutofill}>
                <RotateCcw size={13} aria-hidden /> Limpar preenchimento
              </button>
            </div>
          </div>
          {skipped.length > 0 && (
            <div className={gamesStyles.metaSkipped}>
              <span>Campos editados manualmente foram preservados: {skipped.map((k) => AUTOFILL_FIELD_LABELS[k]).join(', ')}.</span>
            </div>
          )}
          {translationNotice && <Alert inline kind="warn">{translationNotice}</Alert>}
        </div>
      );
    }
    return (
      <div className={gamesStyles.metaPanel} data-tone={metaState.status === 'not_found' ? 'warn' : 'error'} role="status" aria-live="polite">
        <div className={gamesStyles.metaRow}>
          <div className={gamesStyles.metaMain}>
            <AlertTriangle size={16} aria-hidden />
            <div className={gamesStyles.metaCopy}>
              <div className={gamesStyles.metaTitleLine}>
                {metaState.status === 'not_found' ? `Nenhum resultado encontrado para “${metaState.title}”` : `Não foi possível consultar metadados para “${metaState.title}”`}
              </div>
              <p className={gamesStyles.metaSub}>{metaState.status === 'not_found' ? 'Preencha os dados manualmente.' : metaState.message}</p>
            </div>
          </div>
        </div>
      </div>
    );
  }
  const locked = current?.review_status === 'submitted';
  const owned = (games.data?.owned_games ?? games.data?.drafts ?? []).filter((g) => g.status !== 'archived');
  // PS5 com vínculo PS App: só jogos instalados e mapeados; lista vazia, vencida ou indisponível não libera o catálogo.
  const inventory = games.data?.inventory;
  const inventoryReady = !inventory || (inventory.result === 'success' && !inventoryExpired(inventory));
  // Sem vínculo com console ativo (console excluído): fora de "Meus jogos", mas pode ser escolhido num período novo.
  const listed = owned.filter((g) => !g.only_deleted_console);
  const options = inventory ? (inventoryReady ? inventory.games.map((g) => ({ id: g.id, title: g.title, status: g.status ?? 'published' })) : []) : owned;
  const today = new Date(Date.now() - 3 * 3600000).toISOString().slice(0, 10);
  return <section className="stack" id="jogos">
    {!wizard && <div className="card"><ConsolePicker consoles={consoles} value={selected} onChange={setSelected} /></div>}
    {msg}{deletion.dialog}{locked && <Alert inline kind="info">Console em análise: para editar, cancele o envio em Cadastro de console.</Alert>}
    {current && editingGame && !locked && <Modal title="Editar jogo" onClose={() => setEditingGame(undefined)} allowEscape>
      <EditGame key={`${current.id}:${editingGame}`} path={`/owner/consoles/${current.id}/game-drafts/${editingGame}`} onSaved={async () => {
        resetDetectGuideAck(`/owner/consoles/${current.id}`);
        await games.reload(); onReviewChange(); setEditingGame(undefined);
      }} />
    </Modal>}
    {current && games.loading && !games.data && <div className="card"><Loading /></div>}
    {current && games.error && !games.data && <div className="card"><ErrorBox error={games.error} onRetry={games.reload} /></div>}
    {current && games.data && <div className="card stack">
      {(() => {
        const creatingGame = isActing('create-game');
        const addingWindow = isActing('add-window');
        const submittingChanges = isActing('submit-changes');
        const working = busy || creatingGame || addingWindow || submittingChanges;
        const header = (refresh: React.ReactNode) => <div className="spread owner-games-head"><h2>Jogos</h2><div className="owner-games-actions">
          {!locked && <NewRecord title="Cadastrar jogo" wide primary>{(close) => <form className="stack" onSubmit={(e) => {
          e.preventDefault();
          void act('create-game', () => run(async () => {
            const g = await post<{ id: string }>(`/owner/consoles/${current.id}/game-drafts`, gameRegistrationBody(gameDraft));
            resetDetectGuideAck(`/owner/consoles/${current.id}`);
            setGameDraft(EMPTY_GAME); await games.reload(); setWin((w) => ({ ...w, game_id: g.id })); close();
          }, 'Jogo cadastrado para revisão. Agora defina o período em que ele fica disponível.'));
        }}>
          <p className="small muted" style={{ margin: 0 }}>Plataforma: {current.platform_code}. A equipe confere as artes e a licença antes de liberar a venda.</p>
          <GameRegistrationFields
            f={gameDraft}
            set={setOwnerDraftField}
            owner
            onTitleSelect={(sel) => { void requestOwnerMetadata(sel.title, current.platform_code); }}
            metadataPanel={renderOwnerMetaPanel()}
          />
          <div className="row"><BusyButton busy={creatingGame} busyLabel="Cadastrando…" type="submit" className="btn primary" disabled={working || String(gameDraft.title).trim().length < 2}>Cadastrar jogo</BusyButton>
            {onSaveDraft && <button type="button" className="btn" onClick={onSaveDraft}>Salvar rascunho</button>}</div>
        </form>}</NewRecord>}
          {refresh}</div></div>;
        return inventory ? <InstalledGames inventory={inventory} consoleId={current.id} onRefreshed={() => games.reload()}
          onGameRegistered={() => resetDetectGuideAck(`/owner/consoles/${current.id}`)} header={header} /> : header(null);
      })()}
      {listed.length > 0 && <div className="owner-games-owned">
        <div className="owner-section-divider" role="separator"><span><Library size={15} aria-hidden /> Meus jogos</span></div>
        <p className="small muted" style={{ margin: 0 }}>Jogos que você cadastrou. Vincule cada um a um período abaixo para ele entrar no aluguel.</p>
        <DataTable limit={3} rows={listed} cols={[['Jogo', (g) => g.title], ['Status', (g) => <><StatusPill status={g.status ?? 'draft'} tone={g.status === 'published' ? 'green' : undefined} />
          {g.revision_status === 'pending' && <p className="small">Alteração aguardando análise</p>}
          {g.revision_status === 'rejected' && <p className="small">Alteração recusada: {g.revision_notes}</p>}</>],
          ['', (g) => !locked && <DropdownActions disabled={busy} label={`Ações do jogo ${g.title}`} actions={[
            { id: 'edit', label: 'Editar jogo', execute: () => setEditingGame(g.id) },
            { id: 'delete', label: 'Excluir jogo', execute: () => deletion.remove(`/owner/consoles/${current.id}/game-drafts/${g.id}`, `Excluir o jogo ${g.title}?`,
              (request) => void act(`delete-game:${g.id}`, () => run(async () => { await request(); resetDetectGuideAck(`/owner/consoles/${current.id}`); await games.reload(); onReviewChange(); }, 'Jogo excluído.')), 'Os períodos deste jogo também são removidos.') },
          ]} />]]} /></div>}
      {!locked && <form key={winKey} className="stack owner-window-form" onSubmit={(e) => {
        e.preventDefault();
        void act('add-window', () => run(async () => {
          await post(`/owner/consoles/${current.id}/games`, { game_id: win.game_id, starts_at: fromLocalInput(win.starts_at), ends_at: fromLocalInput(win.ends_at) });
          resetDetectGuideAck(`/owner/consoles/${current.id}`);
          setWin({ game_id: '', starts_at: '', ends_at: '' }); setWinKey((k) => k + 1); await games.reload(); onReviewChange();
        }, 'Período adicionado.'));
      }}>
        <div className="grid3 owner-game-window">
          <Field label="Jogo" help="Jogo que ficará disponível no período."><select required value={win.game_id} onChange={(e) => setWin({ ...win, game_id: e.target.value })}>
            <option value="">Selecione</option>
            {options.map((g) => <option key={g.id} value={g.id}>{g.title}{g.status === 'draft' ? ' (em revisão)' : ''}</option>)}
          </select></Field>
          <DateTimeField label="Disponível de" help="Quando o jogo passa a poder ser reservado." required value={win.starts_at} min={today} onChange={(v) => setWin({ ...win, starts_at: v })} />
          <DateTimeField label="Até" help="Último momento em que o jogo pode ser usado." required value={win.ends_at} min={win.starts_at || today} onChange={(v) => setWin({ ...win, ends_at: v })} />
        </div>
        {!inventory && owned.length === 0 && <p className="small muted" style={{ margin: 0 }}>Cadastre um jogo em “Cadastrar jogo” para vincular aqui.</p>}
        <div><BusyButton busy={isActing('add-window')} busyLabel="Adicionando…" type="submit" className="btn" disabled={busy || isActing('add-window') || !inventoryReady || !win.game_id || !isLocalDateTime(win.starts_at) || !isLocalDateTime(win.ends_at) || win.ends_at <= win.starts_at}><CirclePlus size={16} aria-hidden /> Adicionar período do jogo</BusyButton></div>
      </form>}
      {!wizard && !locked && current.approved_at && games.data.assignments.some((item) => item.status === 'pending_review') &&
        <div><BusyButton busy={isActing('submit-changes')} busyLabel="Enviando…" type="button" className="btn primary" disabled={busy || isActing('submit-changes')} onClick={() => void act('submit-changes', () => run(async () => {
          await post(`/owner/consoles/${current.id}/submit`);
          onReviewChange();
        }, 'Alterações enviadas para análise.'))}>Enviar alterações para análise</BusyButton></div>}
      <div className="owner-windows"><DataTable limit={3} rows={games.data.assignments} empty="Nenhum período cadastrado."
        cols={[['Jogo', (a) => a.title.replace(/ \(aguardando validação\)$/, '')], ['De', (a) => dateTime(a.starts_at)], ['Até', (a) => dateTime(a.ends_at)],
          ['Situação', (a) => <span className={a.status === 'pending_review' ? 'pill amber' : 'pill'}>{a.status === 'pending_review' ? 'Período aguardando aprovação' : a.game_status === 'draft' ? 'Jogo em revisão' : 'Período ativo'}</span>],
          ['', (a) => !locked && <DropdownActions disabled={busy} label={`Ações do período de ${a.title}`} actions={[
            { id: 'delete', label: 'Excluir', execute: () => deletion.remove(`/owner/consoles/${current.id}/games/${a.id}`, `Excluir o período de ${a.title}?`,
              (request) => void act(`delete-window:${a.id}`, () => run(async () => { await request(); resetDetectGuideAck(`/owner/consoles/${current.id}`); await games.reload(); onReviewChange(); }, 'Período excluído.')), 'Não é possível excluir um período com reservas.') },
          ]} />]]} /></div>
      {games.data.assignments.length > 0 && <p className="small muted owner-games-note"><Info size={16} aria-hidden /><span>Depois da aprovação e dos testes, reconheça cada jogo na aba Detectar jogo
        para o sistema abrir e confirmar o jogo sozinho a cada aluguel.</span></p>}
      {actions && <div className="owner-step-actions">{actions}</div>}
    </div>}
  </section>;
}
