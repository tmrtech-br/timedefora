'use client';
import { useEffect, useRef, useState } from 'react';
import { ArrowRight, Check, CheckCircle2, Clock3, Cloud, Copy, ExternalLink, Gamepad2, KeyRound, Laptop, Loader2, Lock, ShieldAlert, ShieldCheck, Smartphone, UserCheck } from 'lucide-react';
import { Alert, Field, Modal, Switch } from '@/components/ui';
import { toast } from '@/components/Toaster';
import { api, ApiError, post } from '@/lib/api';
import { OwnerActionRecovery } from '@/components/owner/OwnerActionRecovery';
import LinkVideoGuide from '@/components/LinkVideoGuide';
import styles from './PsAppLinkWizard.module.css';
import { BusyButton, BusyOverlay } from '@/components/busy/Busy';
import { useActing } from '@/components/busy/useActing';
import { useKeepOpen } from '@/components/useKeepOpen';

/** MEL-0074 PR 5: passo a passo do vínculo do PlayStation App (admin e proprietário). */
export type AppLinkState = 'incomplete' | 'active' | 'revoked';
export const APP_LINK_LABEL: Record<string, string> = { incomplete: 'Falta vincular', active: 'Vinculado', revoked: 'Desvinculado' };
export const APP_LINK_VERSION = 'ps-app-link-security-v1';
const SONY_SITE_URL = 'https://www.playstation.com/pt-br/';
const GENERIC_ERROR = 'Não foi possível concluir agora. Tente novamente.';
const SONY_CODE_URL = 'https://ca.account.sony.com/api/v1/ssocookie';
const EXPIRED_ERROR = 'O tempo para concluir acabou (são 2 minutos depois da senha). Refaça a partir do código de acesso.';

type Notice = { version: string; text: string; hash: string };
type Identity = { account_id: string; online_id: string; revision: number; identity_proof: string; notice: Notice };
type Step = 'intro' | 'aviso' | 'codigo' | 'senha' | 'nome' | 'pronto' | 'revogar' | 'revogado';
const needsMfa = (code: string) => code === 'mfa_setup_required' || code === 'mfa_required';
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
    app_link_invalid: EXPIRED_ERROR,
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

/** Controle desenhado em linha, sem logotipo nem símbolos de marca. */
function PadArt() {
  return <svg viewBox="0 0 220 150" aria-hidden="true">
    <path d="M62 30c14-6 82-6 96 0 26 8 44 56 46 92 1 18-18 24-30 8l-22-28H68l-22 28c-12 16-31 10-30-8 2-36 20-84 46-92z" fill="#1d1830" stroke="#9b6cf0" strokeWidth="2" />
    <rect x="78" y="30" width="64" height="36" rx="9" fill="#110e1d" stroke="#6d4bb0" />
    <path d="M48 50h9v10h10v9H57v10h-9V69H38v-9h10z" fill="#c7b2ff" opacity=".85" />
    <g fill="none" stroke="#c7b2ff" strokeWidth="2">{[[170, 49], [184, 63], [170, 77], [156, 63]].map(([x, y]) => <circle key={`${x}-${y}`} cx={x} cy={y} r="6" />)}</g>
    <g fill="#0d0b16" stroke="#6d4bb0" strokeWidth="3"><circle cx="85" cy="86" r="13" /><circle cx="135" cy="86" r="13" /></g>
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
  const { act } = useActing();
  // Só as etapas que consultam ou alteram a conta bloqueiam a tela; o texto é o estado real da etapa.
  const [critical, setCritical] = useState('');
  const [phase, setPhase] = useState('');
  const [error, setError] = useState('');
  const [errorId, setErrorId] = useState(0);   // reabre o aviso quando a mesma mensagem se repete
  const [confirmed, setConfirmed] = useState('');   // recado depois do segundo fator
  const [left, setLeft] = useState(0);
  const heading = useRef<HTMLHeadingElement>(null);
  const carried = useRef('');   // erro que acompanha a volta a um passo anterior
  const scroller = useRef<HTMLDivElement>(null);
  const refocus = useRef(false);   // devolver o foco ao título quando a janela do segundo fator sair
  // Com pedido em andamento, nem Esc nem o "Voltar" do Android fecham ou escondem a janela.
  const keep = useKeepOpen(busy);

  useEffect(() => { if (scroller.current) scroller.current.scrollTop = 0; heading.current?.focus({ preventScroll: true }); setConfirmed(''); setError(carried.current); if (carried.current) setErrorId((n) => n + 1); carried.current = ''; }, [step]);
  useEffect(() => {
    if (step !== 'nome' || !auth) return;
    const tick = () => setLeft(Math.max(0, Math.round((auth.expires - Date.now()) / 1000)));
    tick(); const id = setInterval(tick, 1000); return () => clearInterval(id);
  }, [step, auth]);
  // Nada sensível sobrevive ao fechamento: senha e código só existem em memória desta tela.
  useEffect(() => () => { setNpsso(''); setPassword(''); }, []);

  function guarded(task: () => Promise<void>) {
    return act('wizard', async () => {
      // O texto só é limpo na ação seguinte: o bloqueio ainda fica na tela o mínimo de 500 ms.
      setCritical(''); setBusy(true); setError(''); setConfirmed('');
      // O segundo fator pendente só sai quando confirmado: voltar ao começo não libera os campos que o servidor recusaria.
      setRecoveryCode((pending) => needsMfa(pending) ? pending : '');
      try { await task(); } catch (e) {
        const code = e instanceof ApiError ? e.code : '';
        // Falta o segundo fator: senha e código não ficam guardados enquanto a pessoa o resolve.
        if (code === 'mfa_setup_required' || code === 'mfa_required') {
          setPassword(''); setNpsso('');
          // A autorização anterior não vale depois de um novo segundo fator: o vínculo recomeça no código.
          if (step === 'senha' || step === 'nome') { carried.current = friendlyError(e); setIdentity(undefined); setAuth(undefined); setStep('codigo'); }
        }
        setError(friendlyError(e)); setErrorId((n) => n + 1); setRecoveryCode((pending) => needsMfa(pending) && !needsMfa(code) ? pending : code);
      } finally { setBusy(false); }
    });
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
    setLeft(110);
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
  const wrongAccount = () => { setError(''); setIdentity(undefined); setAuth(undefined); setNpsso(''); setStep('codigo'); };
  const revoke = () => guarded(async () => {
    setCritical('Conferindo sua senha…');
    const { token, revision } = await authorize('revoke');
    setCritical('Desvinculando o PlayStation App…');
    await post(`${base}/app-link/revoke`, { authorization: token, revision });
    setPassword(''); setAuth(undefined); onChanged(); setStep('revogado'); toast('ok', 'Vínculo do PlayStation App removido.');
  });

  // Segundo fator pendente: nada de digitar código ou senha, que o pedido recusaria.
  const waitingMfa = needsMfa(recoveryCode);
  // Só depois que a janela do segundo fator desmonta: enquanto aberta, o resto da tela não recebe foco.
  useEffect(() => {
    if (!refocus.current || waitingMfa) return;
    refocus.current = false;
    heading.current?.focus({ preventScroll: true });
  }, [waitingMfa]);
  const termsAction = base.startsWith('/owner/') && recoveryCode === 'owner_terms_outdated' && <OwnerActionRecovery code={recoveryCode} />;
  const title = step === 'revogar' ? 'Desvincular o PlayStation App' : step === 'revogado' ? 'Vínculo removido' : TITLES[step];
  const guided = FLOW.includes(step);
  const at = FLOW.indexOf(step);
  // Enquanto há pedido em andamento, nem Esc nem "Fechar" interrompem.
  return <Modal title={`${guided ? 'Vincular PlayStation App' : title} · ${accountLabel}`} onClose={() => { if (!busy) onClose(); }} allowEscape
    className={`${styles.window} ${guided ? '' : styles.compact}`}>
    <div ref={keep} className={styles.layout}>
    {guided && <aside className={styles.side}>
      <h3>Vincular console</h3>
      <p className="small muted">PS5 · {accountLabel}</p>
      <ol aria-hidden="true">{FLOW.map((s, i) => <li key={s} className={i < at ? styles.done : i === at ? styles.now : ''}>
        <span>{i < at ? <Check size={13} strokeWidth={3} /> : i + 1}</span>{SIDE[s]}</li>)}</ol>
      <div className={styles.sideArt} aria-hidden="true"><PadArt /></div>
    </aside>}
    <div ref={scroller} className={styles.wiz} aria-busy={busy}>
      <Dots step={step} />
      <h3 ref={heading} tabIndex={-1} className={styles.h}>{title}</h3>
      {/* Falta o segundo fator: o recado fica no corpo, junto do botão. Um aviso flutuante cobriria a janela e sumiria sozinho. */}
      {confirmed && <p role="status"><b>{confirmed}</b></p>}
      {waitingMfa
        ? <div className="stack">
          {error && <p role="alert">{error}</p>}
          <OwnerActionRecovery code={recoveryCode} onRecovered={() => {
            setRecoveryCode(''); setError('');
            setConfirmed(step === 'codigo' ? 'MFA confirmado: cole o código de novo e digite a senha.'
              : step === 'revogar' ? 'MFA confirmado: digite de novo a senha.' : 'MFA confirmado: tente de novo.');
            refocus.current = true;
          }} autoOpen />
          <p className="small"><b>Para continuar, clique em {recoveryCode === 'mfa_setup_required' ? 'Ativar MFA' : 'Confirmar MFA'}.</b></p>
        </div>
        // No passo de vincular o erro vai para junto dos botões: o aviso flutuante cobria o título e o "Fechar".
        : error && step !== 'nome' && <Alert key={errorId} kind="error"><div className="stack"><span>{error}</span>{termsAction}</div></Alert>}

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
        <div className={`${styles.actions} ${styles.row}`}><button className="btn" disabled={busy} onClick={onClose}>Agora não</button>
          <BusyButton className="btn primary" busy={busy} busyLabel="Carregando o aviso…" onClick={() => void loadNotice()}>Começar agora</BusyButton></div></>}

      {step === 'aviso' && notice && <>
        <div className={styles.hero}><ShieldAlert aria-hidden />
        <blockquote className={styles.notice} style={{ textAlign: 'justify', hyphens: 'auto' }}>{notice.text.split(/(https?:\/\/\S+)/).map((part, i) => /^https?:/.test(part)
          ? <a key={i} href={part} target="_blank" rel="noopener noreferrer">{part}</a> : part)}</blockquote></div>
        <Switch className={styles.consent} label="Li, compreendi os riscos e autorizo o vínculo desta conta." checked={accepted} onChange={setAccepted} />
        <div className={styles.actions}><button className="btn primary" disabled={!accepted} onClick={() => setStep('codigo')}>Continuar</button>
          <button className="btn" onClick={() => setStep('intro')}>Voltar</button></div></>}

      {step === 'codigo' && <>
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
          <input type="password" autoComplete="off" spellCheck={false} maxLength={4096} disabled={waitingMfa} value={npsso} onChange={(e) => setNpsso(e.target.value)} />
        </Field>
        <p className="small muted">Não compartilhe este código com ninguém: ele dá acesso à sua conta PlayStation.</p>
        <div className={styles.actions}><button className="btn primary" disabled={waitingMfa || !npsso.trim()} onClick={() => setStep('senha')}>Continuar</button>
          <button className="btn" onClick={() => setStep('aviso')}>Voltar</button></div></>}

      {step === 'senha' && <form className="stack" onSubmit={(e) => { e.preventDefault(); void identify(); }}>
        <div className={styles.hero}><Lock aria-hidden />
          <p>Para sua segurança, digite a senha da sua conta criada no Time de Fora. Depois disso você tem <b>2 minutos</b> para terminar.</p></div>
        <Field label="Sua senha" help="Senha que você usa para entrar no Time de Fora."><input type="password" required autoComplete="current-password" maxLength={128} disabled={busy} value={password} onChange={(e) => setPassword(e.target.value)} /></Field>
        {busy && <p className={styles.loading} role="status"><Loader2 size={18} className="spin" aria-hidden /> {phase || 'Aguarde…'}</p>}
        <div className={styles.actions}><BusyButton type="submit" className="btn primary" busy={busy} busyLabel="Verificando…" disabled={busy || !password}>Confirmar e consultar a conta</BusyButton>
          <button type="button" className="btn" disabled={busy} onClick={() => setStep('codigo')}>Voltar</button></div></form>}

      {step === 'nome' && identity && <>
        <div className={styles.hero}><UserCheck aria-hidden />
          <p>Esta é a conta PlayStation encontrada. Confira se é a sua:</p>
          <p className={styles.who}><b>{identity.online_id}</b></p>
          <p className={styles.timer} role="timer">Tempo para concluir: {Math.floor(left / 60)}:{String(left % 60).padStart(2, '0')}</p></div>
        <div className={styles.actions}>
          {!busy && !waitingMfa && (error || left === 0) && <div role="alert" className={`stack ${styles.expired}`}><span>{left === 0 ? EXPIRED_ERROR : error}</span>{termsAction}</div>}
          <BusyButton className="btn primary" busy={busy} busyLabel="Vinculando…" disabled={left === 0} onClick={() => void confirm()}>É a minha conta, vincular</BusyButton>
          <button className="btn" disabled={busy} onClick={wrongAccount}>Não é a minha conta</button></div></>}

      {step === 'pronto' && <>
        <div className={`${styles.hero} ${styles.ok}`}><CheckCircle2 aria-hidden />
          <p><b>PlayStation App vinculado.</b></p>
          <p>O console já pode abrir jogos pela nuvem. A lista de jogos instalados é atualizada a cada 5 minutos.</p></div>
        <div className={styles.actions}><button className="btn primary" onClick={onClose}>Concluir</button></div></>}

      {step === 'revogar' && <form className="stack" onSubmit={(e) => { e.preventDefault(); void revoke(); }}>
        <p>Ao desvincular, o console deixa de abrir jogos pela nuvem até você vincular de novo. A chave guardada no agente é apagada.</p>
        <p className="small muted">Se a limpeza no agente ficou pendente, confirme a senha de novo para repeti-la.</p>
        <p className="small muted">Se houver preparo ou sessão em andamento, aguarde o fim. Em emergência, só o superadministrador pode encerrar a sessão antes.</p>
        <Field label="Sua senha" help="Senha que você usa para entrar no Time de Fora."><input type="password" required autoComplete="current-password" maxLength={128} disabled={busy || waitingMfa} value={password} onChange={(e) => setPassword(e.target.value)} /></Field>
        <div className={styles.actions}><BusyButton type="submit" className="btn danger" busy={busy} busyLabel="Desvinculando…" disabled={busy || waitingMfa || !password}>Desvincular</BusyButton>
          <button type="button" className="btn" disabled={busy} onClick={onClose}>Cancelar</button></div></form>}

      {step === 'revogado' && <><div className={`${styles.hero} ${styles.ok}`}><CheckCircle2 aria-hidden /><p><b>Vínculo removido.</b></p></div>
        <div className={styles.actions}><button className="btn primary" onClick={onClose}>Fechar</button></div></>}
    </div>
    </div>
    <BusyOverlay active={busy && Boolean(critical)} level={3} title="PlayStation App" message={critical} stalledHref={null}
      stalledMessage="O pedido continua em andamento. Recarregue a página e confira o estado da conta antes de tentar de novo." />
  </Modal>;
}
