'use client';

import { useEffect, useRef, useState } from 'react';
import { ArrowLeft, ArrowRight, BadgeCheck, CalendarClock, CircleDollarSign, Check, ClipboardCheck, FlaskConical, Wifi, Gamepad2, Headphones, Radio, ScanSearch, UserRoundCheck, X } from 'lucide-react';
import { Alert, ErrorBox, Field, Loading, Modal } from '@/components/ui';
import { ConsoleBadge, ConsoleDataFields, ConsoleEditLayout, ConsoleHero, ConsoleSideMenu, ConsoleStepHeading, type ConsoleMenuItem } from '@/components/console-edit/ConsoleEditShell';
import { toast } from '@/components/Toaster';
import { get, patch, post } from '@/lib/api';
import { useApi } from '@/lib/hooks';
import { useFeaturesState } from '@/lib/features';
import { dateTime, money } from '@/lib/format';
import { useAction } from '@/components/admin/common';
import OwnerReviewPanel from '@/components/OwnerReviewPanel';
import LaunchScripts from '@/components/LaunchScripts';
import OwnerConnection from './OwnerConnection';
import OwnerPsn from './OwnerPsn';
import OwnerConsoleProfile from './OwnerConsoleProfile';
import OwnerGames, { OwnerPrice, type GameWindow } from './OwnerGames';
import OwnerHours from './OwnerHours';
import AgentNotice from './AgentNotice';
import { PayoutGate } from './PayoutGate';
import { canAdvanceStep2, profileBlockReason, step2Items, type AgentState, type Step2 } from './step2';
import { DraftFieldsContext, useDraftValue, type RegistrationDraft } from './registrationDraft';
import { OWNER_RENTAL_ONLY_NOTICE, type OwnerConsole, type PsnAccount } from './shared';
import { CLOUD_STATUS_LABEL } from '@/lib/ps5Cloud';
import { BusyButton } from '@/components/busy/Busy';
import { useActing } from '@/components/busy/useActing';

const STEPS = [
  { title: 'Dados do console', icon: Gamepad2 },
  { title: 'Conexão e transmissão', icon: Radio },
  { title: 'Configurações de uso', icon: UserRoundCheck },
  { title: 'Jogos vinculados', icon: Gamepad2 },
  { title: 'Preço', icon: CircleDollarSign },
  { title: 'Disponibilidade', icon: CalendarClock },
  { title: 'Revisão', icon: ClipboardCheck },
  { title: 'Teste de internet', icon: Wifi },
  { title: 'Teste de conexão com o console', icon: FlaskConical },
  { title: 'Detectar jogo', icon: ScanSearch },
];
const [DATA, GAMES, PRICE, AVAILABILITY, REVIEW, TEST, LINK_TEST, DETECT] = [0, 3, 4, 5, 6, 7, 8, 9] as const;
export const EMPTY_CONSOLE = { code: '', name: '', platform_code: 'PS5', model: '', serial_number: '', location: '', description: '' };
const PLATFORM_LABELS: Record<string, string> = {
  PS4: 'PlayStation 4 (PS4)',
  PS5: 'PlayStation 5 (PS5)',
};
type ConsoleFields = typeof EMPTY_CONSOLE;
type Review = { status: string; missing: string[]; tests_validated?: boolean; network?: { passed: boolean; expired?: boolean; download_mbps?: number | null; upload_mbps?: number | null;
  min_download_mbps?: number; min_upload_mbps?: number }; agent_state?: AgentState; step2?: Step2;
  publication_games?: { detection?: { total_count: number; recognized_count: number } };
  setup: { connection: boolean; psn: boolean; games: boolean; price: boolean; availability: boolean } };

function Row({ k, v }: { k: string; v?: React.ReactNode }) {
  return v ? <div><dt>{k}</dt><dd>{v}</dd></div> : null;
}

export function RegistrationSummary({ console: c, accounts }: { console: OwnerConsole; accounts: PsnAccount[] | null }) {
  const base = `/owner/consoles/${c.id}`;
  type Settings = { method?: string; network_route?: string; resolution?: string; fps?: number; bitrate_kbps?: number; console_identifier?: string };
  const connection = useApi<{ current: Settings | null; pending: Settings | null }>(base + '/connection-settings');
  const games = useApi<{ assignments: GameWindow[] }>(base + '/games');
  const hours = useApi<{ hours: { weekday: number; opens_at: string; closes_at: string }[]; pending: { weekday: number; opens_at: string; closes_at: string }[] | null }>(base + '/hours');
  const rate = useApi<{ rate_cents: number; rate_unit: string; min_minutes: number; max_minutes: number }>(base + '/availability');
  const reviewed = c.pending?.rate ?? rate.data;
  const settings = connection.data?.pending ?? connection.data?.current;
  const times = hours.data?.pending ?? hours.data?.hours;
  const account = accounts?.find((item) => item.id === (c.owner_requested_psn_account_id ?? c.psn_account_id));
  const days = ['Dom', 'Seg', 'Ter', 'Qua', 'Qui', 'Sex', 'Sáb'];
  const connected = !!settings && settings.method !== 'unconfigured';
  const usesPsn = ['PS4', 'PS5'].includes(c.platform_code);
  return <div className="owner-registration-summary">
    <section style={{ '--i': 0 } as React.CSSProperties}>
      <header><span><Gamepad2 size={18} aria-hidden /></span><h3>Dados do console</h3><Check size={16} className="ok" aria-label="Preenchido" /></header>
      <p className="owner-summary-title">{c.name}<small>{c.platform_code} · {c.code}</small></p>
      <dl><Row k="Modelo" v={c.model} /><Row k="Série" v={c.serial_number} /><Row k="Local" v={c.location} /></dl>
      {c.description && <p className="owner-summary-note">{c.description}</p>}
    </section>
    <section style={{ '--i': 1 } as React.CSSProperties}>
      <header><span><Radio size={18} aria-hidden /></span><h3>Conexão e uso</h3>{connected && <Check size={16} className="ok" aria-label="Configurado" />}</header>
      {connected ? <dl>
        <Row k="Tipo" v={settings!.network_route === 'internet_psn' ? 'Remote Play (PSN)' : settings!.method} />
        <Row k="Identificação" v={settings!.console_identifier} />
        <Row k="Imagem" v={[settings!.resolution, settings!.fps && `${settings!.fps} fps`].filter(Boolean).join(' · ')} />
        <Row k="Taxa de vídeo" v={settings!.bitrate_kbps ? `${settings!.bitrate_kbps} kbps` : undefined} />
      </dl> : <p className="owner-summary-note">Conexão não configurada</p>}
      {usesPsn && <div className={`owner-summary-chip${account?.status === 'linked' ? ' ok' : ''}`}>
        {account ? `${account.label} · ${account.status === 'linked' ? 'PSN conectada' : 'Login PSN pendente'}` : 'Conta PSN não vinculada'}</div>}
      {c.platform_code === 'PS5' && (
        <div className={`owner-summary-chip${c.cloud_binding?.status === 'active' ? ' ok' : ''}`}>
          {c.cloud_binding?.display_name
            ? `${CLOUD_STATUS_LABEL[c.cloud_binding.status]} · ${c.cloud_binding.display_name}`
            : (c.cloud_binding ? CLOUD_STATUS_LABEL[c.cloud_binding.status] : 'Sem vínculo Cloud')}
        </div>
      )}
    </section>
    <section style={{ '--i': 2 } as React.CSSProperties}>
      <header><span><CircleDollarSign size={18} aria-hidden /></span><h3>Jogos e preço</h3>{!!games.data?.assignments?.length && reviewed && <Check size={16} className="ok" aria-label="Configurado" />}</header>
      {reviewed && <p className="owner-summary-price"><strong>{money(reviewed.rate_cents)}</strong><span>/ {reviewed.rate_unit === 'hour' ? 'hora' : 'minuto'}</span>
        <small>Sessões de {reviewed.min_minutes} a {reviewed.max_minutes} min</small></p>}
      {games.data?.assignments?.length ? <ul className="owner-summary-games">{games.data.assignments.map((item) => <li key={item.id}>
        <b>{item.title.replace(/ \(aguardando validação\)$/, '')}</b><small>{dateTime(item.starts_at)} – {dateTime(item.ends_at)}</small></li>)}</ul>
        : <p className="owner-summary-note">Nenhum período vinculado.</p>}
    </section>
    <section style={{ '--i': 3 } as React.CSSProperties}>
      <header><span><CalendarClock size={18} aria-hidden /></span><h3>Disponibilidade</h3><Check size={16} className="ok" aria-label="Configurado" /></header>
      <div className="owner-summary-week">{days.map((d, weekday) => {
        const slot = times?.find((item) => item.weekday === weekday);
        const on = !times?.length || !!slot;
        return <div key={d} className={on ? 'on' : ''}><b>{d}</b><small>{slot ? `${slot.opens_at}–${slot.closes_at}` : on ? 'Livre' : 'Fechado'}</small></div>;
      })}</div>
      {!times?.length && <p className="owner-summary-note">Sem dias marcados: vale o período inteiro de cada jogo.</p>}
    </section>
  </div>;
}

function ConsoleForm({ console: c, onSave }: { console?: OwnerConsole; onSave: (data: ConsoleFields) => Promise<void> }) {
  const [form, setForm] = useDraftValue<ConsoleFields>('console', c ? {
    code: c.code, name: c.name, platform_code: c.platform_code, model: c.model ?? '', serial_number: c.serial_number ?? '',
    location: c.location ?? '', description: c.description ?? '',
  } : EMPTY_CONSOLE);
  const { busy, run, msg } = useAction();
  const { isActing, act } = useActing();
  const saving = busy || isActing('save-console');
  const locked = c?.review_status === 'submitted';
  const platformCode = c ? form.platform_code : 'PS5';
  const platformLabel = PLATFORM_LABELS[platformCode] ?? platformCode;
  return <form className="card stack" id="owner-console-form" onSubmit={(event) => {
    event.preventDefault();
    if (!locked) void act('save-console', () => run(() => onSave({ ...form, platform_code: platformCode })));
  }}>
    {msg}
    <Alert inline kind="info">{OWNER_RENTAL_ONLY_NOTICE}</Alert>
    <ConsoleDataFields ownerWizard locked={locked || saving} platformFieldLabel="Plataforma" platformLabel={platformLabel}
      platformHint={c ? undefined : 'No momento aceitamos apenas PlayStation 5 (PS5).'}
      value={{ ...form, platform_code: platformCode }} onChange={(next) => setForm({ ...form, ...next, code: form.code })}
      extra={<Field label="Código do console" help="Identificador curto e único; não muda depois do cadastro." hint={c ? undefined : 'Use de 3 a 30 letras, números ou hífens.'}>
        <input required pattern="[A-Z0-9\x2D]{3,30}" maxLength={30} value={form.code} readOnly={!!c}
          onChange={(e) => setForm({ ...form, code: e.target.value.toUpperCase().replace(/[^A-Z0-9-]/g, '') })} />
      </Field>} />
    {locked && <p className="small muted">Cancele o envio na aba Revisão para editar os dados.</p>}
    <div><BusyButton busy={saving} busyLabel="Salvando…" type="submit" className="btn primary" disabled={locked || saving}>Salvar e continuar <ArrowRight size={16} aria-hidden /></BusyButton></div>
  </form>;
}

function availableStep(review: Review | null | undefined, accountFirst = false) {
  if (!review) return DATA;
  if (['approved', 'submitted', 'rejected'].includes(review.status)) return REVIEW;
  const setup = review.setup;
  if (accountFirst && !setup?.psn) return 1;
  if (!setup?.connection) return accountFirst ? 2 : 1;
  if (!setup.psn) return accountFirst ? 1 : 2;
  if (!setup.games) return GAMES;
  if (!setup.price) return PRICE;
  return setup.availability ? REVIEW : AVAILABILITY;
}

export default function OwnerRegistration({ initial, records, accounts, draft, draftKey, startAt, reload, reloadAccounts, onSave, onClose, onSupport }: {
  initial?: OwnerConsole; records: OwnerConsole[] | null; accounts: PsnAccount[] | null; draft?: RegistrationDraft;
  draftKey: string; startAt?: number; reload: () => Promise<void>; reloadAccounts: () => Promise<void>;
  onSave: (id: string, draft: RegistrationDraft, migrateFrom?: string) => boolean; onClose: () => void; onSupport: () => void;
}) {
  const featureState = useFeaturesState();
  const features = featureState.data;
  const accountFirst = features?.ps5_psn_enabled === true;
  const steps = accountFirst ? [STEPS[0], STEPS[2], STEPS[1], ...STEPS.slice(3)] : STEPS;
  const CONNECTION = accountFirst ? 2 : 1;
  const USE = accountFirst ? 1 : 2;
  const swapped = draft?.accountFirst === accountFirst || !accountFirst && !draft?.accountFirst ? draft?.step
    : draft?.step === 1 ? 2 : draft?.step === 2 ? 1 : draft?.step;
  // Rascunho de antes da divisão da aba Teste: "Detectar jogo" era a etapa 8.
  const draftStep = !draft?.split && swapped === LINK_TEST ? DETECT : swapped;
  const draftFurthest = draft?.furthest === 1 && draft?.accountFirst !== accountFirst ? 2 : draft?.furthest;
  const [created, setCreated] = useState<OwnerConsole>();
  const id = initial?.id ?? created?.id;
  const current = records?.find((item) => item.id === id) ?? created ?? initial;
  const path = id ? `/owner/consoles/${id}` : null;
  const review = useApi<Review>(path && path + '/review', 8000);
  const fields = useRef({ ...draft?.fields }).current;
  const [step, setStep] = useState<number>();
  const [visited, setVisited] = useState<number>();
  const { isActing, act } = useActing();
  const advancing = isActing('advance');
  const [scriptsKey, setScriptsKey] = useState(0);
  const tabsRef = useRef<HTMLElement>(null);
  // Card 503 (O7): há digitação que ainda não foi para o rascunho nem para o servidor.
  const dirty = useRef(false);
  // Não contam como alteração por salvar: o guia do console (fica salvo no navegador) e as janelas que salvam por conta própria.
  const touch = (event: React.FormEvent) => { if (!(event.target as HTMLElement).closest?.('.csg, [data-own-save]')) dirty.current = true; };
  const [leaving, setLeaving] = useState(false);
  useEffect(() => {
    const unload = (event: BeforeUnloadEvent) => { if (dirty.current) event.preventDefault(); };
    const follow = (event: MouseEvent) => {
      const link = (event.target as HTMLElement).closest?.('a[href]');
      if (!dirty.current || !link || link.getAttribute('target') === '_blank' || link.getAttribute('href')?.startsWith('#')) return;
      if (!window.confirm('Há alterações não salvas no cadastro. Sair mesmo assim?')) { event.preventDefault(); event.stopPropagation(); }
    };
    window.addEventListener('beforeunload', unload);
    document.addEventListener('click', follow, true);
    return () => { window.removeEventListener('beforeunload', unload); document.removeEventListener('click', follow, true); };
  }, []);
  const close = () => { if (dirty.current) setLeaving(true); else onClose(); };
  const allowedFromServer = availableStep(review.data, accountFirst);
  const canTest = review.data?.status === 'approved';
  const canDetect = canTest && !!review.data?.tests_validated;
  // Só de tela: o teste de conexão abre depois que o teste de internet passa. Teste só vencido (a velocidade era
  // suficiente) não tranca o diagnóstico: a validade vale apenas para publicar e republicar (AUD-016).
  const network = review.data?.network;
  const internetOk = !!network && (network.passed || !!network.expired
    && (network.download_mbps ?? 0) >= (network.min_download_mbps ?? Infinity)
    && (network.upload_mbps ?? 0) >= (network.min_upload_mbps ?? Infinity));
  const canLinkTest = canTest && internetOk;
  const max = Math.min(REVIEW, Math.max(visited ?? draftFurthest ?? 0, allowedFromServer));
  const defaultStep = review.data?.status === 'submitted' || review.data?.status === 'rejected' ? REVIEW
    : canTest && (draftStep ?? REVIEW) >= REVIEW
      ? (canDetect && draftStep === DETECT ? DETECT : canLinkTest && draftStep === LINK_TEST ? LINK_TEST : TEST) : draftStep ?? allowedFromServer;
  const reachable = Math.min(step ?? startAt ?? defaultStep, canDetect ? DETECT : canLinkTest ? LINK_TEST : canTest ? TEST : max);
  const wanted = reachable === LINK_TEST && !canLinkTest ? TEST : reachable;
  // Card 504: Conexão só abre com a configuração de uso concluída (cadastro já enviado/aprovado não é travado).
  const connectionLocked = accountFirst && ['PS4', 'PS5'].includes(current?.platform_code ?? '') && review.data?.status === 'draft' && !!review.data.step2
    && !(review.data.setup?.psn && canAdvanceStep2(review.data.step2, review.data.agent_state));
  const index = connectionLocked && wanted === CONNECTION ? USE : wanted;
  const config = steps[index];
  const EditorIcon = config.icon;
  const pending = current?.review_status === 'submitted';
  useEffect(() => {
    if (!featureState.loading && step == null && (!id || review.data)) setStep(index);
  }, [step, id, review.data, index, featureState.loading]);
  useEffect(() => {
    const tabs = tabsRef.current;
    const selected = tabs?.querySelector('[aria-current="step"]');
    if (!tabs || !selected) return;
    const viewport = tabs.getBoundingClientRect();
    const item = selected.getBoundingClientRect();
    if (item.left < viewport.left) tabs.scrollLeft += item.left - viewport.left;
    if (item.right > viewport.right) tabs.scrollLeft += item.right - viewport.right;
  }, [index]);

  function persist(next = index, furthest = max, consoleId = id ?? draftKey, migrateFrom?: string) {
    dirty.current = false;
    if (fields.connection && typeof fields.connection === 'object') {
      const { ps5_option_id: _option, ps5_selection_id: _selection, psn_device_uid: _uid, ...safe } = fields.connection as Record<string, unknown>;
      fields.connection = safe;
    }
    return onSave(consoleId, { version: 2, accountFirst, split: true, step: next, furthest, fields: { ...fields } }, migrateFrom);
  }
  function move(next: number, furthest = max) {
    if (next >= DETECT && !canDetect) return;
    if (next === LINK_TEST && !canLinkTest) next = TEST;   // "Voltar" ou atalho com a internet ainda reprovada
    setStep(next);
    setVisited(furthest);
    persist(next, furthest);
  }
  function advance() { move(index + 1, Math.max(max, index + 1)); void refresh(); }
  function saveDraft() {
    if (persist()) toast('ok', 'Rascunho salvo neste navegador.');
  }
  async function refresh() { dirty.current = false; await Promise.all([review.reload(), reload(), reloadAccounts()]); }
  async function saveConsole(data: ConsoleFields) {
    if (id) {
      const { code, platform_code, ...details } = data;
      const changed = Object.fromEntries(Object.entries(details).filter(([key, value]) => value !== (current?.[key as keyof OwnerConsole] ?? '')));
      if (platform_code !== current?.platform_code) changed.platform_code = platform_code;
      if (Object.keys(changed).length) await patch(path!, changed);
      if (platform_code !== current?.platform_code) {
        delete fields.connection;
        move(1, 1);
      } else advance();
      await refresh();
    } else {
      const result = await post<OwnerConsole>('/owner/consoles', { ...data, platform_code: 'PS5', serial_number: data.serial_number || null });
      setCreated({ ...data, ...result });
      setStep(1); setVisited(1);
      persist(1, 1, result.id, draftKey);
      await reload();
    }
  }
  function validateAndAdvance() {
    if (!id) return;
    return act('advance', async () => {
      try {
        const state = await get<Review>(`${path}/review`);
        const ready = index === USE ? state.setup?.psn && canAdvanceStep2(state.step2, state.agent_state) : index === GAMES ? state.setup?.games : state.setup?.price;
        if (ready) advance();
        else toast('error', index === USE ? `Escolha a conta PSN do console, conclua o login Sony testado, o PlayStation App${state.step2?.profile_required ? ', a consulta do PS5 e o Perfil do console' : ' e a consulta do PS5'} para continuar.`
          : index === GAMES ? 'Vincule pelo menos um jogo a um período para continuar.' : 'Salve o preço antes de continuar.');
      } catch (error) {
        toast('error', error instanceof Error ? error.message : 'Não foi possível conferir a etapa.');
      }
    });
  }

  const shownSteps = canTest ? steps : steps.slice(0, TEST);   // Testes e Detectar jogo só depois da aprovação
  const menuItems: ConsoleMenuItem[] = shownSteps.map(({ title, icon }, position) => {
    const allowed = !(position === CONNECTION && connectionLocked)
      && (position <= max || (position === TEST && canTest)
        || (position === LINK_TEST && canLinkTest) || (position === DETECT && canDetect));
    const detection = review.data?.publication_games?.detection;
    const total = detection?.total_count ?? 0;
    const recognized = detection?.recognized_count ?? 0;
    const done = position === DETECT ? total > 0 && recognized === total
      : (position < max || position === REVIEW && (pending || canTest) || position === TEST && internetOk
        || position === LINK_TEST && !!review.data?.tests_validated)
        && position !== index;
    return { key: String(position), title, icon, done, warning: position === DETECT && total > recognized,
      disabled: !allowed, group: position >= REVIEW ? 'Operação' : 'Configuração' };
  });
  function navigation(vertical: boolean) {
    return <ConsoleSideMenu navRef={vertical ? undefined : tabsRef} vertical={vertical} items={menuItems} active={String(index)} onSelect={(key) => move(Number(key))} />;
  }
  const picker = { consoles: current ? [current] : [], selected: id ?? '', setSelected: () => {} };
  // Botão principal de cada etapa: dentro do cartão, à esquerda, como em "Dados do console".
  const useBlocked = index === USE && !!review.data && !(review.data.setup?.psn && canAdvanceStep2(review.data.step2, review.data.agent_state));
  // Jogos: sem período vigente não há o que alugar; só o "Salvar e continuar" trava (abas e Voltar seguem livres).
  const gamesBlocked = index === GAMES && !!review.data && !review.data.setup?.games;
  const validateButton = <><BusyButton type="button" className="btn primary" busy={advancing} busyLabel="Conferindo…" disabled={advancing || useBlocked || gamesBlocked}
    aria-describedby={gamesBlocked ? 'owner-games-blocked' : undefined}
    title={useBlocked ? 'Conclua os itens pendentes da lista acima para continuar.' : undefined} onClick={() => void validateAndAdvance()}>
    Salvar e continuar <ArrowRight size={16} aria-hidden /></BusyButton>
    {gamesBlocked && <span id="owner-games-blocked" className="small muted" role="status">Informe ao menos um período de jogo para continuar.</span>}</>;
  const nextButton = <button type="button" className="btn primary" onClick={() => move(index + 1)}>Avançar <ArrowRight size={16} aria-hidden /></button>;
  if (featureState.loading) return <Loading />;
  return <DraftFieldsContext.Provider value={fields}>
    <section className="owner-wizard stack" aria-labelledby="owner-wizard-title" onInputCapture={touch} onChangeCapture={touch}>
      {leaving && <Modal title="Sair sem salvar?" onClose={() => setLeaving(false)} allowEscape>
        <p>As alterações que você digitou e não salvou serão perdidas.</p>
        <div className="row"><button type="button" className="btn primary" onClick={() => { saveDraft(); onClose(); }}>Salvar rascunho e sair</button>
          <button type="button" className="btn danger" onClick={onClose}>Sair sem salvar</button>
          <button type="button" className="btn" onClick={() => setLeaving(false)}>Continuar editando</button></div>
      </Modal>}
      <div className="spread">
        <button className="owner-wizard-back" onClick={close}><ArrowLeft size={16} aria-hidden /> Cadastros</button>
        <button className="btn" onClick={onSupport}><Headphones size={18} aria-hidden /> Suporte</button>
      </div>
      <h2 id="owner-wizard-title" className="sr-only">Cadastro de console</h2>
      <ConsoleHero name={current?.name ?? 'Novo cadastro'} platform={current?.platform_code ?? 'PS5'}
        subtitle={current ? `${current.code} · ${PLATFORM_LABELS[current.platform_code]?.replace(/ \(.*\)$/, '') ?? current.platform_code}` : 'Preencha os dados para liberar as demais etapas'}
        badges={current && (current.review_status === 'rejected' ? <ConsoleBadge tone="red">Reprovado</ConsoleBadge>
          : current.review_status === 'submitted' ? <ConsoleBadge tone="amber">Aguardando aprovação</ConsoleBadge>
          : current.is_published ? <ConsoleBadge tone="purple" icon={BadgeCheck}>Publicado</ConsoleBadge>
          : <ConsoleBadge tone="gray">Em rascunho</ConsoleBadge>)} />
      <p className="small muted owner-wizard-count">Etapa {index + 1} de {shownSteps.length}</p>
      <progress className="owner-wizard-progress" value={index + 1} max={shownSteps.length} aria-label="Etapa do cadastro" />
      <ConsoleEditLayout tabs={navigation(false)} menu={navigation(true)}>
        <div className="stack">
          <ConsoleStepHeading icon={EditorIcon} title={`${index + 1}. ${config.title}`}
            subtitle={index === DATA ? 'Gerencie as informações de identificação e operação do console.'
              : index === CONNECTION ? 'Defina como o agente se conecta ao console e a qualidade da imagem enviada ao jogador.'
              : index === DETECT ? 'Reconheça cada jogo vinculado: o sistema abre o jogo no seu console, confirma o código e tira um print. Envie para aprovação.' : undefined} />
          {review.error && <ErrorBox error={review.error} onRetry={review.reload} />}
          {id && review.loading && step == null ? <Loading /> : <>
            {index === DATA && (id ? <ConsoleForm console={current} onSave={saveConsole} />
              : <PayoutGate><ConsoleForm console={current} onSave={saveConsole} /></PayoutGate>)}
            {current && index === CONNECTION && <OwnerConnection console={current} wizard onSaved={advance} onGoToTest={canTest ? () => move(LINK_TEST) : undefined} />}
            {current && index === USE && (['PS4', 'PS5'].includes(current.platform_code)
              ? <><OwnerPsn {...picker} wizard accounts={accounts} reloadAccounts={refresh} reloadConsoles={refresh} onSaveDraft={saveDraft} />
                <OwnerConsoleProfile key={current.id} console={current} accounts={accounts} onSaved={refresh}
                  blockReason={review.data?.step2 ? profileBlockReason(review.data.step2, current.platform_code === 'PS5') : ''} />
                <div className="card stack">
                  {review.data?.step2 && <ul className="stack small" style={{ gap: 4, margin: 0, padding: 0, listStyle: 'none' }} aria-label="Pendências da etapa">
                    {step2Items(review.data.step2, current.platform_code === 'PS5').map((item) => <li key={item.key}>
                      <span aria-hidden="true" style={{ color: item.done ? '#49d697' : '#ff6b78', verticalAlign: 'middle' }}>{item.done ? <Check size={17} /> : <X size={17} />}</span> {item.label} <span className="sr-only">{item.done ? 'Concluído' : 'Pendente'}</span></li>)}</ul>}
                  <div className="owner-step-actions">{validateButton}</div></div></>
              : <div className="card stack"><p className="small muted" style={{ margin: 0 }}>Esta plataforma não usa conta PSN.</p>
                <div className="owner-step-actions">{validateButton}</div></div>)}
            {current && index === GAMES && <OwnerGames {...picker} wizard onReviewChange={refresh} onSaveDraft={saveDraft} actions={validateButton} />}
            {current && index === PRICE && <OwnerPrice console={current} onReviewChange={refresh} actions={validateButton} />}
            {current && index === AVAILABILITY && <OwnerHours {...picker} wizard onReviewChange={refresh} onAdvance={advance} />}
            {current && index === REVIEW && <>
              <OwnerReviewPanel consoleId={current.id} phase="review" onChange={refresh}
                cloudBinding={current.platform_code === 'PS5' ? current.cloud_binding : undefined} onGoToTest={canTest ? () => move(TEST) : undefined} />
              <RegistrationSummary console={current} accounts={accounts} />
              {canTest && <div className="owner-step-actions">{nextButton}</div>}</>}
            {current && (index === TEST || index === LINK_TEST) && canTest && <div className="stack justify-text">
              <OwnerReviewPanel key={index} consoleId={current.id} phase="test" test={index === TEST ? 'internet' : 'console'}
                platformCode={current.platform_code} onChange={refresh} />
              {index === TEST ? !canLinkTest && <p className="small muted" role="status" style={{ margin: 0 }}>
                Conclua e aprove o teste de internet acima para liberar a etapa Teste de conexão com o console.</p>
                : !canDetect && <p className="small muted" role="status" style={{ margin: 0 }}>
                  Conclua e aprove o teste de conexão do console acima para liberar a etapa Detectar jogo.</p>}
              <div className="owner-step-actions">
                <button type="button" className="btn primary" disabled={index === TEST ? !canLinkTest : !canDetect}
                  title={(index === TEST ? canLinkTest : canDetect) ? undefined
                    : index === TEST ? 'Conclua e aprove o teste de internet para avançar.' : 'Conclua e aprove o teste de conexão do console para avançar.'}
                  onClick={() => move(index + 1)}>Avançar <ArrowRight size={16} aria-hidden /></button>
              </div></div>}
            {current && index === DETECT && canDetect && <>
              <LaunchScripts key={scriptsKey} base={`/owner/consoles/${current.id}`} onChange={() => { void review.reload(); }} />
              <OwnerReviewPanel consoleId={current.id} phase="publish" onChange={() => { void refresh(); setScriptsKey((k) => k + 1); }}
                cloudBinding={current.platform_code === 'PS5' ? current.cloud_binding : undefined}
                onGoToConnection={() => move(CONNECTION)}
                onCloudProposed={() => { move(REVIEW); void refresh(); }}
                onPublished={() => { toast('ok', 'Console publicado para aluguel.'); onClose(); }} /></>}
            {(index === CONNECTION || index === AVAILABILITY) && pending && max > index && <div className="owner-step-actions">{nextButton}</div>}
          </>}
          <footer className="spread owner-wizard-footer">
            <button type="button" className="btn" onClick={() => index > 0 ? move(index - 1) : close()}><ArrowLeft size={16} aria-hidden /> Voltar</button>
            <button type="button" className="btn" onClick={saveDraft}>Salvar rascunho</button>
          </footer>
        </div>
      </ConsoleEditLayout>
    </section>
  </DraftFieldsContext.Provider>;
}
