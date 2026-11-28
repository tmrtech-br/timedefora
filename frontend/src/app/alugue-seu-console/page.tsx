'use client';
import Link from 'next/link';
import { useState } from 'react';
import {
  ArrowRight, BadgeCheck, CalendarClock, CircleCheckBig, Clock3, Gamepad2, Headphones, Lock, PiggyBank, Plug, Rocket,
  ShieldAlert, ShieldCheck, Sparkles, UserRoundCheck, Wallet, Wifi, Zap,
} from 'lucide-react';
import { ConsoleCashArt } from '@/components/DeviceArt';
import { Alert } from '@/components/ui';
import { ApiError, post } from '@/lib/api';
import { isStaff, useAuth } from '@/lib/auth';
import { useFeatures } from '@/lib/features';

const money = (cents: number) => new Intl.NumberFormat('pt-BR', { style: 'currency', currency: 'BRL', maximumFractionDigits: 0 }).format(cents / 100);

const STEPS = [
  { icon: UserRoundCheck, title: 'Demonstre interesse', text: 'Clique em “Tenho interesse”. Nossa equipe recebe o seu contato na hora.' },
  { icon: ShieldCheck, title: 'Aceite os termos', text: 'Leia cada cláusula, marque o aceite e confirme com a sua senha. O portal do proprietário é liberado.' },
  { icon: Plug, title: 'Cadastre o console', text: 'Informe o console, conecte a conta PSN, escolha os jogos, o preço e os horários livres.' },
  { icon: BadgeCheck, title: 'Aprovação e teste', text: 'A equipe confere tudo e faz um teste de conexão. Depois de aprovado, você publica.' },
  { icon: Wallet, title: 'Receba por sessão', text: 'A cada sessão concluída, sua parte cai por Pix na conta que você cadastrou — e chega um e-mail com os detalhes.' },
];

const BENEFITS = [
  { icon: PiggyBank, title: 'Renda extra sem esforço', text: 'O console que ficaria desligado passa a gerar dinheiro nas horas em que você não joga.' },
  { icon: CalendarClock, title: 'Você manda na agenda', text: 'Escolha dias, horários e jogos. Precisa jogar? Pause a disponibilidade pelo portal.' },
  { icon: Zap, title: 'Pix automático', text: 'Repasse agendado logo após cada sessão concluída, direto na sua chave Pix ou conta.' },
  { icon: Headphones, title: 'Nós cuidamos dos clientes', text: 'Vendas, cobranças, reembolsos e suporte aos jogadores ficam com a timedefora.' },
  { icon: Lock, title: 'Sua conta protegida', text: 'O jogador nunca vê e-mail, senha ou pagamentos da conta. Telas sensíveis são bloqueadas.' },
  { icon: Sparkles, title: 'Painel completo', text: 'Acompanhe sessões, ganhos, repasses e o status do console em tempo real.' },
];

const NEEDS = [
  { icon: Gamepad2, text: 'PlayStation 4 ou PlayStation 5 próprio, com os jogos que deseja oferecer' },
  { icon: Wifi, text: 'Internet estável (de preferência cabo), com teste de velocidade feito pelo portal' },
  { icon: Plug, text: 'Console ligado ou em repouso com “Permanecer conectado” nos horários disponíveis' },
  { icon: UserRoundCheck, text: 'Conta PSN ativa — recomendamos uma conta dedicada ao aluguel' },
  { icon: Wallet, text: 'Chave Pix ou conta bancária em seu nome para receber os repasses' },
];

export default function RentYourConsole() {
  const { me } = useAuth();
  const features = useFeatures();
  const share = (features?.owner_share_bps ?? 3000) / 100;
  const [hours, setHours] = useState(3);
  const [price, setPrice] = useState(12);
  const [state, setState] = useState<'idle' | 'busy' | 'done' | 'already'>('idle');
  const [error, setError] = useState('');
  const monthly = Math.round(hours * 30 * price * 100 * (share / 100));
  const owner = me?.roles.includes('owner');
  const staff = isStaff(me);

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
        : state === 'done' || state === 'already'
          ? <Link className="rent-cta-btn" href="/proprietario">Começar a adesão agora <ArrowRight size={18} aria-hidden /></Link>
          : <button className="rent-cta-btn" disabled={state === 'busy'} onClick={interest}>{state === 'busy' ? 'Enviando…' : 'Tenho interesse'} <ArrowRight size={18} aria-hidden /></button>;

  return (
    <div className="rent">
      <section className="rent-hero">
        <div className="rent-hero-copy">
          <span className="legal-eyebrow">Programa de proprietários timedefora</span>
          <h1>Seu console parado pode <span>pagar as suas contas.</span></h1>
          <p>Alugue o tempo ocioso do seu PlayStation para jogadores de todo o Brasil. Você escolhe quando, quais jogos e quanto cobrar — e recebe <b>{share.toLocaleString('pt-BR')}%</b> de cada sessão, por Pix.</p>
          <div className="rent-hero-actions">{cta}<a className="btn-ghost" href="#como-funciona">Como funciona</a></div>
          {state === 'done' && <Alert kind="ok">Recebemos seu interesse! Nossa equipe foi avisada por e-mail. Você já pode aderir pelo portal.</Alert>}
          {state === 'already' && <Alert kind="info">Seu interesse já estava registrado. Continue pela adesão no portal.</Alert>}
          {error && <Alert kind="error">{error}</Alert>}
          {staff && <Alert kind="info">Contas da equipe não participam do programa. Use uma conta pessoal para aderir.</Alert>}
          <ul className="rent-hero-proof">
            <li><CircleCheckBig size={16} aria-hidden />Sem mensalidade</li>
            <li><CircleCheckBig size={16} aria-hidden />Você define os horários</li>
            <li><CircleCheckBig size={16} aria-hidden />Pix a cada sessão</li>
          </ul>
        </div>
        <div className="rent-hero-art"><ConsoleCashArt /></div>
      </section>

      <section className="rent-calc" aria-labelledby="calc-title">
        <div>
          <h2 id="calc-title"><PiggyBank size={22} aria-hidden />Simule seus ganhos</h2>
          <p className="muted">Estimativa para 30 dias. O preço é definido por você e aprovado pela equipe.</p>
          <label className="rent-range">Horas alugadas por dia <b>{hours} h</b>
            <input type="range" min={1} max={12} value={hours} onChange={(e) => setHours(Number(e.target.value))} /></label>
          <label className="rent-range">Preço por hora para o jogador <b>{money(price * 100)}</b>
            <input type="range" min={5} max={30} value={price} onChange={(e) => setPrice(Number(e.target.value))} /></label>
        </div>
        <div className="rent-calc-result">
          <small>Você poderia receber cerca de</small>
          <strong>{money(monthly)}</strong>
          <small>por mês ({share.toLocaleString('pt-BR')}% de {money(hours * 30 * price * 100)} em vendas)</small>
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
          <div className="rent-split-bar" role="img" aria-label={`Proprietário ${share}%, plataforma ${100 - share}%`}>
            <span style={{ width: `${share}%` }}>Você · {share.toLocaleString('pt-BR')}%</span>
            <span style={{ width: `${100 - share}%` }}>Plataforma · {(100 - share).toLocaleString('pt-BR')}%</span>
          </div>
          <p className="small muted">A parte da plataforma cobre taxas de pagamento, servidores, transmissão, atendimento aos jogadores e divulgação.
            Sem chave Pix ou conta cadastrada não há envio — os valores ficam guardados até você cadastrar.</p>
        </div>
      </section>

      <section className="rent-risk">
        <ShieldAlert size={26} aria-hidden />
        <div><h2>Transparência: o risco da conta PSN</h2>
          <p>Os termos da PlayStation Network são da Sony e proíbem uso comercial e compartilhamento de acesso. Por isso a Sony pode suspender ou banir a conta
            (e até o console) usados no aluguel. Recomendamos uma conta dedicada, sem cartão salvo. Tudo isso está nos{' '}
            <Link className="link-purple" href="/proprietario">termos do proprietário</Link>, que você aceita cláusula por cláusula antes de começar.</p></div>
      </section>

      <section className="rent-final">
        <Rocket size={30} aria-hidden />
        <h2>Pronto para fazer seu console trabalhar por você?</h2>
        <p>Leva poucos minutos para começar: console ligado, jogadores chegando e Pix caindo na sua conta.</p>
        {cta}
        <p className="small dim"><Clock3 size={13} aria-hidden /> Dúvidas? Fale com o <Link className="link-purple" href="/suporte">suporte</Link>.</p>
      </section>
    </div>
  );
}
