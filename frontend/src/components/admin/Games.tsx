'use client';
import DateFilter from '@/components/DateFilter';
import switchStyles from '@/app/configuracoes/settings.module.css';
import { useEffect, useState } from 'react';
import { Field, Modal, StatusPill } from '@/components/ui';
import AdminHeader from './AdminHeader';
import TitleCombobox from '@/components/TitleCombobox';
import { patch, post } from '@/lib/api';
import { useApi } from '@/lib/hooks';
import { useAuth } from '@/lib/auth';
import { useFeatures } from '@/lib/features';
import { DataTable, MultiSelect, need, useAction, useDelete } from './common';

export type Game = Record<string, unknown> & { id: string; slug: string; title: string; status: string; commercial_license_status: string; platform_codes: string[]; genres: string[] };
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

export function GameRegistrationFields({ f, set, owner = false, identityLocked = false }: { f: Record<string, unknown>; set: (key: string, value: unknown) => void; owner?: boolean; identityLocked?: boolean }) {
  const imageRights = useImageRights();
  return <>
        <div className="grid3">
          <Field label="Título"><TitleCombobox disabled={identityLocked} maxLength={100} value={String(f.title)} onChange={(v) => set('title', v)} /></Field>
          <Field label="Slug (URL)"><input disabled={identityLocked} maxLength={100} value={String(f.slug)} onChange={(e) => set('slug', e.target.value.toLowerCase().replace(/[^a-z0-9-]/g, '-'))} /></Field>
          <Field label="Frase de destaque"><input maxLength={140} value={String(f.short_description)} onChange={(e) => set('short_description', e.target.value)} /></Field>
          <Field label="Capa (URL)"><input maxLength={500} value={String(f.cover_url)} onChange={(e) => set('cover_url', e.target.value)} /></Field>
          <Field label="Banner (URL)"><input maxLength={500} value={String(f.banner_url)} onChange={(e) => set('banner_url', e.target.value)} /></Field>
          <Field label="Trailer (URL)"><input maxLength={500} value={String(f.trailer_url)} onChange={(e) => set('trailer_url', e.target.value)} /></Field>
          {!owner && <Field label="Plataformas" hint="Marque uma ou mais"><MultiSelect label="Plataformas" value={f.platform_codes as string[]} onChange={(v) => set('platform_codes', v)}
            options={['PS5', 'PS4', 'XBOX_SERIES', 'XBOX_ONE', 'SWITCH'].map((p) => ({ value: p, label: p }))} /></Field>}
          <Field label="Gêneros (separados por vírgula)"><input maxLength={200} value={String(f.genres)} onChange={(e) => set('genres', e.target.value)} /></Field>
          <Field label="Classificação etária"><select value={String(f.age_rating)} onChange={(e) => set('age_rating', e.target.value)}><option value="">—</option>{['L', '10', '12', '14', '16', '18'].map((x) => <option key={x}>{x}</option>)}</select></Field>
          <DateFilter label="Lançamento" value={String(f.release_date)} onChange={(value) => set('release_date', value)} />
          <Field label="Duração mínima (min)" error={Number(f.min_minutes) < 10 ? 'A duração mínima é de 10 minutos.' : undefined}><input type="number" min={10} step={1} value={String(f.min_minutes)} onChange={(e) => set('min_minutes', e.target.value.replace(/^-/, ''))} /></Field>
          <Field label="Duração máxima (min)"><input type="number" min={1} step={1} value={String(f.max_minutes)} onChange={(e) => set('max_minutes', e.target.value.replace(/^-/, ''))} /></Field>
        </div>
        <Field label="Descrição"><textarea maxLength={5000} value={String(f.description)} onChange={(e) => set('description', e.target.value)} /></Field>
        <Field label="Requisitos"><input maxLength={500} value={String(f.requirements)} onChange={(e) => set('requirements', e.target.value)} /></Field>
        {imageRights && <Field label="Direitos de imagem / observações"><input maxLength={500} value={String(f.image_rights_notes)} onChange={(e) => set('image_rights_notes', e.target.value)} /></Field>}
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
      ['Título', game.title], ['Slug', game.slug], ['Plataformas', game.platform_codes.join(', ') || '—'], ['Gêneros', game.genres.join(', ') || '—'],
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
  async function sync() {
    setBusy(true); setError(''); setSummary(null);
    try {
      setSummary(await post<CatalogSyncSummary>('/admin/games/title-catalog/sync'));
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : 'Não foi possível atualizar a lista.');
    } finally {
      setBusy(false);
    }
  }
  return <div className="stack">
    <div><button className="btn" disabled={busy} onClick={sync}>
      {busy ? 'Atualizando lista de jogos…' : 'Atualizar lista de jogos da PSN'}
    </button></div>
    <div role="status" aria-live="polite">
      {busy && <p>A atualização pode levar alguns minutos. A lista atual continua disponível.</p>}
      {summary && <p>Fonte: {summary.source}. Lidos: {summary.read}. Inseridos: {summary.inserted}. Atualizados: {summary.updated}.
        {summary.error ? ` Atualização incompleta (${summary.error}). Os nomes já salvos foram preservados.` : ' Lista atualizada.'}</p>}
      {error && <p>{error}</p>}
    </div>
  </div>;
}

export default function Games() {
  const { me } = useAuth();
  const list = useApi<Game[]>('/admin/games', 5000);
  const imageRights = useImageRights();
  const [f, setF] = useState<Record<string, unknown>>(EMPTY_GAME);
  const [editing, setEditing] = useState<string | null>(null);
  const [formOpen, setFormOpen] = useState(false);
  const [viewing, setViewing] = useState<Game | null>(null);
  const [lic, setLic] = useState({ status: 'pending', doc_url: '', notes: '' });
  const { run, msg, busy } = useAction();
  const deletion = useDelete();
  const [requestedGame, setRequestedGame] = useState<string | null>(null);
  const set = (k: string, v: unknown) => setF({ ...f, [k]: v });
  function edit(g: Game) {
    setEditing(g.id);
    setFormOpen(true);
    setLic({ status: g.commercial_license_status, doc_url: String(g.commercial_license_doc_url ?? ''), notes: String(g.commercial_license_notes ?? '') });
    setF({
      ...EMPTY_GAME,
      ...Object.fromEntries(Object.entries(g).filter(([k]) => k in EMPTY_GAME).map(([k, v]) => [
        k,
        typeof EMPTY_GAME[k as keyof typeof EMPTY_GAME] === 'string' ? (v ?? '') : v,
      ])),
      genres: g.genres.join(', '),
      platform_codes: g.platform_codes,
    });
  }
  useEffect(() => { setRequestedGame(new URLSearchParams(window.location.search).get('jogo')); }, []);
  useEffect(() => {
    if (!requestedGame || !list.data) return;
    const game = list.data.find((item) => item.id === requestedGame);
    if (game) edit(game);
    setRequestedGame(null);
  }, [requestedGame, list.data]);
  return (
    <div className="stack">
      <AdminHeader eyebrow="Catálogo" title="Jogos" subtitle={imageRights ? 'Cadastro independente de consoles. Venda real exige licença comercial autorizada.'
        : 'Cadastro independente de consoles. Direitos de imagem e licença comercial desligados em Parâmetros: a venda não exige licença.'} />
      {msg}
      {deletion.dialog}
      {me?.roles.includes('superadmin') && <TitleCatalogSync />}
      <div><button className="btn primary" onClick={() => { setEditing(null); setF(EMPTY_GAME); setFormOpen(true); }}>Novo cadastro</button></div>
      {formOpen && <Modal title={editing ? 'Editar jogo' : 'Novo jogo'} onClose={() => setFormOpen(false)}>
      <div className="stack">
        <GameRegistrationFields f={f} set={set} />
        <div className="row">
          <button className="btn primary" disabled={busy} onClick={() => run(async () => {
            need((f.platform_codes as string[]).length, 'Marque pelo menos uma plataforma.');
            const body = gameRegistrationBody(f);
            need(Number.isInteger(body.min_minutes) && Number.isInteger(body.max_minutes) && body.min_minutes >= 10 && body.max_minutes >= body.min_minutes,
              'Use minutos inteiros positivos. A duração máxima deve ser igual ou maior que a mínima.');
            if (editing) await patch(`/admin/games/${editing}`, body);
            else await post('/admin/games', body);
            list.reload(); setFormOpen(false);
          }, editing ? 'Jogo atualizado.' : 'Jogo criado como rascunho.')}>{editing ? 'Salvar' : 'Cadastrar'}</button>
        </div>
      </div>
      {editing && imageRights && <section className="stack"><h2>Licenciamento comercial</h2>
        <div className="grid3"><Field label="Situação"><select value={lic.status} onChange={(e) => setLic({ ...lic, status: e.target.value })}>{Object.entries(LIC).map(([k, v]) => <option key={k} value={k}>{v}</option>)}</select></Field>
          <Field label="Documento de autorização (URL)"><input maxLength={500} value={lic.doc_url} onChange={(e) => setLic({ ...lic, doc_url: e.target.value })} /></Field>
          <Field label="Observações"><input maxLength={500} value={lic.notes} onChange={(e) => setLic({ ...lic, notes: e.target.value })} /></Field></div>
        <button className="btn" onClick={() => run(async () => { await post(`/admin/games/${editing}/license`, { ...lic, doc_url: lic.doc_url || null }); list.reload(); }, 'Licença atualizada.')}>Registrar</button></section>}
      </Modal>}
      {viewing && <Modal title={viewing.title} onClose={() => setViewing(null)} allowEscape>
        <GameSummary game={viewing} />
      </Modal>}
      <section className="card"><h2>Jogos cadastrados</h2><DataTable limit={5} rows={list.data} error={list.error?.message} cols={[['Jogo', (g) => g.title],
        ['Plataformas', (g) => g.platform_codes.join(', ')], ['Status', (g) => <StatusPill status={g.status} />],
        ...(imageRights ? [['Licença', (g: Game) => LIC[g.commercial_license_status]] as [string, (g: Game) => React.ReactNode]] : []),
        ['Demo', (g) => (g.is_demo ? 'sim' : 'não')], ['Em breve', (g) => (g.is_coming_soon ? <span className="pill amber">em breve</span> : 'não')],
        ['Ações', (g) => <div className="row">
          <button className="btn sm" onClick={() => setViewing(g)}>Ver</button>
          <button className="btn sm" onClick={() => edit(g)}>Editar</button>
          <button className="btn sm danger" onClick={() => deletion.remove(`/admin/games/${g.id}`, `Excluir ${g.title}?`,
            (request) => run(async () => { await request(); list.reload(); }, 'Jogo excluído.'))}>Excluir</button>
          {g.status !== 'published'
          ? <button className="btn sm primary" onClick={() => run(async () => { await patch(`/admin/games/${g.id}`, { status: 'published' }); list.reload(); }, 'Publicado.')}>Publicar</button>
          : <button className="btn sm" onClick={() => run(async () => { await patch(`/admin/games/${g.id}`, { status: 'unpublished', resolution: 'keep_existing' }); list.reload(); }, 'Despublicado (reservas mantidas).')}>Despublicar</button>}</div>]]} /></section>
    </div>
  );
}
