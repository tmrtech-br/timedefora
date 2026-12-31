'use client';
import Link from 'next/link';
import { useState } from 'react';
import {
  ArrowRight, BadgeCheck, CalendarClock, CircleCheckBig, Gamepad2, Headphones, Lock, PiggyBank, Plug,
  ShieldAlert, ShieldCheck, Sparkles, UserRoundCheck, Wallet, Wifi, Zap,
} from 'lucide-react';
import ConsoleRentArt from '@/components/ConsoleRentArt';
import { Alert } from '@/components/ui';
import { ApiError, post } from '@/lib/api';
import { isStaff, useAuth } from '@/lib/auth';
import { useFeatures } from '@/lib/features';
import { BusyButton } from '@/components/busy/Busy';

const money = (cents: number) => new Intl.NumberFormat('pt-BR', { style: 'currency', currency: 'BRL', maximumFractionDigits: 0 }).format(cents / 100);

const STEPS = [
  { icon: UserRoundCheck, title: 'Demonstre interesse', text: 'Clique em “Tenho interesse”. Nossa equipe recebe o seu contato na hora.' },
  { icon: ShieldCheck, title: 'Aceite os termos', text: 'Leia cada cláusula, marque o aceite e confirme com a sua senha. O portal do proprietário é liberado.' },
  { icon: Plug, title: 'Cadastre o console', text: 'Informe o console, conecte a conta PSN, escolha os jogos, o preço e os horários livres.' },
  { icon: BadgeCheck, title: 'Aprovação e teste', text: 'A equipe confere tudo e faz um teste de conexão. Depois de aprovado, você publica.' },
  { icon: Wallet, title: 'Receba por sessão', text: 'A cada sessão concluída, sua parte é apurada conforme o percentual vigente e paga manualmente pela equipe para a chave Pix cadastrada, com acompanhamento no portal.' },
];

const BENEFITS = [
  { icon: PiggyBank, title: 'Renda extra sem esforço', text: 'O console que ficaria desligado passa a gerar dinheiro nas horas em que você não joga.' },
  { icon: CalendarClock, title: 'Você manda na agenda', text: 'Escolha dias, horários e jogos. Precisa jogar? Pause a disponibilidade pelo portal.' },
  { icon: Zap, title: 'Repasse por Pix', text: 'Apuração automática do seu percentual em cada sessão concluída e pagamento manual pela equipe para a chave Pix cadastrada.' },
  { icon: Headphones, title: 'Nós cuidamos dos clientes', text: 'Vendas, cobranças, reembolsos e suporte aos jogadores ficam com a timedefora.' },
  { icon: Lock, title: 'Sua conta protegida', text: 'O jogador nunca vê e-mail, senha ou pagamentos da conta. Telas sensíveis podem ser ocultadas conforme os controles disponíveis.' },
  { icon: Sparkles, title: 'Painel completo', text: 'Acompanhe sessões, ganhos, repasses e o status do console em tempo real.' },
];

const NEEDS = [
  { icon: Gamepad2, text: 'PlayStation 4 ou PlayStation 5 próprio, com os jogos que deseja oferecer' },
  { icon: Wifi, text: 'Internet estável (de preferência cabo), com teste de velocidade feito pelo portal' },
  { icon: Plug, text: 'Console ligado ou em repouso com “Permanecer conectado” nos horários disponíveis' },
  { icon: UserRoundCheck, text: 'Ser maior de 18 anos e manter conta PSN ativa (recomendamos conta dedicada ao aluguel)' },
  { icon: Wallet, text: 'Chave Pix em seu nome para receber os repasses (obrigatória para publicar o console)' },
];

/** Barra do simulador: controle nativo (teclado e toque), com o valor em destaque e os limites embaixo. */
function Slider({ id, label, min, max, value, onChange, format }: {
  id: string; label: string; min: number; max: number; value: number; onChange: (value: number) => void; format: (value: number) => string;
}) {
  return (
    <div className="rent-range">
      <div className="rent-range-head"><label htmlFor={id}>{label}</label><b aria-hidden>{format(value)}</b></div>
      <input id={id} type="range" min={min} max={max} value={value} aria-valuetext={format(value)} onChange={(e) => onChange(Number(e.target.value))}
        style={{ '--p': (value - min) / (max - min) } as React.CSSProperties} />
      <div className="rent-range-limits" aria-hidden><span>{format(min)}</span><span>{format(max)}</span></div>
    </div>
  );
}

export default function RentYourConsole() {
  const { me } = useAuth();
  const features = useFeatures();
  // Sem o valor do painel (carregando ou falha na busca) a pagina nao mostra percentual nenhum.
  const share = features?.owner_share_bps != null ? features.owner_share_bps / 100 : null;
  const pct = (value: number) => `${value.toLocaleString('pt-BR')}%`;
  const [hours, setHours] = useState(3);
  const [price, setPrice] = useState(12);
  const [state, setState] = useState<'idle' | 'busy' | 'done' | 'already'>('idle');
  const [error, setError] = useState('');
  const monthly = share === null ? null : Math.round(hours * 30 * price * 100 * (share / 100));
  const owner = me?.roles.includes('owner');
  const staff = isStaff(me);
  // Card 675: interesse ja gravado na conta leva direto para a adesao, sem pedir novo clique.
  const registered = state === 'already' || (state === 'idle' && !owner && !staff && Boolean(me?.owner_interest_at));

  async function interest() {
    setState('busy'); setError('');
    try {
      const r = await post<{ already_registered: boolean }>('/me/owner-interest', { source: 'landing' });
      setState(r.already_registered ? 'already' : 'done');
    } catch (e) {
      setState('idle');
      setError(e instanceof ApiError ? e.message : 'Não foi possível registrar seu interesse.');
    }
  }

  const cta = owner
    ? <Link className="rent-cta-btn" href="/proprietario">Abrir meu portal <ArrowRight size={18} aria-hidden /></Link>
    : !me
      ? <Link className="rent-cta-btn" href="/cadastrar?alugar=1">Tenho interesse <ArrowRight size={18} aria-hidden /></Link>
      : staff ? null
        : state === 'done' || registered
          ? <Link className="rent-cta-btn" href="/proprietario">Começar a adesão agora <ArrowRight size={18} aria-hidden /></Link>
          : <BusyButton className="rent-cta-btn" busy={state === 'busy'} busyLabel="Enviando…" disabled={state === 'busy'} onClick={interest}>Tenho interesse <ArrowRight size={18} aria-hidden /></BusyButton>;

  return (
    <div className="rent justify-text">
      <section className="rent-hero">
        <div className="rent-hero-copy">
          <span className="legal-eyebrow">Programa de proprietários timedefora</span>
          <h1>Seu console parado pode <span>pagar as suas contas.</span></h1>
          <p>Alugue o tempo ocioso do seu PlayStation para jogadores de todo o Brasil. Você escolhe quando, quais jogos e quanto cobrar. {share === null ? 'Você recebe uma parte de cada sessão, por Pix.' : <>Você recebe <b>{pct(share)}</b> de cada sessão, por Pix.</>}</p>
          <div className="rent-hero-actions">{cta}<a className="btn-ghost" href="#como-funciona">Como funciona</a></div>
          {state === 'done' && <Alert kind="ok">Recebemos seu interesse! Nossa equipe foi avisada por e-mail. Você já pode aderir pelo portal.</Alert>}
          {registered && <Alert kind="info">Seu interesse já estava registrado. Continue pela adesão no portal.</Alert>}
          {error && <Alert kind="error">{error}</Alert>}
          {staff && <Alert kind="info">Contas da equipe não participam do programa. Use uma conta pessoal para aderir.</Alert>}
          <ul className="rent-hero-proof">
            <li><CircleCheckBig size={16} aria-hidden />Sem mensalidade</li>
            <li><CircleCheckBig size={16} aria-hidden />Você define os horários</li>
            <li><CircleCheckBig size={16} aria-hidden />Repasse por Pix</li>
          </ul>
        </div>
        <div className="rent-hero-art"><ConsoleRentArt /></div>
      </section>

      <section className="rent-calc" aria-labelledby="calc-title">
        <div>
          <h2 id="calc-title"><PiggyBank size={22} aria-hidden />Simule seus ganhos</h2>
          <p className="muted">Estimativa para 30 dias. O preço é definido por você e aprovado pela equipe.</p>
          <Slider id="rent-hours" label="Horas alugadas por dia" min={1} max={12} value={hours} onChange={setHours} format={(v) => `${v} h`} />
          <Slider id="rent-price" label="Preço por hora para o jogador" min={5} max={30} value={price} onChange={setPrice} format={(v) => money(v * 100)} />
        </div>
        <div className="rent-calc-result">
          <small>Você poderia receber cerca de</small>
          <strong>{monthly === null ? '…' : money(monthly)}</strong>
          <small>{share === null ? 'Consultando o percentual atual' : `por mês (${pct(share)} de ${money(hours * 30 * price * 100)} em vendas)`}</small>
          <p className="dim small">Simulação ilustrativa: os ganhos dependem da procura, dos jogos e dos horários. Não é garantia de renda.</p>
        </div>
      </section>

      <section id="como-funciona" className="rent-section">
        <h2>Como funciona</h2>
        <ol className="rent-steps">{STEPS.map((s, i) => <li key={s.title} style={{ '--i': i } as React.CSSProperties}>
          <span className="rent-step-icon"><s.icon size={22} aria-hidden /></span><b>{i + 1}. {s.title}</b><p>{s.text}</p></li>)}</ol>
      </section>

      <section className="rent-section">
        <h2>Por que alugar com a timedefora</h2>
        <div className="rent-benefits">{BENEFITS.map((b, i) => <article key={b.title} style={{ '--i': i } as React.CSSProperties}>
          <span><b.icon size={22} aria-hidden /></span><h3>{b.title}</h3><p>{b.text}</p></article>)}</div>
      </section>

      <section className="rent-two">
        <div className="rent-needs">
          <h2>O que você precisa ter</h2>
          <ul>{NEEDS.map((n) => <li key={n.text}><n.icon size={18} aria-hidden /><span>{n.text}</span></li>)}</ul>
        </div>
        <div className="rent-split">
          <h2>Como o valor é dividido</h2>
          <div className="rent-split-bar" aria-hidden>
            {share !== null && <><span style={{ width: `${share}%` }} /><span style={{ width: `${100 - share}%` }} /></>}
          </div>
          <dl className="rent-split-legend">
            <div><dt>Você</dt><dd>{share === null ? '…' : pct(share)}</dd></div>
            <div><dt>Plataforma</dt><dd>{share === null ? '…' : pct(100 - share)}</dd></div>
          </dl>
          <p className="small muted">A parte da plataforma cobre taxas de pagamento, servidores, transmissão, atendimento aos jogadores e divulgação.
            Cada venda segue o prazo do termo aceito quando foi feita. Após o aceite do termo novo, vendas posteriores usam o prazo vigente na venda; vendas anteriores mantêm seu prazo. A sessão deve terminar sem incidente há pelo menos 24 horas.
            Ter uma chave Pix cadastrada é obrigatório para publicar o console. Sem chave Pix cadastrada não há envio: os valores ficam identificados e disponíveis para regularização.</p>
        </div>
      </section>

      <section className="rent-final">
        <h2>Pronto para fazer seu console trabalhar por você?</h2>
        <p>Depois da aprovação, você publica o console e recebe por cada sessão concluída.</p>
        <div className="rent-final-actions">
          {cta}
          <Link className="rent-support-btn" href="/suporte">
            <span className="rent-support-icon" aria-hidden><Headphones size={18} /></span>
            Falar com o suporte
            <ArrowRight className="rent-support-arrow" size={17} aria-hidden />
          </Link>
        </div>
        <p className="rent-final-risk"><ShieldAlert size={16} aria-hidden /><span>Antes de aderir, <a href="#risco-psn">leia o risco para sua conta PSN</a>.</span></p>
      </section>

      <section className="rent-risk" id="risco-psn">
        <ShieldAlert size={26} aria-hidden />
        <div><h2>Transparência: o risco da conta PSN</h2>
          <p>Não temos vínculo nem autorização comercial da Sony ou das editoras dos jogos. Os Termos de Serviço da PlayStation Network são da Sony e proíbem uso comercial e compartilhamento de acesso, o que pode resultar em advertência, suspensão ou banimento permanente da conta, dos jogos, das assinaturas e do próprio console. Uma conta dedicada reduz impactos, mas não elimina esse risco. Leia atentamente os{' '}
            <Link className="link-purple" href="/proprietario">termos do proprietário</Link>, que você aceita cláusula por cláusula antes de começar.</p></div>
      </section>
    </div>
  );
}
