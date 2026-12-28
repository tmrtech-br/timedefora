'use client';
import { FieldHelp } from '@/components/ui';
import { useEffect, useId, useRef, useState } from 'react';
import { AlertTriangle, CheckCircle2, ExternalLink, Gamepad2, Info, KeyRound, Loader2, Lock, RefreshCw, Search, ShieldCheck, Smartphone } from 'lucide-react';
import { ApiError, patch, post } from '@/lib/api';
import { getLinkSteps, firstOpenStep, isExpiredLogin, isLinkComplete, type LinkAccount, type LinkStepKey } from '@/lib/psnLinkSteps';
import PsAppLinkWizard from '@/components/PsAppLinkWizard';
import LinkVideoGuide from '@/components/LinkVideoGuide';
import styles from './PsnLinkWizard.module.css';
import { BusyButton, BusyOverlay } from '@/components/busy/Busy';

export type WizardAccount = LinkAccount & { id: string; label: string; online_id?: string | null };
type Device = { name: string; remoteplay_enabled: boolean; message?: string | null; platform?: string };
type Feedback = { kind: 'ok' | 'fail' | 'info'; text: string };

const ICON: Record<LinkStepKey, typeof KeyRound> = { sony: KeyRound, app: Smartphone, query: Gamepad2 };
const TITLE: Record<LinkStepKey, string> = {
  sony: 'Conta Sony: entre e teste o login',
  app: 'PlayStation App: autorize o acesso ao console',
  query: 'Consultar PS5: confirme que o PS5 aparece na conta',
};
const LEAD: Record<LinkStepKey, string> = {
  sony: 'Você entra na conta PlayStation do console no site oficial da Sony, copia o endereço de retorno e cola aqui. O vínculo só vale depois que o teste passa.',
  app: 'Esta etapa autoriza o sistema a abrir os jogos no PS5 pela conta Sony. Ela só libera depois do login Sony testado.',
  query: 'A verificação final lista os PS5 da conta na Sony. O vínculo só é concluído quando o seu PS5 aparece.',
};
const START_MESSAGE = 'Não foi possível iniciar o login Sony. Tente novamente.';

/** Mensagem segura de um erro de API: o servidor já responde em português e sem tokens ou credenciais. */
function messageOf(error: unknown, fallback: string): string {
  if (error instanceof ApiError) return error.message || fallback;
  return fallback;
}

/**
 * Cards 386/387: assistente do vínculo PSN, o mesmo no admin (Contas PSN > Ações) e no cadastro do proprietário.
 * Etapas na ordem: Conta Sony (login oficial + teste), PlayStation App e Consultar PS5. Cada etapa só libera depois da
 * anterior e o servidor recusa as chamadas fora de ordem, então esta tela só reflete o estado real da conta.
 */
export default function PsnLinkWizard({ scope, account, appLinkOn, includePs5 = true, consoleId, onChanged, extra }: {
  scope: 'admin' | 'owner'; account: WizardAccount; appLinkOn: boolean; consoleId?: string;
  /** PS4 não tem PlayStation App nem consulta PS5: só a etapa Conta Sony. */
  includePs5?: boolean;
  onChanged: () => Promise<void> | void;
  /** Ações de gestão (desvincular, importar) exibidas no rodapé quando o vínculo já existe. */
  extra?: React.ReactNode;
}) {
  const base = `/${scope}/psn-accounts/${account.id}`;
  const steps = getLinkSteps(account, appLinkOn, includePs5);
  const complete = isLinkComplete(steps);
  const open = firstOpenStep(steps);
  const [viewing, setViewing] = useState<LinkStepKey>(open ?? 'query');
  const [busy, setBusy] = useState('');
  const [feedback, setFeedback] = useState<Feedback>();
  const [loginUrl, setLoginUrl] = useState('');
  const [redirect, setRedirect] = useState('');
  const [expired, setExpired] = useState(false);
  const [opened, setOpened] = useState(false);   // o link atual já foi aberto
  const [devices, setDevices] = useState<Device[]>();
  const [appMode, setAppMode] = useState<'link' | 'revoke'>();
  const headingRef = useRef<HTMLHeadingElement>(null);
  const ids = { url: useId(), hint: useId() };
  const previousOpen = useRef(open);

  // Ao concluir uma etapa, a tela passa sozinha para a próxima; o que a pessoa digitou nunca é apagado por um erro.
  useEffect(() => {
    if (previousOpen.current !== open) {
      previousOpen.current = open;
      if (open) setViewing(open);   // o aviso de sucesso da etapa anterior continua visível na próxima
    }
  }, [open]);
  useEffect(() => { headingRef.current?.focus({ preventScroll: true }); }, [viewing]);
  // Nada sensível sobrevive ao fechamento: a URL de retorno só existe em memória desta tela.
  useEffect(() => () => { setRedirect(''); }, []);

  const view: LinkStepKey = steps.some((s) => s.key === viewing && s.status !== 'locked') ? viewing : (open ?? 'query');
  const Icon = ICON[view];
  const sonyDone = steps[0].status === 'done';
  const disabledAccount = account.status === 'disabled' && scope === 'owner';
  const needsAgent = scope === 'admin' && !account.agent_id;
  // Card 526: login/start não muda o estado da conta; refazer em conta testada precisa abrir o passo a passo mesmo assim.
  const showLogin = !sonyDone || Boolean(loginUrl) || expired;

  async function run(label: string, task: () => Promise<Feedback | void>) {
    setBusy(label); setFeedback(undefined);
    try {
      const result = await task();
      if (result) setFeedback(result);
    } catch (error) {
      setFeedback({ kind: 'fail', text: messageOf(error, 'Não foi possível concluir a ação agora. Tente novamente.') });
    } finally { setBusy(''); }
  }

  const startLogin = () => run('start', async () => {
    // Link e texto atuais só saem quando o novo chega: zerar antes piscava o painel "testada".
    try {
      if (account.status === 'disabled' && scope === 'admin') { await patch(`/admin/psn-accounts/${account.id}`, { status: 'pending' }); await onChanged(); }
      const response = await post<{ login_url: string }>(`${base}/login/start`);
      setLoginUrl(response.login_url); setRedirect(''); setExpired(false); setOpened(false);
      return { kind: 'info', text: 'Login pronto. Abra a página da Sony; o endereço vale por 10 minutos.' };
    } catch (error) {
      return { kind: 'fail', text: messageOf(error, START_MESSAGE) };
    }
  });

  const cancelLogin = () => {
    setLoginUrl(''); setRedirect(''); setExpired(false); setFeedback(undefined);
    headingRef.current?.focus({ preventScroll: true });
  };

  /** Concluir login e já testar: o vínculo Sony só é aceito depois do teste bem-sucedido. */
  const finishAndTest = () => run('finish', async () => {
    try {
      await post(`${base}/login/finish`, { redirect_url: redirect.trim() });
    } catch (error) {
      if (error instanceof ApiError && isExpiredLogin(error.code, error.message)) {
        setRedirect(''); setLoginUrl(''); setExpired(true);
        return { kind: 'fail', text: 'O endereço de login da Sony expirou ou já foi usado. Gere um novo login e cole o novo endereço de retorno.' };
      }
      // Erro recuperável (URL incompleta/errada): o texto colado fica no campo para ser corrigido.
      return { kind: 'fail', text: messageOf(error, 'Não foi possível validar o endereço. Confira se copiou a URL completa e tente novamente.') };
    }
    setLoginUrl(''); setRedirect('');
    await onChanged();
    return testLogin();
  });

  async function testLogin(): Promise<Feedback> {
    try {
      const result = await post<{ ok: boolean; message?: string }>(`${base}/test`);
      await onChanged();
      if (!result.ok) {
        const text = result.message || 'A Sony não confirmou o login desta conta.';
        return { kind: 'fail', text: `${text} Refaça o login Sony para continuar.` };
      }
      return { kind: 'ok', text: 'Login Sony testado com sucesso. Conta autenticada.' };
    } catch (error) {
      await onChanged();
      return { kind: 'fail', text: `O login foi feito, mas o teste falhou: ${messageOf(error, 'tente testar novamente.')}` };
    }
  }

  const retest = () => run('test', testLogin);

  const queryPs5 = () => run('query', async () => {
    setDevices(undefined);
    const response = scope === 'owner'
      ? await post<{ devices: Device[]; queried: boolean }>(`${base}/ps5-query`, { console_id: consoleId ?? null })
      : await post<{ devices: Device[] }>(`${base}/devices`);
    const list = (response.devices ?? []).filter((d) => !d.platform || d.platform === 'PS5');
    setDevices(list);
    await onChanged();
    if (!list.length) {
      return { kind: 'fail', text: 'A Sony não retornou nenhum PS5 nesta conta. Confirme que o PS5 está ligado ou em repouso, conectado à internet e com o Remote Play (Uso Remoto) ativado, e consulte de novo.' };
    }
    return { kind: 'ok', text: list.length === 1 ? 'PS5 encontrado na conta. Verificação concluída.' : `${list.length} consoles PS5 encontrados na conta. Verificação concluída.` };
  });

  const sonyBusy = busy === 'start' || busy === 'finish' || busy === 'test';

  return <div className={styles.wizard}>
    <p className={styles.counter} aria-hidden="true">Etapa {steps.findIndex((s) => s.key === view) + 1} de {steps.length}</p>
    <ol className={styles.progress} style={{ ['--steps' as string]: steps.length }} aria-label="Etapas do vínculo PSN">
      {steps.map((step, index) => <li key={step.key}>
        <button type="button" disabled={step.status === 'locked' || Boolean(busy)} onClick={() => { setViewing(step.key); setFeedback(undefined); }}
          aria-current={view === step.key ? 'step' : undefined} aria-label={`Etapa ${index + 1}: ${step.label}, ${step.stateLabel.toLowerCase()}`}
          className={`${styles.tab} ${step.status === 'done' ? styles.done : step.status === 'warn' ? styles.warn : view === step.key ? styles.current : ''}`}>
          <span className={styles.num} aria-hidden="true">{step.status === 'done' ? <CheckCircle2 size={16} /> : index + 1}</span>
          <span className={styles.tabText}><span className={styles.tabTitle}>{step.label}</span><span className={styles.tabState}>{step.stateLabel}</span></span>
        </button>
      </li>)}
    </ol>

    {complete && <p className={styles.complete} role="status"><CheckCircle2 size={20} aria-hidden="true" /> Vínculo PSN completo: Conta Sony{appLinkOn ? ', PlayStation App' : ''}{includePs5 ? ' e PS5 verificados' : ' testada'}.</p>}

    <section className={styles.panel} aria-labelledby={ids.hint} aria-busy={Boolean(busy)}>
      <div className={styles.panelHead}>
        <span className={styles.panelIcon} aria-hidden="true"><Icon size={20} /></span>
        <div>
          <h3 id={ids.hint} ref={headingRef} tabIndex={-1} className={styles.panelTitle}>{TITLE[view]}</h3>
          <p className={styles.lead}>{LEAD[view]}</p>
        </div>
      </div>

      {view === 'sony' && <>
        {needsAgent && <p className={`${styles.feedback} ${styles.locked}`}><Lock size={16} aria-hidden="true" /> Associe um agente Windows à conta para vincular o login Sony.</p>}
        {disabledAccount && <p className={`${styles.feedback} ${styles.locked}`}><Lock size={16} aria-hidden="true" /> Esta conta está desativada. Para voltar a usá-la, é preciso reativar a conta.</p>}
        <LinkVideoGuide key="sony" guideKey="sony" />
        {!showLogin ? <>
          <p className={`${styles.feedback} ${styles.ok}`} role="status"><CheckCircle2 size={18} aria-hidden="true" />
            <span>Conta Sony vinculada e testada{account.online_id ? <>: <b>{account.online_id}</b></> : ''}. Se a Sony pedir um novo login, refaça o vínculo abaixo.</span></p>
          <div className={styles.actions}>
            <button type="button" className="btn" disabled={Boolean(busy) || needsAgent} onClick={() => void retest()}>
              {busy === 'test' ? <Loader2 size={16} className={styles.spin} aria-hidden="true" /> : <ShieldCheck size={16} aria-hidden="true" />} Testar novamente</button>
            <BusyButton className="btn" busy={busy === 'start'} busyLabel="Gerando login…" disabled={Boolean(busy) || needsAgent} onClick={() => void startLogin()}><RefreshCw size={16} aria-hidden="true" /> Refazer login Sony</BusyButton>
          </div>
        </> : <>
          <ol className={styles.steps}>
            <li className={(loginUrl ? opened : account.status === 'linked' && !expired) ? styles.doneItem : undefined}><div className={styles.stepBody}>
              <span><b>Abra o login oficial da Sony.</b> Ele abre em uma nova aba, na página da própria Sony.</span>
              <div className={styles.actions}>
                {!loginUrl && <BusyButton className="btn primary" busy={busy === 'start'} busyLabel="Gerando login…" disabled={Boolean(busy) || needsAgent || disabledAccount} onClick={() => void startLogin()}>
                  <KeyRound size={16} aria-hidden="true" />
                  {expired ? 'Gerar novo login Sony' : 'Iniciar login Sony'}</BusyButton>}
                {/* Enquanto o novo endereço não chega, o antigo não abre. */}
                {loginUrl && busy === 'start' && <button type="button" className="btn primary" disabled><ExternalLink size={16} aria-hidden="true" /> Abrir login Sony</button>}
                {loginUrl && busy !== 'start' && <a className="btn primary" href={loginUrl} target="_blank" rel="noopener noreferrer" onClick={() => setOpened(true)} onAuxClick={(e) => { if (e.button === 1) setOpened(true); }}><ExternalLink size={16} aria-hidden="true" /> Abrir login Sony</a>}
                {loginUrl && <BusyButton className="btn" busy={busy === 'start'} busyLabel="Gerando login…" disabled={Boolean(busy)} onClick={() => void startLogin()}><RefreshCw size={16} aria-hidden="true" /> Gerar outro</BusyButton>}
                {loginUrl && <button type="button" className="btn" disabled={Boolean(busy)} onClick={cancelLogin}>Cancelar</button>}
              </div>
            </div></li>
            <li><div className={styles.stepBody}><span><b>Entre na conta PlayStation usada no console.</b></span></div></li>
            <li><div className={styles.stepBody}>
              <span><b>Copie a URL completa de retorno.</b> Depois do login, a página pode aparecer em branco ou com um aviso: é normal. Copie o endereço inteiro da barra do navegador.</span>
              <span className={styles.hint}>Ele começa com <code>https://remoteplay.dl.playstation.net/remoteplay/redirect?code=</code>. O endereço vale por 10 minutos e só pode ser usado uma vez.</span>
            </div></li>
            <li><div className={styles.stepBody}>
              <div className="field-label"><label htmlFor={ids.url}><b>Cole a URL aqui e valide.</b></label>
                <FieldHelp text="Endereço que aparece no navegador depois de entrar na conta Sony." /></div>
              <textarea id={ids.url} className={styles.urlBox} rows={1} maxLength={8192} autoComplete="off" spellCheck={false}
                placeholder="https://remoteplay.dl.playstation.net/remoteplay/redirect?code=…" value={redirect}
                disabled={!loginUrl || Boolean(busy)} onChange={(event) => setRedirect(event.target.value)} />
              <div className={styles.actions}>
                <button type="button" className="btn primary" disabled={!loginUrl || !redirect.trim() || Boolean(busy)} onClick={() => void finishAndTest()}>
                  {busy === 'finish' ? <><Loader2 size={16} className={styles.spin} aria-hidden="true" /> Validando e testando…</> : <><ShieldCheck size={16} aria-hidden="true" /> Validar e testar login</>}</button>
                {account.status === 'linked' && !account.sony_tested && <button type="button" className="btn" disabled={Boolean(busy)} onClick={() => void retest()}>
                  {busy === 'test' ? <Loader2 size={16} className={styles.spin} aria-hidden="true" /> : null} Testar login já feito</button>}
              </div>
            </div></li>
          </ol>
          {account.status === 'linked' && !account.sony_tested && !feedback && <p className={`${styles.feedback} ${styles.info}`}><Info size={18} aria-hidden="true" />
            <span>O login foi feito, mas ainda não foi testado. Use <b>Testar login já feito</b> ou refaça o login.</span></p>}
        </>}
      </>}

      {view === 'app' && (() => {
        const appStatus = steps.find((s) => s.key === 'app')?.status;
        const reachable = sonyDone || appStatus === 'done' || appStatus === 'warn';   // desvincular/limpar nunca fica preso a uma Sony expirada
        return <>
          <LinkVideoGuide key="app" guideKey="app" hint="O mesmo botão aparece dentro do assistente, no passo 3 (Obter o código)." />
          {!sonyDone && !reachable ? <p className={`${styles.feedback} ${styles.locked}`}><Lock size={16} aria-hidden="true" /> Conclua e teste o login Sony antes de vincular o PlayStation App.</p>
            : appStatus === 'done' ? <p className={`${styles.feedback} ${styles.ok}`} role="status"><CheckCircle2 size={18} aria-hidden="true" /><span>PlayStation App vinculado a esta conta.{!sonyDone ? ' O login Sony precisa ser refeito para continuar.' : ''}</span></p>
            : account.app_link_cleanup_pending ? <p className={`${styles.feedback} ${styles.fail}`} role="alert"><AlertTriangle size={18} aria-hidden="true" /><span>Há uma limpeza pendente no agente. Conclua a limpeza antes de vincular de novo.</span></p>
            : <ol className={styles.steps}>
              <li><div className={styles.stepBody}><span><b>Leia o aviso e autorize.</b> O sistema explica o que o vínculo permite antes de continuar.</span></div></li>
              <li><div className={styles.stepBody}><span><b>Obtenha o código temporário</b> da conta PlayStation em uma janela anônima, seguindo o passo a passo.</span></div></li>
              <li><div className={styles.stepBody}><span><b>Confirme sua senha</b> e a identidade da conta encontrada. São cerca de 3 minutos.</span></div></li>
            </ol>}
          {reachable && <div className={styles.actions}>
            {account.app_link_cleanup_pending
              ? <button type="button" className="btn primary" onClick={() => setAppMode('revoke')}><RefreshCw size={16} aria-hidden="true" /> Concluir limpeza do PlayStation App</button>
              : appStatus === 'done'
                ? <button type="button" className="btn" onClick={() => setAppMode('revoke')}>Desvincular PlayStation App</button>
                : <button type="button" className="btn primary" disabled={needsAgent} onClick={() => setAppMode('link')}><Smartphone size={16} aria-hidden="true" /> Vincular PlayStation App</button>}
          </div>}
        </>;
      })()}

      {view === 'query' && <>
        {steps.some((s) => s.key !== 'query' && s.status !== 'done') ? <p className={`${styles.feedback} ${styles.locked}`}><Lock size={16} aria-hidden="true" />
          {sonyDone ? 'Vincule o PlayStation App antes de consultar o PS5.' : 'Conclua o login Sony antes de consultar o PS5.'}</p>
          : <>
            <p className={styles.hint}>Deixe o PS5 ligado ou em repouso, conectado à internet e com o Remote Play (Uso Remoto) ativado.</p>
            <div className={styles.actions}>
              <button type="button" className="btn primary" disabled={Boolean(busy)} onClick={() => void queryPs5()}>
                {busy === 'query' ? <><Loader2 size={16} className={styles.spin} aria-hidden="true" /> Consultando…</> : <><Search size={16} aria-hidden="true" /> {account.ps5_queried ? 'Consultar PS5 de novo' : 'Consultar PS5'}</>}</button>
            </div>
          </>}
        {devices && devices.length > 0 && <ul className={styles.devices} aria-label="PS5 encontrados">
          {devices.map((device, index) => <li key={`${device.name}-${index}`} className={styles.device}>
            <span className={styles.deviceName}><Gamepad2 size={16} aria-hidden="true" /> {device.name}
              <span className={`pill ${device.remoteplay_enabled ? 'green' : 'amber'}`}>{device.remoteplay_enabled ? 'Remote Play ativo' : 'Remote Play desativado'}</span></span>
            {device.message && <span className={styles.deviceMsg}>{device.message}</span>}
          </li>)}
        </ul>}
      </>}

      {busy && <p className="small muted" role="status" style={{ margin: 0 }}>Aguarde, isso pode levar alguns segundos…</p>}
      {feedback && <p className={`${styles.feedback} ${styles[feedback.kind]}`} role={feedback.kind === 'fail' ? 'alert' : 'status'}>
        {feedback.kind === 'ok' ? <CheckCircle2 size={18} aria-hidden="true" /> : feedback.kind === 'fail' ? <AlertTriangle size={18} aria-hidden="true" /> : <Info size={18} aria-hidden="true" />}
        <span>{feedback.text}</span></p>}
      {feedback?.kind === 'fail' && view === 'query' && <div className={styles.actions}>
        <button type="button" className="btn" disabled={Boolean(busy)} onClick={() => void queryPs5()}><RefreshCw size={16} aria-hidden="true" /> Tentar novamente</button></div>}
      {feedback?.kind === 'fail' && view === 'sony' && sonyDone === false && account.status === 'linked' && !sonyBusy && <div className={styles.actions}>
        <button type="button" className="btn" onClick={() => void retest()}><RefreshCw size={16} aria-hidden="true" /> Testar novamente</button></div>}
    </section>

    {/* Fora dos ramos: vale para validar, testar o login já feito e testar novamente. */}
    <BusyOverlay active={busy === 'finish' || busy === 'test'} level={3} title="Validando conta Sony" message="Validando o login e testando a conta na Sony…" stalledHref={null} stalledMessage="O pedido continua em andamento. Recarregue a página e confira o estado da conta antes de tentar de novo." />

    {extra && <div className={styles.manage}>{extra}</div>}
    {appMode && <PsAppLinkWizard base={base} accountLabel={account.label} mode={appMode} onClose={() => setAppMode(undefined)} onChanged={() => { void onChanged(); }} />}
  </div>;
}
