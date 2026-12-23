import Link from 'next/link';
import { ArrowRight, BadgeCheck, CalendarClock, CreditCard, Gamepad2, Headphones, Hourglass, PiggyBank, Plug, Search, ShieldCheck, TimerReset, Users, Wallet, Wrench, Zap } from 'lucide-react';
import { GamepadArt, PcArt, PhoneArt } from '@/components/DeviceArt';
import { PageHeader } from '@/components/ui';
import s from './page.module.css';

export const metadata = { title: 'Como funciona' };

const STEPS = [
  { icon: Search, color: 'purple', title: 'Escolha o jogo', tag: 'Catálogo',
    text: 'Veja no catálogo os jogos, consoles, janelas de disponibilidade, fila atual e transmissão ao vivo.' },
  { icon: CreditCard, color: 'pink', title: 'Compre o tempo', tag: 'Pix',
    text: 'Escolha quantos minutos quer jogar (mínimo de 10). Entre na fila (início estimado) ou reserve um horário fixo. A reserva fica provisória até o pagamento por Pix ser confirmado.' },
  { icon: Hourglass, color: 'cyan', title: 'Aguarde sua vez', tag: 'Tempo real',
    text: 'Acompanhe sua posição em tempo real. Avisamos no site e por e-mail cerca de 5 minutos antes e quando o console estiver pronto.' },
  { icon: Gamepad2, color: 'green', title: 'Jogue no navegador', tag: 'Controle exclusivo',
    text: 'Na sala de espera escolha teclado e mouse ou controle USB/Bluetooth, teste a entrada e clique em “Começar a jogar”. O controle é só seu durante o período contratado.' },
  { icon: TimerReset, color: 'amber', title: 'Fim do tempo', tag: 'Avisos automáticos',
    text: 'Avisamos com 10, 5 e 1 minuto e 30 segundos restantes. No fim, o servidor encerra o controle automaticamente e chama o próximo jogador.' },
];

const OWNER_STEPS = [
  { icon: ShieldCheck, title: 'Adesão', text: 'Demonstre interesse, leia e aceite cada cláusula dos termos do proprietário e confirme com a sua senha.' },
  { icon: Plug, title: 'Cadastro do console', text: 'Conecte o PS4 ou PS5 e a conta PSN, escolha os jogos, o preço e os horários em que o console fica livre.' },
  { icon: BadgeCheck, title: 'Aprovação', text: 'A equipe confere o cadastro, vincula o agente e testa a conexão. Aprovado, você publica para aluguel.' },
  { icon: Wallet, title: 'Ganhos por sessão', text: 'A cada sessão concluída, sua parte é calculada pelo percentual vigente e repassada manualmente pela equipe via Pix para a conta cadastrada, com acompanhamento no portal.' },
];

const OWNER_BENEFITS = [
  { icon: PiggyBank, text: 'Renda extra com o console que ficaria parado' },
  { icon: CalendarClock, text: 'Você escolhe dias, horários, jogos e preço' },
  { icon: Zap, text: 'Repasse por Pix pela equipe, com acompanhamento no portal' },
  { icon: Headphones, text: 'Vendas, cobranças, reembolsos e suporte com a timedefora' },
];

const DEVICES = [
  { Art: PcArt, title: 'PC e notebook', text: 'Teclado e mouse, com teclas personalizáveis.' },
  { Art: GamepadArt, title: 'Controle', text: 'USB ou Bluetooth, direto no navegador.' },
  { Art: PhoneArt, title: 'Celular', text: 'Controles na tela ou controle Bluetooth.' },
];

const RULES = [
  { icon: CalendarClock, text: 'Com pelo menos 120 minutos de antecedência do horário reservado, você cancela em Sessões com reembolso integral automático. Com menos tempo, faça o pedido pela própria reserva ou pelo suporte.' },
  { icon: Users, text: 'A contratação é exclusiva para maiores de 18 anos. Um jogador controla cada console por vez; transmissões públicas externas, quando ativas, não concedem controle.' },
  { icon: Wrench, text: 'Atrasos do jogador não estendem o término. Falhas atribuíveis à operação são compensadas conforme a política de reembolso e o Código de Defesa do Consumidor.' },
  { icon: ShieldCheck, text: <>Veja os <Link className="link-purple" href="/termos">Termos de Uso</Link>, a <Link className="link-purple" href="/politica-cancelamento">Política de Cancelamento e Reembolso</Link> e a <Link className="link-purple" href="/privacidade">Política de Privacidade</Link>.</> },
];

export default function Page() {
  return (
    <div className="stack how justify-text" style={{ maxWidth: 1480 }}>
      <PageHeader title="Como funciona" subtitle="Aluguel de tempo em consoles físicos, jogado direto no navegador." />
      <p className={s.price}>A partir de <b>R$ 1,00/min</b>. <Link className="link-purple" href="/jogos">Ver jogos e preços</Link></p>

      <ol className="timeline" aria-label="Passo a passo">
        {STEPS.map((s, i) => (
          <li key={s.title} className={`tl-item ${s.color}`} style={{ ['--i' as string]: i }}>
            <span className="tl-node" aria-hidden><s.icon size={22} /></span>
            <article className="tl-card">
              <header>
                <span className="tl-step">Passo {i + 1}</span>
                <span className="tl-tag">{s.tag}</span>
              </header>
              <h2>{s.title}</h2>
              <p>{s.text}</p>
            </article>
          </li>
        ))}
        <li className="tl-end" aria-hidden><span>GAME ON!</span></li>
      </ol>

      <section className="card how-rules" aria-labelledby="t-rules">
        <h2 id="t-rules">Regras importantes</h2>
        <ul>{RULES.map((r, i) => <li key={i}><r.icon size={18} aria-hidden /><span>{r.text}</span></li>)}</ul>
        <Link className={s.play} href="/jogos">Escolher um jogo <ArrowRight size={18} aria-hidden /></Link>
      </section>

      <section aria-labelledby="t-devices">
        <h2 id="t-devices" className={s.sectionTitle}>Jogue onde quiser</h2>
        <ul className={s.devices}>
          {DEVICES.map(({ Art, title, text }) => <li key={title}><Art /><h3>{title}</h3><p>{text}</p></li>)}
        </ul>
      </section>

      <section className="how-owner" aria-labelledby="t-owner">
        <div className="how-owner-head">
          <span className="legal-eyebrow">Para quem tem console</span>
          <h2 id="t-owner">Como funciona para alugar o seu console</h2>
          <p>Transforme o tempo em que o seu PlayStation fica desligado em renda. Você recebe uma porcentagem de cada sessão vendida.</p>
        </div>
        <ol className="how-owner-steps">{OWNER_STEPS.map((s, i) => <li key={s.title} style={{ ['--i' as string]: i }}>
          <span><s.icon size={22} aria-hidden /></span><b>{i + 1}. {s.title}</b><p>{s.text}</p></li>)}</ol>
        <ul className="how-owner-benefits">{OWNER_BENEFITS.map((b) => <li key={b.text}><b.icon size={18} aria-hidden />{b.text}</li>)}</ul>
        <Link className="rent-cta-btn" href="/alugue-seu-console">Quero alugar meu console <ArrowRight size={18} aria-hidden /></Link>
      </section>
    </div>
  );
}
