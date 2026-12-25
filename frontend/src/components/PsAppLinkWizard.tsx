'use client';
import { useEffect, useRef, useState } from 'react';
import { ArrowRight, CheckCircle2, Clock3, Cloud, Copy, ExternalLink, Gamepad2, KeyRound, Laptop, Loader2, Lock, ShieldCheck, Smartphone } from 'lucide-react';
import { GamepadArt } from '@/components/DeviceArt';
import { Alert, Field, Modal, Switch } from '@/components/ui';
import { toast } from '@/components/Toaster';
import { api, ApiError, post } from '@/lib/api';
import { OwnerActionRecovery } from '@/components/owner/OwnerActionRecovery';
import LinkVideoGuide from '@/components/LinkVideoGuide';
import styles from './PsAppLinkWizard.module.css';
import { BusyOverlay } from '@/components/busy/Busy';

/** MEL-0074 PR 5: passo a passo do vínculo do PlayStation App (admin e proprietário). */
export type AppLinkState = 'incomplete' | 'active' | 'revoked';
export const APP_LINK_LABEL: Record<string, string> = { incomplete: 'Falta vincular', active: 'Vinculado', revoked: 'Desvinculado' };
export const APP_LINK_VERSION = 'ps-app-link-security-v1';
const SONY_SITE_URL = 'https://www.playstation.com/pt-br/';
const GENERIC_ERROR = 'Não foi possível concluir agora. Tente novamente.';
const SONY_CODE_URL = 'https://ca.account.sony.com/api/v1/ssocookie';

type Notice = { version: string; text: string; hash: string };
type Identity = { account_id: string; online_id: string; revision: number; identity_proof: string; notice: Notice };
type Step = 'intro' | 'aviso' | 'codigo' | 'senha' | 'nome' | 'pronto' | 'revogar' | 'revogado';
const FLOW: Step[] = ['intro', 'aviso', 'codigo', 'senha', 'nome', 'pronto'];
const TITLES: Record<string, string> = { intro: 'Entenda o vínculo do PS5', aviso: 'Aviso e autorização', codigo: 'Código de acesso da PlayStation',
  senha: 'Confirme que é você', nome: 'Confira o nome da conta', pronto: 'Tudo certo' };
const SIDE: Record<string, string> = { intro: 'Entenda o vínculo', aviso: 'Aviso e autorização', codigo: 'Obter o código',
  senha: 'Confirme que é você', nome: 'Conferir a conta', pronto: 'Conclusão' };
const PROCESS = [
  { icon: Smartphone, text: 'Entrar na conta PlayStation' },
  { icon: KeyRound, text: 'Copiar o código temporário' },
  { icon: Laptop, text: 'Informar o código aqui' },
  { icon: Cloud, text: 'Vínculo concluído' },
];

/** O navegador não deixa um site abrir janela anônima: o endereço é copiado para a pessoa colar nela. */
function SonyLink({ url, label }: { url: string; label: string }) {
  const [copied, setCopied] = useState<'ok' | 'falhou'>();
  const copy = async () => {
    try { await navigator.clipboard.writeText(url); setCopied('ok'); } catch { setCopied('falhou'); }
  };
  return <span className={styles.link}>
    <a href={url} target="_blank" rel="noopener noreferrer">{url} <ExternalLink size={13} aria-hidden /></a>
    <button type="button" className="btn sm" aria-label={`Copiar o endereço: ${label}`} onClick={() => void copy()}><Copy size={13} aria-hidden /> Copiar</button>
    <span role="status" className="small muted">{copied === 'ok' ? 'Endereço copiado.' : copied === 'falhou' ? 'Não deu para copiar; selecione o endereço.' : ''}</span>
  </span>;
}

/** Mensagens do vínculo selecionadas por código de erro da API. */
export function friendlyError(error: unknown): string {
  if (!(error instanceof ApiError)) return GENERIC_ERROR;
  const map: Record<string, string> = {
    owner_agent_required: 'No Portal do proprietário, em Cadastro, associe esta conta PSN ao seu console. Peça à equipe para autorizar o agente em Administração > Aprovação de consoles e tente novamente.',
    owner_terms_outdated: 'Aceite a versão vigente dos termos do proprietário para continuar',
    mfa_setup_required: 'Ative o autenticador TOTP da sua conta Time de Fora antes de vincular. Não é o código da Sony.',
    mfa_required: 'Confirme o autenticador da sua conta Time de Fora nesta sessão e retome o vínculo.',
    wrong_password: 'Não foi possível autenticar. Verifique a senha da sua conta LocaPlay e tente novamente.',
    password_required: 'Defina uma senha na sua conta antes de vincular.',
    rate_limited: 'Muitas tentativas. Aguarde alguns minutos e tente novamente.',
    psapp_identity: 'A conta PlayStation deste código não é a conta cadastrada aqui. Entre na conta correta no site da PlayStation e gere um novo código.',
    psapp_unavailable: 'Falha temporária no vínculo PSN. Aguarde um pouco e tente novamente.',
    psn_unavailable: 'Falha temporária no vínculo PSN. Aguarde um pouco e tente novamente.',
    psapp_incomplete: 'Não foi possível concluir. O cadastro ficou incompleto; recomece o vínculo.',
    psapp_relink: 'Já existe um vínculo. Desvincule o anterior e aguarde a limpeza antes de vincular de novo.',
    psapp_revision: 'Os dados mudaram. Feche e abra o passo a passo de novo.',
    psapp_notice_outdated: 'O aviso foi atualizado. Feche e abra o passo a passo para ler a versão nova.',
    app_link_busy: 'O console está em preparo ou em uso. Tente de novo quando terminar.',
    app_link_invalid: 'O tempo para concluir acabou (são 2 minutos depois da senha). Refaça a partir do código de acesso.',
    not_found: 'O vínculo do PlayStation App ainda não está liberado para uso.',
    psn_operation_pending: 'Há outra operação em andamento nesta conta PSN. Aguarde terminar e tente novamente.',
    account_disabled: 'A conta PSN está desativada. Para voltar a usá-la, é preciso reativar a conta.',
    app_link_version: 'A autorização foi atualizada. Feche e abra o passo a passo de novo.',
    auth_required: 'Sua sessão expirou. Entre novamente para continuar.',
    forbidden: 'Você não tem permissão para vincular esta conta.',
    network: 'Sem conexão com o servidor. Verifique sua internet e tente novamente.',
  };
  if (Object.hasOwn(map, error.code)) return map[error.code];
  // Erro de validação/regra (4xx) já vem do servidor em português e sem dados sensíveis.
  const detail = typeof error.data?.detail === 'string' ? error.data.detail.trim() : '';
  return error.status >= 400 && error.status < 500 && detail ? detail : GENERIC_ERROR;
}

function Art({ kind }: { kind: 'link' | 'aviso' | 'codigo' | 'senha' | 'nome' | 'pronto' }) {
  const stroke = { fill: 'none', stroke: 'currentColor', strokeWidth: 2.5, strokeLinecap: 'round', strokeLinejoin: 'round' } as const;
  return <svg className={styles.art} viewBox="0 0 220 120" role="img" aria-hidden="true">
    {kind === 'link' && <g {...stroke}>
      <rect x="18" y="38" width="62" height="44" rx="8" /><path d="M32 60h18M41 51v18" /><circle cx="64" cy="60" r="3" />
      <path d="M92 60h36" strokeDasharray="4 6" /><path d="m118 52 10 8-10 8" />
      <path d="M150 74a16 16 0 0 1 2-31 22 22 0 0 1 42 6 14 14 0 0 1 0 25z" /><path d="m164 62 8 8 14-16" /></g>}
    {kind === 'aviso' && <g {...stroke}>
      <path d="M110 18 150 30v28c0 22-16 38-40 46-24-8-40-24-40-46V30z" /><path d="M110 46v22M110 78v1" /></g>}
    {kind === 'codigo' && <g {...stroke}>
      <rect x="22" y="20" width="176" height="80" rx="10" /><path d="M22 40h176" /><circle cx="36" cy="30" r="2" /><circle cx="46" cy="30" r="2" /><circle cx="56" cy="30" r="2" />
      <rect x="70" y="24" width="112" height="12" rx="6" /><path d="M40 62h60M40 78h110" strokeDasharray="2 7" /><rect x="118" y="56" width="64" height="16" rx="5" /></g>}
    {kind === 'senha' && <g {...stroke}>
      <rect x="76" y="50" width="68" height="50" rx="9" /><path d="M90 50V38a20 20 0 0 1 40 0v12" /><circle cx="110" cy="72" r="5" /><path d="M110 77v8" /></g>}
    {kind === 'nome' && <g {...stroke}>
      <circle cx="82" cy="46" r="16" /><path d="M52 98c2-18 14-28 30-28s28 10 30 28" /><rect x="124" y="38" width="64" height="22" rx="11" /><path d="m134 49 6 6 12-12" /></g>}
    {kind === 'pronto' && <g {...stroke}><circle cx="110" cy="60" r="38" /><path d="m92 60 13 13 24-26" /></g>}
  </svg>;
}

function Dots({ step }: { step: Step }) {
  const at = FLOW.indexOf(step);
  if (at < 0) return null;
  return <>
    <p className={styles.count} aria-hidden="true">Passo {at + 1} de {FLOW.length}</p>
    <ol className={styles.dots} aria-label={`Passo ${at + 1} de ${FLOW.length}`}>
    {FLOW.map((s, i) => <li key={s} className={i < at ? styles.done : i === at ? styles.now : ''} aria-current={i === at ? 'step' : undefined}>
      <span>{i + 1}</span></li>)}</ol></>;
}

export default function PsAppLinkWizard({ base, accountLabel, mode = 'link', onClose, onChanged }: {
  /** `/admin/psn-accounts/ID` ou `/owner/psn-accounts/ID`. */
  base: string; accountLabel: string; mode?: 'link' | 'revoke'; onClose: () => void; onChanged: () => void;
}) {
  const [recoveryCode, setRecoveryCode] = useState('');
  const [step, setStep] = useState<Step>(mode === 'revoke' ? 'revogar' : 'intro');
  const [notice, setNotice] = useState<Notice>();
  const [accepted, setAccepted] = useState(false);
  const [npsso, setNpsso] = useState('');
  const [password, setPassword] = useState('');
  const [identity, setIdentity] = useState<Identity>();
  const [auth, setAuth] = useState<{ token: string; expires: number }>();
  const [busy, setBusy] = useState(false);
  // Só as etapas que consultam ou alteram a conta bloqueiam a tela; o texto é o estado real da etapa.
  const [critical, setCritical] = useState('');
  const [phase, setPhase] = useState('');
  const [error, setError] = useState('');
  const [errorId, setErrorId] = useState(0);   // reabre o aviso quando a mesma mensagem se repete
  const [left, setLeft] = useState(0);
  const heading = useRef<HTMLHeadingElement>(null);
  const carried = useRef('');   // erro que acompanha a volta a um passo anterior

  useEffect(() => { heading.current?.focus(); setError(carried.current); if (carried.current) setErrorId((n) => n + 1); carried.current = ''; }, [step]);
  useEffect(() => {
    if (step !== 'nome' || !auth) return;
    const tick = () => setLeft(Math.max(0, Math.round((auth.expires - Date.now()) / 1000)));
    tick(); const id = setInterval(tick, 1000); return () => clearInterval(id);
  }, [step, auth]);
  // Nada sensível sobrevive ao fechamento: senha e código só existem em memória desta tela.
  useEffect(() => () => { setNpsso(''); setPassword(''); }, []);

  async function guarded(task: () => Promise<void>) {
    // O texto só é limpo na ação seguinte: o bloqueio ainda fica na tela o mínimo de 500 ms.
    setCritical(''); setBusy(true); setError(''); setRecoveryCode('');
    try { await task(); } catch (e) {
      const code = e instanceof ApiError ? e.code : '';
      // Falta o segundo fator: senha e código não ficam guardados enquanto a pessoa o resolve.
      if (code === 'mfa_setup_required' || code === 'mfa_required') {
        setPassword(''); setNpsso('');
        if (step === 'senha') { carried.current = friendlyError(e); setStep('codigo'); }
      }
      setError(friendlyError(e)); setErrorId((n) => n + 1); setRecoveryCode(code);
    } finally { setBusy(false); }
  }
  const loadNotice = () => guarded(async () => {
    setNotice(await api<Notice>(`${base}/app-link/notice`));
    setStep('aviso');
  });
  async function authorize(action: 'link' | 'revoke') {
    const r = await post<{ authorization: string; expires_at: string }>(`${base}/app-link/start`,
      { password, action, version: APP_LINK_VERSION });
    const state = await api<{ revision: number; notice: Notice }>(`${base}/app-link/state?action=${action}`,
      { headers: { 'X-PSApp-Authorization': r.authorization } });
    setAuth({ token: r.authorization, expires: Date.now() + 110_000 });
    return { token: r.authorization, revision: state.revision };
  }
  const identify = () => guarded(async () => {
    setPhase('Conferindo sua senha…');
    setCritical('Conferindo sua senha…');
    const { token, revision } = await authorize('link');
    try {
      setPhase('Consultando a PlayStation. O computador do agente está buscando o nome da conta…');
      setCritical('Consultando a PlayStation para identificar a conta…');
      const found = await post<Identity>(`${base}/app-link/identify`, { authorization: token, revision, npsso: npsso.trim() });
      setIdentity(found); setStep('nome');
    } catch (e) {
      // O código foi descartado: sem voltar, a nova tentativa enviaria o campo vazio.
      carried.current = friendlyError(e); setRecoveryCode(e instanceof ApiError ? e.code : ''); setAuth(undefined); setStep('codigo');
    } finally { setNpsso(''); setPassword(''); }   // código e senha saem junto com o passo: campo vazio na tela viraria "obrigatório"
  });
  const confirm = () => guarded(async () => {
    if (!identity || !auth) return;
    setCritical('Vinculando a conta PlayStation…');
    await post(`${base}/app-link/confirm`, { authorization: auth.token, revision: identity.revision, account_id: identity.account_id,
      online_id: identity.online_id, identity_confirmed: true, identity_proof: identity.identity_proof,
      notice_version: identity.notice.version, notice_hash: identity.notice.hash, accepted: true });
    setAuth(undefined); onChanged(); setStep('pronto'); toast('ok', 'PlayStation App vinculado.');
  });
  const wrongAccount = () => { setIdentity(undefined); setAuth(undefined); setNpsso(''); setStep('codigo'); };
  const revoke = () => guarded(async () => {
    setCritical('Desvinculando o PlayStation App…');
    const { token, revision } = await authorize('revoke');
    await post(`${base}/app-link/revoke`, { authorization: token, revision });
    setPassword(''); setAuth(undefined); onChanged(); setStep('revogado'); toast('ok', 'Vínculo do PlayStation App removido.');
  });

  const title = step === 'revogar' ? 'Desvincular o PlayStation App' : step === 'revogado' ? 'Vínculo removido' : TITLES[step];
  const guided = FLOW.includes(step);
  const at = FLOW.indexOf(step);
  // Enquanto há pedido em andamento, nem Esc nem "Fechar" interrompem.
  return <Modal title={`${guided ? 'Vincular PlayStation App' : title} · ${accountLabel}`} onClose={() => { if (!busy) onClose(); }} allowEscape>
    <div className={guided ? styles.layout : undefined}>
    {guided && <aside className={styles.side}>
      <h3>Vincular console</h3>
      <p className="small muted">PS5 · {accountLabel}</p>
      <ol aria-hidden="true">{FLOW.map((s, i) => <li key={s} className={i < at ? styles.done : i === at ? styles.now : ''}><span>{i + 1}</span>{SIDE[s]}</li>)}</ol>
      <div className={styles.sideArt} aria-hidden="true"><GamepadArt /></div>
    </aside>}
    <div className={styles.wiz} aria-busy={busy}>
      <Dots step={step} />
      <h3 ref={heading} tabIndex={-1} className={styles.h}>{title}</h3>
      {/* Falta o segundo fator: o recado fica no corpo, junto do botão. Um aviso flutuante cobriria a janela e sumiria sozinho. */}
      {recoveryCode === 'mfa_setup_required' || recoveryCode === 'mfa_required'
        ? <div className="stack">
          {error && <p role="alert">{error}</p>}
          <OwnerActionRecovery code={recoveryCode} onRecovered={() => {
            setRecoveryCode(''); setError(''); toast('ok', 'Autenticação confirmada. Continue o vínculo.');
          }} />
        </div>
        : error && <Alert key={errorId} kind="error"><div className="stack"><span>{error}</span>{base.startsWith('/owner/') && recoveryCode === 'owner_terms_outdated'
          && <OwnerActionRecovery code={recoveryCode} />}</div></Alert>}

      {step === 'intro' && <>
        <p>Vamos guiar você, passo a passo, para conectar o PlayStation 5 à timedefora de forma simples e segura.</p>
        <div className={styles.cards}>
          <section><Gamepad2 size={26} aria-hidden /><h4>O que é?</h4><p>O vínculo com o PlayStation App permite ao sistema abrir o jogo certo no seu PS5 pela internet.</p></section>
          <section><ShieldCheck size={26} aria-hidden /><h4>Por que é necessário?</h4><p>Sem este vínculo, o jogo não abre sozinho e a sessão do cliente falha.</p></section>
          <section><Lock size={26} aria-hidden /><h4>Como funciona?</h4><p>Um código temporário da sua conta PlayStation gera uma chave de acesso, cifrada no computador do agente. O código <b>não é guardado</b>.</p></section>
        </div>
        <section className={styles.process}><h4>Como será o processo?</h4>
          <ol>{PROCESS.map(({ icon: Icon, text }, i) => <li key={text}><span><Icon size={24} aria-hidden /></span>{text}{i < PROCESS.length - 1 && <ArrowRight className={styles.arrow} size={18} aria-hidden />}</li>)}</ol>
        </section>
        <ul className={styles.facts}>
          <li><Clock3 size={20} aria-hidden /><span><b>Tempo estimado</b>Cerca de 3 minutos.</span></li>
          <li><KeyRound size={20} aria-hidden /><span><b>O que você precisa</b>Verificação em duas etapas ativa e a senha da sua conta aqui.</span></li>
          <li><ShieldCheck size={20} aria-hidden /><span><b>Segurança</b>O código é temporário e não fica salvo no sistema.</span></li>
        </ul>
        <div className={`${styles.actions} ${styles.end}`}><button className="btn" disabled={busy} onClick={onClose}>Agora não</button>
          <button className="btn primary" disabled={busy} onClick={() => void loadNotice()}>{busy ? 'Carregando o aviso…' : 'Começar agora'}</button></div></>}

      {step === 'aviso' && notice && <>
        <Art kind="aviso" />
        <blockquote className={styles.notice} style={{ textAlign: 'justify', hyphens: 'auto' }}>{notice.text.split(/(https?:\/\/\S+)/).map((part, i) => /^https?:/.test(part)
          ? <a key={i} href={part} target="_blank" rel="noopener noreferrer">{part}</a> : part)}</blockquote>
        <Switch label="Li, compreendi os riscos e autorizo o vínculo desta conta." checked={accepted} onChange={setAccepted} />
        <div className={styles.actions}><button className="btn primary" disabled={!accepted} onClick={() => setStep('codigo')}>Continuar</button>
          <button className="btn" onClick={() => setStep('intro')}>Voltar</button></div></>}

      {step === 'codigo' && <>
        <Art kind="codigo" />
        <LinkVideoGuide guideKey="app" />
        <ol className={styles.steps}>
          <li>Abra uma <b>janela anônima</b> (Ctrl+Shift+N no Chrome e no Edge; no celular, menu do navegador › nova guia anônima).</li>
          <li>Nela, abra o <b>site da PlayStation</b> e entre na conta <b>{accountLabel}</b> (a mesma usada no console).
            <SonyLink url={SONY_SITE_URL} label="site da PlayStation" /></li>
          <li>Na <b>mesma janela anônima</b>, abra o endereço do código.
            <SonyLink url={SONY_CODE_URL} label="página do código" /></li>
          <li>Vai aparecer um texto parecido com <code>{'{"npsso":"abc…"}'}</code>. Copie só o código, sem as aspas.</li>
          <li>Cole o código no campo abaixo.</li>
        </ol>
        <Field label="Código de acesso (NPSSO)" help="Código temporário copiado da página da Sony, sem as aspas." hint="Fica só nesta tela. Não é salvo no navegador nem no sistema.">
          <input type="password" autoComplete="off" spellCheck={false} maxLength={4096} value={npsso} onChange={(e) => setNpsso(e.target.value)} />
        </Field>
        <p className="small muted">Não compartilhe este código com ninguém: ele dá acesso à sua conta PlayStation.</p>
        <div className={styles.actions}><button className="btn primary" disabled={!npsso.trim()} onClick={() => setStep('senha')}>Continuar</button>
          <button className="btn" onClick={() => setStep('aviso')}>Voltar</button></div></>}

      {step === 'senha' && <form className="stack" onSubmit={(e) => { e.preventDefault(); void identify(); }}>
        <Art kind="senha" />
        <p>Para sua segurança, digite a senha da sua conta criada no Time de Fora. Depois disso você tem <b>2 minutos</b> para terminar.</p>
        <Field label="Sua senha" help="Senha que você usa para entrar no Time de Fora."><input type="password" required autoComplete="current-password" maxLength={128} value={password} onChange={(e) => setPassword(e.target.value)} /></Field>
        {busy && <p className={styles.loading} role="status"><Loader2 size={18} className="spin" aria-hidden /> {phase || 'Aguarde…'}</p>}
        <div className={styles.actions}><button className="btn primary" disabled={busy || !password}>{busy ? 'Aguarde…' : 'Confirmar e consultar a conta'}</button>
          <button type="button" className="btn" disabled={busy} onClick={() => setStep('codigo')}>Voltar</button></div></form>}

      {step === 'nome' && identity && <>
        <Art kind="nome" />
        <p>Esta é a conta PlayStation encontrada. Confira se é a sua:</p>
        <p className={styles.who}><b>{identity.online_id}</b></p>
        <p className="small muted" role="timer">Tempo para concluir: {Math.floor(left / 60)}:{String(left % 60).padStart(2, '0')}</p>
        <div className={styles.actions}><button className="btn primary" disabled={busy || left === 0} onClick={() => void confirm()}>{busy ? 'Vinculando…' : 'É a minha conta, vincular'}</button>
          <button className="btn" disabled={busy} onClick={wrongAccount}>Não é a minha conta</button></div></>}

      {step === 'pronto' && <>
        <Art kind="pronto" />
        <p className={styles.ok}><CheckCircle2 size={20} aria-hidden /> <b>PlayStation App vinculado.</b></p>
        <p>O console já pode abrir jogos pela nuvem. A lista de jogos instalados é atualizada a cada 5 minutos.</p>
        <div className={styles.actions}><button className="btn primary" onClick={onClose}>Concluir</button></div></>}

      {step === 'revogar' && <form className="stack" onSubmit={(e) => { e.preventDefault(); void revoke(); }}>
        <p>Ao desvincular, o console deixa de abrir jogos pela nuvem até você vincular de novo. A chave guardada no agente é apagada.</p>
        <p className="small muted">Se a limpeza no agente ficou pendente, confirme a senha de novo para repeti-la.</p>
        <p className="small muted">Se houver preparo ou sessão em andamento, aguarde o fim. Em emergência, só o superadministrador pode encerrar a sessão antes.</p>
        <Field label="Sua senha" help="Senha que você usa para entrar no Time de Fora."><input type="password" required autoComplete="current-password" maxLength={128} value={password} onChange={(e) => setPassword(e.target.value)} /></Field>
        <div className={styles.actions}><button className="btn danger" disabled={busy || !password}>{busy ? 'Desvinculando…' : 'Desvincular'}</button>
          <button type="button" className="btn" disabled={busy} onClick={onClose}>Cancelar</button></div></form>}

      {step === 'revogado' && <><p className={styles.ok}><CheckCircle2 size={20} aria-hidden /> <b>Vínculo removido.</b></p>
        <div className={styles.actions}><button className="btn primary" onClick={onClose}>Fechar</button></div></>}
    </div>
    </div>
    <BusyOverlay active={busy && Boolean(critical)} level={3} title="PlayStation App" message={critical} stalledHref={null}
      stalledMessage="O pedido continua em andamento. Recarregue a página e confira o estado da conta antes de tentar de novo." />
  </Modal>;
}
