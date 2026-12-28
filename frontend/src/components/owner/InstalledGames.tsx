'use client';
import { useEffect, useId, useRef, useState } from 'react';
import { Gamepad2, PackagePlus, RefreshCw } from 'lucide-react';
import { Alert, Field, Modal } from '@/components/ui';
import TitleCombobox from '@/components/TitleCombobox';
import { api, post } from '@/lib/api';
import { applyIgdbMetadata, AUTOFILL_FIELD_KEYS, descriptionTranslationNotice, type TitleMetadataResponse } from '@/lib/gameMetadataAutofill';
import { EMPTY_GAME, gameRegistrationBody } from '@/components/admin/Games';
import { dateTime } from '@/lib/format';
import { useAction } from '@/components/admin/common';
import { BusyButton } from '@/components/busy/Busy';
import { useActing } from '@/components/busy/useActing';

export type PendingInstalledGame = {
  code: string;
  reason: 'unknown' | 'ambiguous' | 'unpublished' | string;
  name?: string;
  cover_url?: string | null;
};

export type Inventory = {
  metadata_pending?: boolean;
  result: 'success' | 'empty' | 'unavailable' | 'invalid' | 'incomplete' | string;
  reason?: string;
  captured_at?: string; expires_at?: string; refresh_after?: string; psn_account_id?: string;
  games: { id: string; title: string; status?: string; detected?: boolean }[];
  pending: PendingInstalledGame[];
};
export type Scope = 'admin' | 'owner';

const REASON: Record<string, string> = {
  unknown: 'sem cadastro no sistema', ambiguous: 'mais de um jogo possível', unpublished: 'jogo ainda não publicado',
};

/** A lista de jogos vale 5 minutos; depois disso o vínculo e a reserva exigem atualizar. */
export function inventoryExpired(inv: Inventory | null | undefined, now = Date.now()): boolean {
  return Boolean(inv) && (inv as Inventory).result === 'success' && Boolean((inv as Inventory).expires_at) && Date.parse((inv as Inventory).expires_at as string) <= now;
}

/** Texto simples por resultado: vazio, indisponível e inválido nunca liberam o catálogo. */
export function inventoryNotice(inv: Inventory, now = Date.now()): string | null {
  if (inventoryExpired(inv, now)) return 'A lista de jogos expirou. Atualize a lista.';
  switch (inv.result) {
    case 'success': return inv.games.length === 0 ? 'Nenhum dos jogos instalados neste PS5 está no catálogo ainda.' : null;
    case 'empty': return 'Nenhum jogo instalado foi encontrado neste PS5.';
    case 'unavailable': return ({
      sony_unavailable: 'Sony indisponível no momento. Tente atualizar os jogos instalados em instantes.',
      link_expired: 'O vínculo do PS App venceu. Vincule o PlayStation App novamente antes de atualizar os jogos.',
      agent_unavailable: 'O agente está fora ou não respondeu. Confira a conexão do agente e tente atualizar novamente.',
      cooldown: 'Aguarde: a Sony limitou as consultas. Tente atualizar os jogos instalados mais tarde.',
      link_changed: 'O vínculo do PS App mudou. Confira o vínculo e a seleção do PS5 antes de atualizar.',
    } as Record<string, string>)[inv.reason ?? ''] ?? 'A Sony não respondeu agora, então não foi possível consultar os jogos instalados. Tente atualizar em instantes.';
    case 'invalid': return 'A resposta do console veio incompleta. Tente atualizar em instantes.';
    case 'incomplete': return 'Vincule a conta PlayStation e selecione o PS5 para listar os jogos instalados.';
    default: return 'Não foi possível confirmar os jogos instalados.';
  }
}

/** Estado do vínculo no admin: sem lista válida (erro, expirada, vazia) nada é selecionável; 404 = recurso desligado. */
export function linkState(accountId: string | null, data: Inventory | null | undefined, error: unknown, now = Date.now()) {
  const failed = Boolean(accountId && !data && error && (error as { status?: number }).status !== 404);
  const restricted = Boolean(accountId && (data || failed));
  const expired = restricted && inventoryExpired(data, now);
  const installed = restricted && data?.result === 'success' && !expired ? data.games : [];
  return { restricted, failed, expired, installed };
}

/** Instalados sem cadastro (podem ser cadastrados) separados dos que dependem da equipe. */
export function splitPending(inv: Inventory) {
  return {
    unregistered: inv.pending.filter((p) => p.reason === 'unknown'),
    waiting: inv.pending.filter((p) => p.reason !== 'unknown'),
  };
}

export function refreshPath(scope: Scope, accountId: string, consoleId: string) {
  return `/${scope}/psn-accounts/${accountId}/games/refresh?console_id=${consoleId}`;
}

/** Dados do jogo achados na PlayStation, no formato do cadastro (sem título, slug e plataforma, que a tela define). */
export function suggestionMetadata(meta: TitleMetadataResponse): Record<string, unknown> {
  const filled = applyIgdbMetadata(EMPTY_GAME, meta, new Set(), new Set(), EMPTY_GAME).nextForm;
  const body = gameRegistrationBody(filled) as Record<string, unknown>;
  return Object.fromEntries(AUTOFILL_FIELD_KEYS.filter((key) => !['title', 'slug', 'platform_codes', 'min_minutes', 'max_minutes'].includes(key)
    && body[key] !== null && body[key] !== '' && body[key] !== undefined && !(Array.isArray(body[key]) && !(body[key] as unknown[]).length))
    .map((key) => [key, body[key]]));
}

/** Admin cadastra direto (jogo novo ou existente); proprietário sugere um rascunho para a equipe revisar. */
export function registerRequest(scope: Scope, accountId: string, consoleId: string, code: string,
  form: { title: string; cover_url: string; game_id: string }, metadata: Record<string, unknown> = {}) {
  if (scope === 'admin') {
    return { path: `/admin/psn-accounts/${accountId}/games/register?console_id=${consoleId}`,
      body: form.game_id ? { code, game_id: form.game_id } : { code, title: form.title.trim(), cover_url: form.cover_url.trim() || null } };
  }
  return { path: `/owner/consoles/${consoleId}/game-drafts`,
    body: { ...metadata, title: form.title.trim(), cover_url: form.cover_url.trim() || null, installed_code: code } };
}

function RegisterGame({ scope, accountId, consoleId, code, name, existing, onClose, onDone }: {
  scope: Scope; accountId: string; consoleId: string; code: string; name?: string; existing: { id: string; title: string }[];
  onClose: () => void; onDone: () => Promise<void> | void;
}) {
  const { busy, msg, run } = useAction();
  const { act } = useActing();
  const [fields, setForm] = useState({ title: name ?? '', game_id: '' });
  // Capa digitada pela pessoa; sem ela vale a capa do jogo achado para o nome atual.
  const [typedCover, setTypedCover] = useState<string | null>(null);
  const admin = scope === 'admin';
  // Sugestão do proprietário: busca os dados do jogo (capa, descrição...) para a equipe não receber só o nome.
  // Os dados valem apenas para o nome que os trouxe; se o nome mudar, são descartados e buscados de novo.
  const title = fields.title.trim();
  const [found, setFound] = useState<{ title: string | null; data?: Record<string, unknown>; notice?: string | null }>({ title: null });
  const loading = !admin && found.title !== title;
  const data = found.title === title ? found.data : undefined;
  const notice = found.title === title ? found.notice ?? null : null;
  const form = { ...fields, cover_url: typedCover ?? String(data?.cover_url ?? '') };
  useEffect(() => {
    if (admin || found.title === title) return;
    const original = title === (name ?? '').trim();
    if (!title && !original) { setFound({ title }); return; }
    const controller = new AbortController();
    const query = new URLSearchParams({ source: 'igdb', platform: 'PS5' });
    if (original) query.set('code', code);
    if (title) query.set('title', title);
    // A primeira busca é imediata; enquanto a pessoa digita, espera uma pausa.
    const timer = window.setTimeout(() => {
      api<TitleMetadataResponse>(`/owner/games/title-metadata?${query}`, { signal: controller.signal }).then((meta) => {
        if (controller.signal.aborted) return;
        // Sem nome na Sony, o nome vem da busca pelo código.
        const resolved = title || (meta.found ? meta.title?.trim() ?? '' : '');
        if (resolved !== title) setForm((f) => ({ ...f, title: resolved }));
        setFound({
          title: resolved,
          data: meta.found ? suggestionMetadata(meta) : undefined,
          notice: meta.found ? descriptionTranslationNotice(meta) : null,
        });
      }).catch(() => { if (!controller.signal.aborted) setFound({ title }); });
    }, found.title === null ? 0 : 500);
    return () => { window.clearTimeout(timer); controller.abort(); };
  }, [admin, code, name, title, found.title]);
  const valid = form.game_id !== '' || form.title.trim().length >= 2;
  return <Modal title={admin ? 'Cadastrar jogo instalado' : 'Sugerir jogo instalado'} onClose={onClose} allowEscape>
    <form className="stack" onSubmit={(e) => {
      e.preventDefault();
      const { path, body } = registerRequest(scope, accountId, consoleId, code, form, data);
      void act('register', () => run(async () => { await post(path, body); await onDone(); onClose(); },
        admin ? 'Jogo cadastrado. Agora vincule e detecte.' : 'Jogo enviado para a equipe revisar.'));
    }}>
      {msg}
      <p className="small muted" style={{ margin: 0 }}>Código instalado no PS5: <strong>{code}</strong>. {admin
        ? 'O jogo entra como rascunho; depois do vínculo, detecte e publique.'
        : 'A equipe confere o jogo; só fica disponível para reserva depois de publicado e detectado.'}</p>
      {admin && existing.length > 0 && <Field label="Usar jogo já cadastrado (opcional)">
        <select value={form.game_id} onChange={(e) => setForm({ ...form, game_id: e.target.value })}>
          <option value="">Cadastrar um jogo novo</option>{existing.map((g) => <option key={g.id} value={g.id}>{g.title}</option>)}
        </select></Field>}
      {form.game_id === '' && <>
        <Field label="Nome do jogo" help="Nome do jogo como aparece na PlayStation." required><TitleCombobox required maxLength={120} value={form.title}
          onChange={(title) => setForm({ ...form, title })}
          onSelect={admin ? undefined : () => setTypedCover(null)} /></Field>
        <Field label="Capa (URL da imagem, opcional)" help="Endereço de uma imagem da capa."><input type="url" maxLength={500} value={form.cover_url}
          onChange={(e) => setTypedCover(e.target.value)} placeholder="https://" /></Field>
      </>}
      {!admin && <div className="stack small" style={{ gap: 6 }} role="status" aria-live="polite">
        {loading ? <span className="muted">Buscando os dados do jogo…</span>
          : !data ? <span className="muted">Não achamos os dados deste jogo. Envie o nome: a equipe completa o cadastro.</span>
          : <>
            <strong>Dados encontrados (vão junto com a sugestão)</strong>
            {form.cover_url.startsWith('https://') && <img src={form.cover_url} alt="Capa encontrada" className="installed-pending-cover" referrerPolicy="no-referrer" />}
            {Boolean(data.short_description) && <span>{String(data.short_description)}</span>}
            {Boolean(data.description) && <span className="muted">{String(data.description)}</span>}
            {notice && <Alert inline kind="warn">{notice}</Alert>}
            {Array.isArray(data.genres) && <span className="muted">Gêneros: {(data.genres as string[]).join(', ')}</span>}
          </>}
      </div>}
      <div className="row"><BusyButton type="submit" className="btn primary" busy={busy} busyLabel={admin ? 'Cadastrando…' : 'Enviando…'} disabled={busy || !valid || loading}>{admin ? 'Cadastrar jogo' : 'Sugerir jogo'}</BusyButton>
        <button type="button" className="btn" onClick={onClose}>Cancelar</button></div>
    </form>
  </Modal>;
}

/** Painel "Jogos instalados neste PS5" (admin e proprietário): lista com data/hora, expiração, sem cadastro e atualizar com espera. */
export default function InstalledGames({ inventory, consoleId, onRefreshed, scope = 'owner', accountId, allGames = [], onRegister, onGameRegistered, readOnly = false, header }: {
  inventory: Inventory; consoleId: string; onRefreshed: () => Promise<void> | void; scope?: Scope; accountId?: string;
  allGames?: { id: string; title: string }[];
  onRegister?: (item: PendingInstalledGame) => void;
  onGameRegistered?: () => void; readOnly?: boolean;
  /** Cabeçalho de quem usa o painel (card 525): recebe o "Atualizar lista", que sai de dentro do quadro. */
  header?: (refresh: React.ReactNode) => React.ReactNode;
}) {
  const { busy, msg, run } = useAction();
  const { act } = useActing();
  const [now, setNow] = useState(() => Date.now());
  const [registering, setRegistering] = useState<PendingInstalledGame | null>(null);
  const [brokenCovers, setBrokenCovers] = useState<Record<string, boolean>>({});
  const after = inventory.refresh_after ? Date.parse(inventory.refresh_after) : 0;
  const expires = inventory.expires_at ? Date.parse(inventory.expires_at) : 0;
  const wait = Math.max(0, Math.ceil((after - now) / 1000));
  const horizon = Math.max(after, expires);
  useEffect(() => {
    if (!horizon || horizon <= Date.now()) return;
    const timer = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, [horizon]);
  const account = accountId ?? inventory.psn_account_id;
  const refreshRef = useRef(onRefreshed);
  refreshRef.current = onRefreshed;
  useEffect(() => {
    if (!inventory.metadata_pending) return;
    const timer = window.setTimeout(() => { void Promise.resolve(refreshRef.current()).catch(() => undefined); }, 1500);
    return () => window.clearTimeout(timer);
  }, [inventory]);
  const notice = inventoryNotice(inventory, now);
  const expired = inventoryExpired(inventory, now);
  const { unregistered, waiting } = splitPending(inventory);
  const admin = scope === 'admin';
  // Três itens à vista: a altura é medida porque no celular o texto quebra linha.
  const headingId = useId();
  const listRef = useRef<HTMLUListElement>(null);
  const [listMaxHeight, setListMaxHeight] = useState<number>();
  const scrollable = unregistered.length > 3;
  useEffect(() => {
    const list = listRef.current;
    if (!list || !scrollable) { setListMaxHeight(undefined); return; }
    const rows = Array.from(list.children).slice(0, 3) as HTMLElement[];
    const measure = () => {
      const height = Math.ceil(rows[2].getBoundingClientRect().bottom - rows[0].getBoundingClientRect().top);
      if (height > 0) setListMaxHeight(height);
    };
    measure();
    if (typeof ResizeObserver === 'undefined') return;
    const observer = new ResizeObserver(measure);
    rows.forEach((row) => observer.observe(row));
    return () => observer.disconnect();
  }, [scrollable, inventory]);
  const refreshButton = account && !readOnly && <BusyButton className={`btn${header ? '' : ' sm'}${expired ? ' primary' : ''}`} busy={busy} busyLabel="Atualizando…" disabled={busy || wait > 0}
    onClick={() => void act('refresh', () => run(async () => {
      const result = await post<Inventory>(refreshPath(scope, account, consoleId), {});
      await onRefreshed();
      if (result.result !== 'success') throw new Error(inventoryNotice(result) ?? 'Não foi possível atualizar os jogos instalados.');
    }, 'Lista atualizada.'))}><RefreshCw size={14} aria-hidden /> {wait > 0 ? `Atualizar em ${wait}s`
      : admin ? 'Atualizar jogos instalados' : 'Atualizar lista'}</BusyButton>;
  const panel = <div className={`stack installed-games${header ? ' owner-installed' : ''}`} style={{ gap: 8 }}>
    <div className="spread"><strong>Jogos instalados neste PS5</strong>
      {!header && refreshButton}
    </div>
    {msg}
    {inventory.captured_at && <p className="small muted" style={{ margin: 0 }}>Consultado em {dateTime(inventory.captured_at)}. A lista vale 5 minutos e mostra o que está instalado no console, não prova que a licença é da conta.</p>}
    {notice && <Alert inline kind={expired ? 'warn' : 'info'}>{notice}</Alert>}
    {!expired && inventory.games.length > 0 && <ul className="small" style={{ margin: 0, paddingLeft: 18 }}>
      {inventory.games.map((g) => <li key={g.id}>{g.title}{admin && <span className="muted"> · {g.detected ? 'detecção aprovada' : 'Instalado no PS5 - ainda sem detecção neste console'}</span>}</li>)}
    </ul>}
    {header && unregistered.length > 0 && <hr aria-label="Fim dos jogos instalados" />}
    {unregistered.length > 0 && <div className="stack" style={{ gap: 4 }}>
      <strong className="small" id={headingId}>Jogos instalados sem cadastro</strong>
      <ul ref={listRef} role="list" aria-labelledby={headingId} tabIndex={scrollable ? 0 : undefined}
        className={scrollable ? 'small installed-pending scroll' : 'small installed-pending'}
        style={scrollable && listMaxHeight ? { maxHeight: listMaxHeight } : undefined}>{unregistered.map((p) => <li key={p.code}>
        {p.cover_url && !brokenCovers[p.code] ? <img src={p.cover_url} alt={p.name ? `Capa de ${p.name}` : `Capa de ${p.code}`}
          className="installed-pending-cover" referrerPolicy="no-referrer"
          onError={() => setBrokenCovers((prev) => ({ ...prev, [p.code]: true }))} />
          : !admin && <Gamepad2 size={18} aria-hidden />}
        <span title={p.name}>{p.name && <><strong>{p.name}</strong> · </>}<code>{p.code}</code> — {REASON[p.reason]}</span>
        {account && !expired && !readOnly && <button type="button" className="btn sm" onClick={() => (onRegister ? onRegister(p) : setRegistering(p))}>
          {admin ? <PackagePlus size={14} aria-hidden /> : <Gamepad2 size={14} aria-hidden />} {admin ? 'Cadastrar jogo' : 'Sugerir jogo'}</button>}
      </li>)}</ul>
      {unregistered.some((p) => !p.name) && <p className="small muted" style={{ margin: 0 }}>
        {inventory.metadata_pending ? 'Consultando nomes na Sony. Você já pode informar o nome manualmente.'
          : `Não foi possível obter todos os nomes na Sony. ${admin ? 'Cadastre' : 'Sugira'} o jogo informando o nome manualmente.`}</p>}
    </div>}
    {waiting.length > 0 && <details className="small muted">
      <summary>{waiting.length} jogo(s) instalado(s) aguardando a equipe</summary>
      <ul style={{ margin: '4px 0 0' }}>{waiting.map((p) => <li key={p.code}>{p.code} — {REASON[p.reason] ?? 'aguardando análise'}</li>)}</ul>
    </details>}
    {registering && account && <RegisterGame scope={scope} accountId={account} consoleId={consoleId} code={registering.code} name={registering.name}
      existing={allGames} onClose={() => setRegistering(null)} onDone={() => { onGameRegistered?.(); return onRefreshed(); }} />}
  </div>;
  return header ? <>{header(refreshButton)}{panel}</> : panel;
}
