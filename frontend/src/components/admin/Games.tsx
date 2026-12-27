'use client';
import DateFilter from '@/components/DateFilter';
import switchStyles from '@/app/configuracoes/settings.module.css';
import { useEffect, useMemo, useRef, useState } from 'react';
import { AlertTriangle, ExternalLink, Loader2, RotateCcw, ShieldCheck, Sparkles } from 'lucide-react';
import { Alert, Field, Modal, StatusPill } from '@/components/ui';
import AdminHeader from './AdminHeader';
import TitleCombobox, { type TitleSelection } from '@/components/TitleCombobox';
import { api, patch, post } from '@/lib/api';
import {
  AUTOFILL_FIELD_LABELS,
  applyIgdbMetadata,
  clearAutofilledFields,
  descriptionTranslationNotice,
  formatMetadataError,
  type AutofillFieldKey,
  type TitleMetadataResponse,
} from '@/lib/gameMetadataAutofill';
import { useApi } from '@/lib/hooks';
import { BusyButton } from '@/components/busy/Busy';
import { useActing } from '@/components/busy/useActing';
import { PAGE_SIZE, useClientPage } from '@/lib/usePaged';
import { useAuth } from '@/lib/auth';
import { useFeatures } from '@/lib/features';
import { dateTime, PLATFORM_SHORT } from '@/lib/format';
import { DataTable, DropdownActions, MultiSelect, need, Pager, useAction, useDelete } from './common';
import styles from './Games.module.css';

export type Game = Record<string, unknown> & {
  id: string;
  slug: string;
  title: string;
  status: string;
  commercial_license_status: string;
  platform_codes: string[];
  genres: string[];
  console_names?: string[];
  /** Card 412: o console deste jogo foi excluído e nenhum outro o oferece; sai da lista, o histórico fica. */
  console_removed?: boolean;
  owner_names?: string[];
};

type GameFilters = {
  q: string;
  status: string;
  console: string;
  platform: string;
  owner: string;
  genre: string;
};

const EMPTY_GAME_FILTERS: GameFilters = {
  q: '',
  status: '',
  console: '',
  platform: '',
  owner: '',
  genre: '',
};

const GAME_STATUS_FILTER_OPTIONS: [string, string][] = [
  ['published', 'Publicado'],
  ['draft', 'Rascunho'],
  ['pending', 'Pendente'],
  ['unpublished', 'Despublicado'],
  ['archived', 'Arquivado'],
];

function uniqueSorted(values: string[], currentValue: string): string[] {
  const set = new Set(values.map((v) => v.trim()).filter(Boolean));
  if (currentValue.trim()) set.add(currentValue.trim());
  return Array.from(set).sort((a, b) => a.localeCompare(b, 'pt-BR'));
}
export const EMPTY_GAME = { slug: '', title: '', short_description: '', description: '', cover_url: '', banner_url: '', trailer_url: '', trailer_licensed: false, age_rating: '',
  release_date: '', requirements: '', min_minutes: 10, max_minutes: 120, featured_manual: false, featured_rank: null as number | null, image_rights_notes: '', stream_rights_allowed: false, is_coming_soon: false, platform_codes: ['PS5'], genres: '' };
const LIC: Record<string, string> = { not_verified: 'Não verificada', pending: 'Pendente', authorized: 'Autorizada', denied: 'Negada' };

function optionalInt(value: unknown) {
  if (value === '' || value === null || value === undefined) return null;
  if (typeof value === 'string' && value.trim() === '') return null;
  return Number(value);
}

export function gameRegistrationBody(f: Record<string, unknown>) {
  return {
    ...f,
    short_description: String(f.short_description ?? ''),
    description: String(f.description ?? ''),
    requirements: String(f.requirements ?? ''),
    image_rights_notes: String(f.image_rights_notes ?? ''),
    age_rating: f.age_rating || null,
    release_date: f.release_date || null,
    cover_url: f.cover_url || null,
    banner_url: f.banner_url || null,
    trailer_url: f.trailer_url || null,
    trailer_licensed: Boolean(f.trailer_licensed),
    featured_manual: Boolean(f.featured_manual),
    featured_rank: optionalInt(f.featured_rank),
    stream_rights_allowed: Boolean(f.stream_rights_allowed),
    is_coming_soon: Boolean(f.is_coming_soon),
    min_minutes: Number(f.min_minutes),
    max_minutes: Number(f.max_minutes),
    platform_codes: Array.isArray(f.platform_codes) ? f.platform_codes : [],
    genres: String(f.genres ?? '').split(',').map((value) => value.trim()).filter(Boolean),
  };
}

/** Parâmetro "Direitos de imagem e licença" (padrão desligado): oculta os campos e a venda não exige licença. */
export function useImageRights() {
  return Boolean(useFeatures()?.game_image_rights_enabled);
}

export function GameRegistrationFields({
  f,
  set,
  owner = false,
  identityLocked = false,
  onTitleSelect,
  metadataPanel,
}: {
  f: Record<string, unknown>;
  set: (key: string, value: unknown) => void;
  owner?: boolean;
  identityLocked?: boolean;
  onTitleSelect?: (selection: TitleSelection) => void;
  metadataPanel?: React.ReactNode;
}) {
  const imageRights = useImageRights();
  const help = (text: string) => owner ? text : undefined;   // card 504: ajuda no cadastro do proprietário
  return <>
        {metadataPanel}
        <div className="grid3">
          <Field label="Título" help={help('Nome do jogo como aparece na PlayStation.')}><TitleCombobox disabled={identityLocked} maxLength={100} value={String(f.title)} onChange={(v) => set('title', v)} onSelect={onTitleSelect} /></Field>
          <Field label="Slug (URL)" help={help('Final do endereço da página do jogo; pode deixar em branco.')}><input disabled={identityLocked} maxLength={100} value={String(f.slug)} onChange={(e) => set('slug', e.target.value.toLowerCase().replace(/[^a-z0-9-]/g, '-'))} /></Field>
          <Field label="Frase de destaque" help={help('Uma linha curta que aparece no catálogo.')}><input maxLength={140} value={String(f.short_description)} onChange={(e) => set('short_description', e.target.value)} /></Field>
          <Field label="Capa (URL)" help={help('Endereço da imagem de capa.')}><input maxLength={500} value={String(f.cover_url)} onChange={(e) => set('cover_url', e.target.value)} /></Field>
          <Field label="Banner (URL)" help={help('Endereço da imagem larga do topo da página.')}><input maxLength={500} value={String(f.banner_url)} onChange={(e) => set('banner_url', e.target.value)} /></Field>
          <Field label="Trailer (URL)" help={help('Endereço do vídeo de apresentação.')}><input maxLength={500} value={String(f.trailer_url)} onChange={(e) => set('trailer_url', e.target.value)} /></Field>
          {!owner && <Field label="Plataformas" hint="Marque uma ou mais"><MultiSelect label="Plataformas" value={f.platform_codes as string[]} onChange={(v) => set('platform_codes', v)}
            options={['PS5', 'PS4', 'XBOX_SERIES', 'XBOX_ONE', 'SWITCH'].map((p) => ({ value: p, label: PLATFORM_SHORT[p] ?? p }))} /></Field>}
          <Field label="Gêneros (separados por vírgula)" help={help('Ex.: Ação, Corrida.')}><input maxLength={200} value={String(f.genres)} onChange={(e) => set('genres', e.target.value)} /></Field>
          <Field label="Classificação etária" help={help('Idade indicada para o jogo.')}><select value={String(f.age_rating)} onChange={(e) => set('age_rating', e.target.value)}><option value="">—</option>{['L', '10', '12', '14', '16', '18'].map((x) => <option key={x}>{x}</option>)}</select></Field>
          <DateFilter label="Lançamento" help={help('Data de lançamento do jogo.')} value={String(f.release_date)} onChange={(value) => set('release_date', value)} />
          <Field label="Duração mínima (min)" help={help('Menor sessão permitida neste jogo.')} error={Number(f.min_minutes) < 10 ? 'A duração mínima é de 10 minutos.' : undefined}><input type="number" min={10} step={1} value={String(f.min_minutes)} onChange={(e) => set('min_minutes', e.target.value.replace(/^-/, ''))} /></Field>
          <Field label="Duração máxima (min)" help={help('Maior sessão permitida neste jogo.')}><input type="number" min={1} step={1} value={String(f.max_minutes)} onChange={(e) => set('max_minutes', e.target.value.replace(/^-/, ''))} /></Field>
        </div>
        <Field label="Descrição" help={help('Texto sobre o jogo.')}><textarea maxLength={5000} value={String(f.description)} onChange={(e) => set('description', e.target.value)} /></Field>
        <Field label="Requisitos" help={help('O que o jogador precisa saber antes de jogar.')}><input maxLength={500} value={String(f.requirements)} onChange={(e) => set('requirements', e.target.value)} /></Field>
        {imageRights && <Field label="Direitos de imagem / observações" help={help('De onde vêm as imagens usadas.')}><input maxLength={500} value={String(f.image_rights_notes)} onChange={(e) => set('image_rights_notes', e.target.value)} /></Field>}
        {!owner && <div className="row">
          {imageRights && <label className={switchStyles.switchRow}><input type="checkbox" role="switch" className={`switch ${switchStyles.toggle}`} checked={!!f.trailer_licensed} onChange={(e) => set('trailer_licensed', e.target.checked)} />Trailer licenciado</label>}
          <label className={switchStyles.switchRow}><input type="checkbox" role="switch" className={`switch ${switchStyles.toggle}`} checked={!!f.stream_rights_allowed} onChange={(e) => set('stream_rights_allowed', e.target.checked)} />Transmissão pública autorizada</label>
          <label className={switchStyles.switchRow}><input type="checkbox" role="switch" className={`switch ${switchStyles.toggle}`} checked={!!f.featured_manual} onChange={(e) => set('featured_manual', e.target.checked)} />Destaque manual na home</label>
          <label className={switchStyles.switchRow} title="Publicado aparece no catálogo em tons de cinza com o selo Em breve, sem permitir reserva"><input type="checkbox" role="switch" className={`switch ${switchStyles.toggle}`} checked={!!f.is_coming_soon} onChange={(e) => set('is_coming_soon', e.target.checked)} />Em breve (vitrine, sem venda)</label>
        </div>}
  </>;
}

export function GameSummary({ game }: { game: Game }) {
  const imageRights = useImageRights();
  const shown = (value: unknown) => value == null || value === '' ? '—' : String(value);
  const yesNo = (value: unknown) => value ? 'Sim' : 'Não';
  const date = shown(game.release_date);
  const sections: { title: string; fields: [string, React.ReactNode][] }[] = [
    { title: 'Cadastro', fields: [
      ['Título', game.title], ['Slug', game.slug], ['Plataformas', game.platform_codes.map((p) => PLATFORM_SHORT[p] ?? p).join(', ') || '—'], ['Gêneros', game.genres.join(', ') || '—'],
      ['Classificação etária', shown(game.age_rating)], ['Lançamento', date === '—' ? date : date.split('-').reverse().join('/')],
      ['Frase de destaque', shown(game.short_description)], ['Descrição', shown(game.description)], ['Requisitos', shown(game.requirements)],
    ] },
    { title: 'Mídia e exibição', fields: [
      ['Capa', shown(game.cover_url)], ['Banner', shown(game.banner_url)], ['Trailer', shown(game.trailer_url)],
      ...(imageRights ? [['Trailer licenciado', yesNo(game.trailer_licensed)] as [string, React.ReactNode]] : []),
      ['Transmissão pública autorizada', yesNo(game.stream_rights_allowed)], ['Destaque manual na home', yesNo(game.featured_manual)], ['Em breve (vitrine)', yesNo(game.is_coming_soon)],
      ...(imageRights ? [['Direitos de imagem / observações', shown(game.image_rights_notes)] as [string, React.ReactNode]] : []),
    ] },
    { title: imageRights ? 'Reserva e licença comercial' : 'Reserva', fields: [
      ['Status', <StatusPill status={game.status} />], ['Demonstração', yesNo(game.is_demo)],
      ['Duração mínima (min)', shown(game.min_minutes)], ['Duração máxima (min)', shown(game.max_minutes)],
      ...(imageRights ? [['Licença comercial', LIC[game.commercial_license_status] ?? '—'],
        ['Documento de autorização', shown(game.commercial_license_doc_url)], ['Observações da licença', shown(game.commercial_license_notes)]] as [string, React.ReactNode][] : []),
    ] },
  ];
  return <div className="stack">{sections.map(({ title, fields }) => <section className="card" key={title}>
    <h3>{title}</h3><dl className="console-summary-grid">{fields.map(([label, value]) => <div key={label}><dt>{label}</dt><dd>{value}</dd></div>)}</dl>
  </section>)}</div>;
}

type CatalogSyncSummary = { source: string; read: number; inserted: number; updated: number; error: string | null };

function TitleCatalogSync() {
  const [busy, setBusy] = useState(false);
  const [summary, setSummary] = useState<CatalogSyncSummary | null>(null);
  const [error, setError] = useState('');
  const status = useApi<{ last_sync_at: string | null; complete: boolean | null }>('/admin/games/title-catalog/status');
  async function sync() {
    setBusy(true); setError(''); setSummary(null);
    try {
      setSummary(await post<CatalogSyncSummary>('/admin/games/title-catalog/sync'));
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : 'Não foi possível atualizar a lista.');
    } finally {
      setBusy(false);
      void status.reload();
    }
  }
  return <div className="stack">
    <div className="row"><BusyButton className="btn" busy={busy} busyLabel="Atualizando lista de jogos…" disabled={busy} onClick={sync}>
      Atualizar lista de jogos da PSN
    </BusyButton>
      {status.data && <span className="small muted">{status.data.last_sync_at
        ? `Última atualização: ${dateTime(status.data.last_sync_at)}${status.data.complete ? '' : ' (incompleta)'}`
        : 'Lista ainda não atualizada.'}</span>}
    </div>
    <div role="status" aria-live="polite">
      {busy && <p>A atualização pode levar alguns minutos. A lista atual continua disponível.</p>}
      {summary && <p>Fonte: {summary.source}. Lidos: {summary.read}. Inseridos: {summary.inserted}. Atualizados: {summary.updated}.
        {summary.error ? ` Atualização incompleta (${summary.error}). Os nomes já salvos foram preservados.` : ' Lista atualizada.'}</p>}
      {error && <p>{error}</p>}
    </div>
  </div>;
}

type MetaState =
  | { status: 'idle' }
  | { status: 'loading'; title: string }
  | { status: 'found'; meta: TitleMetadataResponse; applied: AutofillFieldKey[]; skipped: AutofillFieldKey[] }
  | { status: 'not_found'; title: string }
  | { status: 'error'; title: string; kind: 'rate_limited' | 'unconfigured' | 'unavailable'; message: string };

export default function Games() {
  const { me } = useAuth();
  const list = useApi<Game[]>('/admin/games', 5000);
  const imageRights = useImageRights();
  const [f, setF] = useState<Record<string, unknown>>(EMPTY_GAME);
  const [editing, setEditing] = useState<string | null>(null);
  const [formOpen, setFormOpen] = useState(false);
  const { isActing, act } = useActing();
  const [viewing, setViewing] = useState<Game | null>(null);
  const [lic, setLic] = useState({ status: 'pending', doc_url: '', notes: '' });
  const { run, msg, busy } = useAction();
  const deletion = useDelete();
  const [requestedGame, setRequestedGame] = useState<string | null>(null);
  const [filters, setFilters] = useState<GameFilters>(EMPTY_GAME_FILTERS);
  const [filtersHydrated, setFiltersHydrated] = useState(false);
  const [metaState, setMetaState] = useState<MetaState>({ status: 'idle' });
  const [coverPreviewBroken, setCoverPreviewBroken] = useState(false);
  const manualFieldsRef = useRef<Set<string>>(new Set());
  const autofilledFieldsRef = useRef<Set<string>>(new Set());
  const formRef = useRef<Record<string, unknown>>(EMPTY_GAME);
  const metaSeqRef = useRef(0);
  const metaTimerRef = useRef<number | null>(null);
  const metaAbortRef = useRef<AbortController | null>(null);

  function commitForm(nextForm: Record<string, unknown>) {
    formRef.current = nextForm;
    setF(nextForm);
  }

  function cancelMetadataLookup() {
    if (metaTimerRef.current !== null) {
      window.clearTimeout(metaTimerRef.current);
      metaTimerRef.current = null;
    }
    if (metaAbortRef.current) {
      metaAbortRef.current.abort();
      metaAbortRef.current = null;
    }
    metaSeqRef.current += 1;
  }

  function resetMetadataState() {
    cancelMetadataLookup();
    manualFieldsRef.current = new Set();
    autofilledFieldsRef.current = new Set();
    setMetaState({ status: 'idle' });
    setCoverPreviewBroken(false);
  }

  useEffect(() => () => cancelMetadataLookup(), []);

  const set = (k: string, v: unknown) => {
    manualFieldsRef.current.add(k);
    commitForm({ ...formRef.current, [k]: v });
  };

  function requestMetadata(rawTitle: string) {
    if (editing) return;
    const cleanTitle = rawTitle.trim();
    if (!cleanTitle) return;
    cancelMetadataLookup();
    // Ao trocar de jogo, limpa imediatamente dados automáticos anteriores (sem tocar nos editados à mão).
    const cleared = clearAutofilledFields(
      formRef.current,
      autofilledFieldsRef.current,
      manualFieldsRef.current,
      EMPTY_GAME,
    );
    autofilledFieldsRef.current = cleared.nextAutofilledKeys;
    commitForm(cleared.nextForm);
    setCoverPreviewBroken(false);
    setMetaState({ status: 'loading', title: cleanTitle });
    const seq = ++metaSeqRef.current;

    metaTimerRef.current = window.setTimeout(async () => {
      metaTimerRef.current = null;
      if (seq !== metaSeqRef.current) return;
      const controller = new AbortController();
      metaAbortRef.current = controller;
      const timeoutId = window.setTimeout(() => controller.abort(), 10_000);
      try {
        const meta = await api<TitleMetadataResponse>(
          `/admin/games/title-metadata?title=${encodeURIComponent(cleanTitle)}&source=igdb`,
          { signal: controller.signal },
        );
        if (seq !== metaSeqRef.current || controller.signal.aborted) return;
        if (!meta.found) {
          setMetaState({ status: 'not_found', title: cleanTitle });
          return;
        }
        const result = applyIgdbMetadata(
          formRef.current,
          meta,
          manualFieldsRef.current,
          autofilledFieldsRef.current,
          EMPTY_GAME,
        );
        autofilledFieldsRef.current = result.nextAutofilledKeys;
        manualFieldsRef.current = result.nextManualKeys;
        commitForm(result.nextForm);
        setMetaState({ status: 'found', meta, applied: result.appliedFields, skipped: result.skippedManualFields });
      } catch (err) {
        if (seq !== metaSeqRef.current) return;
        const formatted = formatMetadataError(err);
        setMetaState({ status: 'error', title: cleanTitle, ...formatted });
      } finally {
        window.clearTimeout(timeoutId);
        if (metaAbortRef.current === controller) metaAbortRef.current = null;
      }
    }, 150);
  }

  function applySkippedManualFields() {
    if (metaState.status !== 'found') return;
    const result = applyIgdbMetadata(
      formRef.current,
      metaState.meta,
      manualFieldsRef.current,
      autofilledFieldsRef.current,
      EMPTY_GAME,
      { forceOverwriteManual: true },
    );
    autofilledFieldsRef.current = result.nextAutofilledKeys;
    manualFieldsRef.current = result.nextManualKeys;
    commitForm(result.nextForm);
    setMetaState({ ...metaState, applied: result.appliedFields, skipped: [] });
  }

  function clearAutofillNow() {
    cancelMetadataLookup();
    const cleared = clearAutofilledFields(
      formRef.current,
      autofilledFieldsRef.current,
      manualFieldsRef.current,
      EMPTY_GAME,
    );
    autofilledFieldsRef.current = cleared.nextAutofilledKeys;
    commitForm(cleared.nextForm);
    setMetaState({ status: 'idle' });
    setCoverPreviewBroken(false);
  }

  function openNewGameModal() {
    resetMetadataState();
    setEditing(null);
    commitForm(EMPTY_GAME);
    setFormOpen(true);
  }

  function closeFormModal() {
    cancelMetadataLookup();
    setFormOpen(false);
  }

  function edit(g: Game) {
    resetMetadataState();
    setEditing(g.id);
    setFormOpen(true);
    setLic({ status: g.commercial_license_status, doc_url: String(g.commercial_license_doc_url ?? ''), notes: String(g.commercial_license_notes ?? '') });
    commitForm({
      ...EMPTY_GAME,
      ...Object.fromEntries(Object.entries(g).filter(([k]) => k in EMPTY_GAME).map(([k, v]) => [
        k,
        typeof EMPTY_GAME[k as keyof typeof EMPTY_GAME] === 'string' ? (v ?? '') : v,
      ])),
      genres: g.genres.join(', '),
      platform_codes: g.platform_codes,
    });
  }
  useEffect(() => {
    const sp = new URLSearchParams(window.location.search);
    setRequestedGame(sp.get('jogo'));
    setFilters({
      q: sp.get('q') ?? '',
      status: sp.get('status') ?? '',
      console: sp.get('console') ?? '',
      platform: sp.get('sistema') ?? '',
      owner: sp.get('proprietario') ?? '',
      genre: sp.get('genero') ?? '',
    });
    setFiltersHydrated(true);
  }, []);
  useEffect(() => {
    if (!filtersHydrated) return;
    const sp = new URLSearchParams(window.location.search);
    const entries: [string, string][] = [
      ['q', filters.q.trim()],
      ['status', filters.status],
      ['console', filters.console],
      ['sistema', filters.platform],
      ['proprietario', filters.owner],
      ['genero', filters.genre],
    ];
    for (const [key, value] of entries) {
      if (value) sp.set(key, value);
      else sp.delete(key);
    }
    const nextSearch = sp.toString();
    if (window.location.search.slice(1) !== nextSearch) {
      window.history.replaceState(null, '', nextSearch ? `${window.location.pathname}?${nextSearch}` : window.location.pathname);
    }
  }, [filters, filtersHydrated]);
  useEffect(() => {
    if (!requestedGame || !list.data) return;
    const game = list.data.find((item) => item.id === requestedGame);
    if (game) edit(game);
    setRequestedGame(null);
  }, [requestedGame, list.data]);

  const visible = useMemo(() => list.data?.filter((g) => !g.console_removed) ?? null, [list.data]);
  const consoleOptions = useMemo(
    () => uniqueSorted((visible ?? []).flatMap((g) => g.console_names ?? []), filters.console),
    [visible, filters.console],
  );
  const platformOptions = useMemo(
    () => uniqueSorted((visible ?? []).flatMap((g) => g.platform_codes ?? []), filters.platform),
    [visible, filters.platform],
  );
  const ownerOptions = useMemo(
    () => uniqueSorted((visible ?? []).flatMap((g) => g.owner_names ?? []), filters.owner),
    [visible, filters.owner],
  );
  const genreOptions = useMemo(
    () => uniqueSorted((visible ?? []).flatMap((g) => g.genres ?? []), filters.genre),
    [visible, filters.genre],
  );

  const hasActiveFilters = Boolean(
    filters.q.trim() || filters.status || filters.console || filters.platform || filters.owner || filters.genre,
  );

  const filteredGames = useMemo(() => {
    if (!visible) return null;
    const query = filters.q.trim().toLocaleLowerCase('pt-BR');
    return visible.filter((g) => {
      if (query && !g.title.toLocaleLowerCase('pt-BR').includes(query)) return false;
      if (filters.status) {
        if (filters.status === 'pending') {
          if (g.status !== 'pending' && g.commercial_license_status !== 'pending') return false;
        } else if (g.status !== filters.status) {
          return false;
        }
      }
      if (filters.console && !(g.console_names ?? []).includes(filters.console)) return false;
      if (filters.platform && !g.platform_codes.includes(filters.platform)) return false;
      if (filters.owner && !(g.owner_names ?? []).includes(filters.owner)) return false;
      if (filters.genre && !g.genres.includes(filters.genre)) return false;
      return true;
    });
  }, [visible, filters]);

  const resultsLabel = useMemo(() => {
    if (!visible || !filteredGames) return '';
    if (hasActiveFilters) {
      return `Exibindo ${filteredGames.length} de ${visible.length} ${visible.length === 1 ? 'jogo' : 'jogos'}`;
    }
    return `${visible.length} ${visible.length === 1 ? 'jogo cadastrado' : 'jogos cadastrados'}`;
  }, [visible, filteredGames, hasActiveFilters]);
  const gamePage = useClientPage(filteredGames, JSON.stringify(filters));
  const metadataPanel = !editing ? (() => {
    const currentTitle = String(f.title ?? '').trim();
    if (metaState.status === 'loading') {
      return (
        <div className={styles.metaPanel} data-tone="loading" role="status" aria-live="polite">
          <div className={styles.metaRow}>
            <div className={styles.metaMain}>
              <Loader2 className="spin" size={18} aria-hidden />
              <div className={styles.metaCopy}>
                <div className={styles.metaTitleLine}>Buscando metadados no IGDB para “{metaState.title}”…</div>
                <p className={styles.metaSub}>Você pode continuar editando qualquer campo manualmente enquanto a consulta termina.</p>
              </div>
            </div>
          </div>
        </div>
      );
    }
    if (metaState.status === 'found') {
      const { meta, applied, skipped } = metaState;
      const coverUrl = typeof f.cover_url === 'string' && f.cover_url ? f.cover_url : '';
      const translationNotice = descriptionTranslationNotice(meta);
      return (
        <div className={styles.metaPanel} data-tone="found" role="status" aria-live="polite">
          <div className={styles.metaRow}>
            <div className={styles.metaMain}>
              {coverUrl && !coverPreviewBroken && (
                <img
                  src={coverUrl}
                  alt={`Capa sugerida para ${meta.title || meta.igdb_name || 'jogo'}`}
                  className={styles.metaCover}
                  referrerPolicy="no-referrer"
                  onError={() => setCoverPreviewBroken(true)}
                />
              )}
              <div className={styles.metaCopy}>
                <div className={styles.metaTitleLine}>
                  <Sparkles size={15} aria-hidden />
                  <span>Metadados do IGDB aplicados</span>
                  <span className="pill purple">IGDB #{meta.external_id}</span>
                  {meta.source_url && (
                    <a className={styles.metaLink} href={meta.source_url} target="_blank" rel="noopener noreferrer">
                      Ver fonte <ExternalLink size={12} aria-hidden />
                    </a>
                  )}
                </div>
                <p className={styles.metaSub}>
                  {applied.length
                    ? `Campos preenchidos: ${applied.map((k) => AUTOFILL_FIELD_LABELS[k]).join(', ')}.`
                    : 'Nenhum campo novo foi alterado (campos manuais preservados).'}
                </p>
                <div className={styles.metaRights}>
                  <ShieldCheck size={14} aria-hidden />
                  <span>{meta.rights_notice || 'Confira direitos de imagem e trailer antes de publicar. Duração e opções comerciais não são preenchidas automaticamente.'}</span>
                </div>
              </div>
            </div>
            <div className={styles.metaActions}>
              <button type="button" className="btn sm" onClick={clearAutofillNow}>
                <RotateCcw size={13} aria-hidden /> Limpar preenchimento
              </button>
            </div>
          </div>
          {skipped.length > 0 && (
            <div className={styles.metaSkipped}>
              <span>Campos editados manualmente foram preservados: {skipped.map((k) => AUTOFILL_FIELD_LABELS[k]).join(', ')}.</span>
              <button type="button" className="btn sm" onClick={applySkippedManualFields}>
                Aplicar também nestes campos
              </button>
            </div>
          )}
          {translationNotice && <Alert inline kind="warn">{translationNotice}</Alert>}
        </div>
      );
    }
    if (metaState.status === 'not_found') {
      return (
        <div className={styles.metaPanel} data-tone="warn" role="status" aria-live="polite">
          <div className={styles.metaRow}>
            <div className={styles.metaMain}>
              <AlertTriangle size={16} aria-hidden />
              <div className={styles.metaCopy}>
                <div className={styles.metaTitleLine}>Nenhum resultado encontrado no IGDB para “{metaState.title}”</div>
                <p className={styles.metaSub}>Os campos automáticos anteriores foram limpos. Preencha os dados manualmente.</p>
              </div>
            </div>
            {currentTitle.length >= 2 && (
              <button type="button" className="btn sm" onClick={() => requestMetadata(currentTitle)}>Buscar novamente</button>
            )}
          </div>
        </div>
      );
    }
    if (metaState.status === 'error') {
      return (
        <div className={styles.metaPanel} data-tone="warn" role="alert">
          <div className={styles.metaRow}>
            <div className={styles.metaMain}>
              <AlertTriangle size={16} aria-hidden />
              <div className={styles.metaCopy}>
                <div className={styles.metaTitleLine}>Consulta ao IGDB indisponível</div>
                <p className={styles.metaSub}>{metaState.message}</p>
              </div>
            </div>
            {currentTitle.length >= 2 && (
              <button type="button" className="btn sm" onClick={() => requestMetadata(currentTitle)}>Tentar novamente</button>
            )}
          </div>
        </div>
      );
    }
    return (
      <div className={styles.metaPanel}>
        <div className={styles.metaRow}>
          <div className={styles.metaMain}>
            <Sparkles size={15} aria-hidden />
            <div className={styles.metaCopy}>
              <div className={styles.metaTitleLine}>Preenchimento automático via IGDB</div>
              <p className={styles.metaSub}>Selecione um título na lista para preencher os metadados automaticamente, ou digite e preencha manualmente.</p>
            </div>
          </div>
          {currentTitle.length >= 2 && (
            <button type="button" className="btn sm" onClick={() => requestMetadata(currentTitle)}>Buscar no IGDB</button>
          )}
        </div>
      </div>
    );
  })() : undefined;

  return (
    <div className="stack">
      <AdminHeader eyebrow="Catálogo" title="Jogos" subtitle={imageRights ? 'Cadastro independente de consoles. Venda real exige licença comercial autorizada.'
        : 'Cadastro independente de consoles. Direitos de imagem e licença comercial desligados em Parâmetros: a venda não exige licença.'} />
      {msg}
      {deletion.dialog}
      {me?.roles.includes('superadmin') && <TitleCatalogSync />}
      <div><button className="btn primary" onClick={openNewGameModal}>Novo cadastro</button></div>
      {formOpen && <Modal title={editing ? 'Editar jogo' : 'Novo jogo'} onClose={closeFormModal}>
      <div className="stack">
        <GameRegistrationFields
          f={f}
          set={set}
          onTitleSelect={!editing ? (sel) => requestMetadata(sel.title) : undefined}
          metadataPanel={metadataPanel}
        />
        <div className="row">
          <BusyButton shared className="btn primary" busy={busy} busyLabel="Salvando…" disabled={busy} onClick={() => run(async () => {
            need((f.platform_codes as string[]).length, 'Marque pelo menos uma plataforma.');
            const body = gameRegistrationBody(f);
            need(Number.isInteger(body.min_minutes) && Number.isInteger(body.max_minutes) && body.min_minutes >= 10 && body.max_minutes >= body.min_minutes,
              'Use minutos inteiros positivos. A duração máxima deve ser igual ou maior que a mínima.');
            if (editing) await patch(`/admin/games/${editing}`, body);
            else await post('/admin/games', body);
            list.reload(); setFormOpen(false);
          }, editing ? 'Jogo atualizado.' : 'Jogo criado como rascunho.')}>{editing ? 'Salvar' : 'Cadastrar'}</BusyButton>
        </div>
      </div>
      {editing && imageRights && <section className="stack"><h2>Licenciamento comercial</h2>
        <div className="grid3"><Field label="Situação"><select value={lic.status} onChange={(e) => setLic({ ...lic, status: e.target.value })}>{Object.entries(LIC).map(([k, v]) => <option key={k} value={k}>{v}</option>)}</select></Field>
          <Field label="Documento de autorização (URL)"><input maxLength={500} value={lic.doc_url} onChange={(e) => setLic({ ...lic, doc_url: e.target.value })} /></Field>
          <Field label="Observações"><input maxLength={500} value={lic.notes} onChange={(e) => setLic({ ...lic, notes: e.target.value })} /></Field></div>
        <BusyButton className="btn" busy={isActing('license')} busyLabel="Registrando…" onClick={() => void act('license', () => run(async () => { await post(`/admin/games/${editing}/license`, { ...lic, doc_url: lic.doc_url || null }); list.reload(); }, 'Licença atualizada.'))}>Registrar</BusyButton></section>}
      </Modal>}
      {viewing && <Modal title={viewing.title} onClose={() => setViewing(null)} allowEscape>
        <GameSummary game={viewing} />
      </Modal>}
      <form className="card stack games-filters" role="search" aria-label="Filtrar jogos" onSubmit={(e) => e.preventDefault()}>
        <div className="games-filter-grid">
          <Field label="Buscar por título">
            <input type="search" placeholder="Título do jogo…" value={filters.q} onChange={(e) => setFilters({ ...filters, q: e.target.value })} />
          </Field>
          <Field label="Status">
            <select value={filters.status} onChange={(e) => setFilters({ ...filters, status: e.target.value })}>
              <option value="">Todos</option>
              {GAME_STATUS_FILTER_OPTIONS.map(([value, label]) => <option key={value} value={value}>{label}</option>)}
            </select>
          </Field>
          <Field label="Console">
            <select value={filters.console} onChange={(e) => setFilters({ ...filters, console: e.target.value })}>
              <option value="">Todos</option>
              {consoleOptions.map((name) => <option key={name} value={name}>{name}</option>)}
            </select>
          </Field>
          <Field label="Sistema">
            <select value={filters.platform} onChange={(e) => setFilters({ ...filters, platform: e.target.value })}>
              <option value="">Todos</option>
              {platformOptions.map((code) => <option key={code} value={code}>{PLATFORM_SHORT[code] ?? code}</option>)}
            </select>
          </Field>
          <Field label="Proprietário">
            <select value={filters.owner} onChange={(e) => setFilters({ ...filters, owner: e.target.value })}>
              <option value="">Todos</option>
              {ownerOptions.map((owner) => <option key={owner} value={owner}>{owner}</option>)}
            </select>
          </Field>
          <Field label="Etiqueta / gênero">
            <select value={filters.genre} onChange={(e) => setFilters({ ...filters, genre: e.target.value })}>
              <option value="">Todas</option>
              {genreOptions.map((genre) => <option key={genre} value={genre}>{genre}</option>)}
            </select>
          </Field>
        </div>
        <div className="row">
          <button type="button" className="btn" onClick={() => setFilters(EMPTY_GAME_FILTERS)}>Limpar filtros</button>
        </div>
      </form>
      <section className="card">
        <div className="spread" style={{ flexWrap: 'wrap', gap: 8, marginBottom: 10 }}>
          <h2 style={{ margin: 0 }}>Jogos cadastrados</h2>
          {resultsLabel && <p className="small muted" role="status" aria-live="polite" style={{ margin: 0 }}>{resultsLabel}</p>}
        </div>
        <DataTable limit={PAGE_SIZE} rows={gamePage.rows} error={list.error?.message} empty={hasActiveFilters ? 'Nenhum jogo encontrado para os filtros aplicados.' : 'Nenhum jogo cadastrado.'} cols={[['Jogo', (g) => g.title], ['Console', (g) => g.console_names?.join(', ') || '—'],
        ['Plataformas', (g) => g.platform_codes.map((p) => PLATFORM_SHORT[p] ?? p).join(', ')], ['Status', (g) => <StatusPill status={g.status} />],
        ...(imageRights ? [['Licença', (g: Game) => LIC[g.commercial_license_status]] as [string, (g: Game) => React.ReactNode]] : []),
        ['Demo', (g) => (g.is_demo ? 'sim' : 'não')], ['Em breve', (g) => (g.is_coming_soon ? <span className="pill amber">em breve</span> : 'não')],
        ['Ações', (g) => <DropdownActions label={`Ações de ${g.title}`} actions={[
          { id: 'view', label: 'Ver', execute: () => setViewing(g) },
          { id: 'edit', label: 'Editar', execute: () => edit(g) },
          ...(g.status !== 'published' ? [{ id: 'publish', label: 'Publicar', execute: () => run(async () => { await patch(`/admin/games/${g.id}`, { status: 'published' }); list.reload(); }, 'Publicado.') }]
            : [{ id: 'unpublish', label: 'Despublicar', execute: () => run(async () => { await patch(`/admin/games/${g.id}`, { status: 'unpublished', resolution: 'keep_existing' }); list.reload(); }, 'Despublicado (reservas mantidas).') }]),
          { id: 'delete', label: 'Excluir', danger: true, execute: () => deletion.remove(`/admin/games/${g.id}`, `Excluir ${g.title}?`, (request) => run(async () => { await request(); list.reload(); }, 'Jogo excluído.')) },
        ]} />]]} /><Pager list={gamePage} /></section>
    </div>
  );
}
