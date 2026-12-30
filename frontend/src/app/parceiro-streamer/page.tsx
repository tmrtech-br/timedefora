'use client';
import Link from 'next/link';
import { useState } from 'react';
import { MailCheck, Plus, Search, Send, TicketCheck, X } from 'lucide-react';
import { policySections } from '@/components/PolicyPage';
import { BusyButton } from '@/components/busy/Busy';
import { Alert, BlockError, Field, Modal, Skeleton, Switch } from '@/components/ui';
import { ApiError, post } from '@/lib/api';
import { useFeatures } from '@/lib/features';
import { useApi } from '@/lib/hooks';
import { AUDIENCES, MAX_PLATFORMS, PLATFORMS, applicationErrors, maskName, maskWhatsapp, solveChallenge, type ApplicationForm } from '@/lib/streamerApplication';
import styles from './page.module.css';

type Terms = { id: string; version: string; title: string; body: string };
type Sent = { ok: boolean; challenge?: { token: string; bits: number } };

const STEPS = [
  [Send, 'Envie a candidatura', 'Leva uns dois minutos. Não pedimos CPF nem chave Pix agora.'],
  [MailCheck, 'Confirme o e-mail', 'Mandamos um link, que vale por 24 horas. Só depois dele a análise começa.'],
  [Search, 'A equipe analisa o canal', 'A resposta chega no e-mail informado. Envios repetidos não são respondidos separadamente.'],
  [TicketCheck, 'Receba o convite', 'Se aprovar, um código que vale 7 dias liga a sua conta à parceria.'],
] as const;

const EMPTY: ApplicationForm = { name: '', email: '', channel_url: '', platforms: [''], audience: '', whatsapp: '', message: '', accept: false, adult: false, website: '' };

export default function Page() {
  const terms = useApi<Terms>('/policies/streamer_terms');
  const [form, setForm] = useState<ApplicationForm>(EMPTY);
  const [errors, setErrors] = useState<Partial<Record<keyof ApplicationForm, string>>>({});
  const [state, setState] = useState<'idle' | 'sending' | 'sent' | 'limit' | 'full'>('idle');
  const closed = useFeatures()?.streamer_applications_enabled === false;
  const [failure, setFailure] = useState('');
  const [reading, setReading] = useState(false);
  const set = (changes: Partial<ApplicationForm>) => {
    const next = { ...form, ...changes };
    setForm(next);
    if (Object.keys(errors).length) setErrors(applicationErrors(next));
  };
  const count = Object.keys(errors).length;

  async function submit(e: React.FormEvent<HTMLFormElement>) {
    e.preventDefault();
    if (state !== 'idle' || !terms.data) return;
    const found = applicationErrors(form);
    setErrors(found); setFailure('');
    if (Object.keys(found).length) {
      const node = e.currentTarget;
      requestAnimationFrame(() => node.querySelector<HTMLElement>('[data-invalid] input, [data-invalid] select, [data-invalid] textarea')?.focus());
      return;
    }
    setState('sending');
    try {
      const { accept, ...data } = form;
      const body = { ...data, accept_terms: accept, policy_version_id: terms.data.id };
      let answer = await post<Sent>('/streamer-applications', body);
      // Volume alto: o navegador resolve um desafio e envia de novo, sem a pessoa precisar fazer nada.
      if (answer.challenge) {
        const solution = await solveChallenge(answer.challenge.token, answer.challenge.bits);
        answer = await post<Sent>('/streamer-applications', { ...body, challenge: answer.challenge.token, solution });
      }
      if (!answer.ok) { setState('idle'); setFailure('Não foi possível concluir o envio. Tente de novo.'); return; }
      setState('sent');
      window.scrollTo(0, 0);
    } catch (cause) {
      if (cause instanceof ApiError && cause.status === 429) { setState('limit'); return; }
      if (cause instanceof ApiError && cause.code === 'confirmations_full') { setState('full'); window.scrollTo(0, 0); return; }
      setState('idle');
      if (cause instanceof ApiError && cause.code === 'outdated_terms') { set({ accept: false }); void terms.reload(); }
      setFailure(cause instanceof ApiError ? cause.message : 'Sem conexão com o servidor. Nada foi perdido: confira sua internet e envie de novo.');
    }
  }

  if (state === 'sent') {
    return <section className={`card stack ${styles.done}`} role="status">
      <MailCheck size={44} aria-hidden />
      <h1>Recebemos sua candidatura</h1>
      <p><strong>Falta confirmar o seu e-mail.</strong> Se os dados puderem ser analisados, chega em alguns minutos um link que vale por 24 horas: sem a confirmação, a candidatura não entra na análise.</p>
      <p>Confira também a caixa de spam.</p>
      <Link className="btn" href="/">Voltar ao início</Link>
    </section>;
  }

  if (closed) {
    return <section className={`card stack ${styles.confirm}`}>
      <h1>Candidaturas fechadas</h1>
      <p>No momento não estamos recebendo candidaturas de streamer. Volte outro dia.</p>
      <Link className="btn" href="/">Voltar ao início</Link>
    </section>;
  }

  const box = (key: keyof ApplicationForm) => (errors[key] ? { 'data-invalid': true } : {});
  const sections = terms.data ? policySections(terms.data.body) : null;
  const setPlatform = (index: number, value: string) => set({ platforms: form.platforms.map((p, i) => (i === index ? value : p)) });
  return (
    <div className={styles.apply}>
      <header className={styles.pitch}>
        <h1>Quero ser <em>parceiro streamer</em></h1>
        <p>Divulgue o Time de Fora com um cupom seu e receba comissão sobre as vendas feitas com ele.</p>
        <h2 className={styles.how}>Como funciona</h2>
        <ol className={styles.steps}>
          {STEPS.map(([Icon, title, text], i) => <li key={title} className="card">
            <span className={styles.mark}><b>{i + 1}</b><Icon size={22} aria-hidden /></span>
            <strong>{title}</strong><span>{text}</span>
          </li>)}
        </ol>
      </header>
      <form className={`card ${styles.form}`} noValidate onSubmit={submit}>
        {count > 0 && <Alert inline kind="error">{count === 1 ? 'Revise o campo marcado abaixo.' : `Revise os ${count} campos marcados abaixo.`}</Alert>}
        {state === 'limit' && <Alert inline kind="warn">Limite de envios atingido. Tente de novo amanhã. O que você digitou continua aqui.</Alert>}
        {state === 'full' && <Alert inline kind="warn">Hoje já enviamos o máximo de e-mails de confirmação. Sua candidatura não foi registrada: tente de novo amanhã. O que você digitou continua aqui.</Alert>}
        {failure && <Alert inline kind="error">{failure}</Alert>}
        <BlockError what="os termos" error={terms.error} onRetry={() => void terms.reload()} />
        <p className="small muted">Campos com * são obrigatórios.</p>
        <fieldset className={styles.all} disabled={state === 'sending'}>
          <div className={styles.row}>
            <div {...box('name')}><Field label="Nome" error={errors.name} required><input maxLength={60} autoComplete="name" value={form.name} onChange={(e) => set({ name: maskName(e.target.value) })} /></Field></div>
            <div {...box('email')}><Field label="E-mail" error={errors.email} required><input type="email" maxLength={254} autoComplete="email" placeholder="nome@provedor.com" value={form.email} onChange={(e) => set({ email: e.target.value.replace(/\s/g, '') })} /></Field></div>
          </div>
          <div {...box('channel_url')}><Field label="Link do canal" error={errors.channel_url} required><input type="url" inputMode="url" maxLength={200} placeholder="twitch.tv/seunome" value={form.channel_url} onChange={(e) => set({ channel_url: e.target.value.replace(/\s/g, '') })} /></Field></div>
          <div className={styles.platforms} {...box('platforms')}>
            {form.platforms.map((value, index) => <div key={index} className={styles.platform}>
              <Field label={index === 0 ? 'Plataformas' : `Plataforma ${index + 1}`} required={index === 0}><select value={value} onChange={(e) => setPlatform(index, e.target.value)}>
                <option value="">Selecione</option>
                {PLATFORMS.filter(([v]) => v === value || !form.platforms.includes(v)).map(([v, label]) => <option key={v} value={v}>{label}</option>)}
              </select></Field>
              {form.platforms.length > 1 && <button type="button" className={`btn ${styles.square}`} aria-label={`Remover plataforma ${index + 1}`}
                onClick={() => set({ platforms: form.platforms.filter((_, i) => i !== index) })}><X size={18} aria-hidden /></button>}
              {index === form.platforms.length - 1 && form.platforms.length < MAX_PLATFORMS && <button type="button" className={`btn ${styles.square}`} aria-label="Adicionar plataforma" title="Adicionar plataforma (até 4)" disabled={!value}
                onClick={() => set({ platforms: [...form.platforms, ''] })}><Plus size={18} aria-hidden /></button>}
            </div>)}
            {errors.platforms && <span className={styles.error} role="alert">{errors.platforms}</span>}
          </div>
          <div className={styles.row}>
            <div {...box('audience')}><Field label="Tamanho da audiência" error={errors.audience} required><select value={form.audience} onChange={(e) => set({ audience: e.target.value })}>
              <option value="">Selecione a faixa</option>{AUDIENCES.map(([value, label]) => <option key={value} value={value}>{label}</option>)}</select></Field></div>
            <div {...box('whatsapp')}><Field label="WhatsApp (opcional)" error={errors.whatsapp}><input type="tel" inputMode="numeric" maxLength={15} autoComplete="tel-national" placeholder="(85) 90000-0000" value={form.whatsapp} onChange={(e) => set({ whatsapp: maskWhatsapp(e.target.value) })} /></Field></div>
          </div>
          <div>
            <Field label="Mensagem (opcional)"><textarea maxLength={500} placeholder="Sobre o que é seu canal e com que frequência você transmite?" value={form.message} onChange={(e) => set({ message: e.target.value })} /></Field>
            <p className={styles.privacy}>Não inclua documentos, dados bancários ou informações pessoais sensíveis.</p>
          </div>
          {/* Isca para robôs: fora da tela e fora da ordem de tabulação. */}
          <div className={styles.trap} aria-hidden="true"><label>Site<input tabIndex={-1} autoComplete="off" value={form.website} onChange={(e) => set({ website: e.target.value })} /></label></div>
          <div {...box('adult')}>
            <Switch checked={form.adult} onChange={(adult) => set({ adult })} label="Declaro ter 18 anos ou mais. *" />
            {errors.adult && <span className={styles.error} role="alert">{errors.adult}</span>}
          </div>
          <div {...box('accept')}>
            <Switch checked={form.accept} onChange={(accept) => set({ accept })} label="Li e concordo com os Termos do Streamer *" />
            <div>{terms.data ? <button type="button" className={styles.link} onClick={() => setReading(true)}>Ler os termos (versão {terms.data.version})</button>
              : !terms.error && <Skeleton h={18} w={180} />}</div>
            {errors.accept && <span className={styles.error} role="alert">{errors.accept}</span>}
          </div>
          <p className={styles.privacy}>Privacidade (LGPD): o Time de Fora usa estes dados para avaliar a parceria, responder você e evitar abusos. Se não houver confirmação do e-mail, são apagados em até 48 horas. Candidaturas sem decisão são apagadas 30 dias após o envio; as aprovadas, 6 meses após a aprovação (o cadastro da parceria continua); as recusadas, em 90 dias. Para acessar ou apagar seus dados, escreva para privacidade@timedefora.com.br. <Link className="link-purple" href="/privacidade" target="_blank" rel="noopener noreferrer">Política de Privacidade</Link></p>
          <BusyButton type="submit" className="btn primary" busy={state === 'sending'} busyLabel="Enviando…" disabled={state !== 'idle' || !terms.data}>Enviar candidatura</BusyButton>
        </fieldset>
      </form>
      {reading && terms.data && sections && <Modal title={`${terms.data.title} (versão ${terms.data.version})`} onClose={() => setReading(false)}>
        <div className="stack">
          {sections.intro.map((p, i) => <p key={i}>{p}</p>)}
          {sections.sections.map((s) => <section key={s.title}><h3>{s.title}</h3>{s.paragraphs.map((p, i) => <p key={i}>{p}</p>)}</section>)}
          <button type="button" className="btn primary" onClick={() => setReading(false)}>Voltar ao formulário</button>
        </div>
      </Modal>}
    </div>
  );
}
