import Link from 'next/link';
import { dateTime, RESERVATION_STATUS, SESSION_STATUS } from '@/lib/format';

export type Impediment = { code: string; message: string;
  items?: { console: string; code: string; starts_at: string; status: string }[] };

type Guide = { text?: string; help: string; actions: [label: string, href: string][] };
const SUPPORT: [string, string] = ['Falar com o suporte', '/suporte'];
const CONSOLES: [string, string] = ['Ir para meus consoles', '/proprietario#cadastro'];

// Card 608: o que fazer em cada bloqueio, para o próprio titular (a equipe vê só a lista).
const GUIDES: Record<string, Guide> = {
  reservations: { help: 'As suas reservas aparecem em Sessões. As feitas no seu console precisam terminar ou ser resolvidas pela equipe.', actions: [['Ver minhas sessões', '/sessoes'], SUPPORT] },
  sessions: { help: 'Encerre a sessão ou aguarde a limpeza terminar.', actions: [['Ver minhas sessões', '/sessoes'], SUPPORT] },
  preparations: { text: 'A preparação ou limpeza de um console ainda não terminou.', help: 'Ela costuma concluir sozinha. Se continuar aqui, peça à equipe para encerrar.', actions: [SUPPORT] },
  payments: { help: 'Aguarde a cobrança ou a contestação terminar.', actions: [['Ver pagamentos', '/pagamentos'], SUPPORT] },
  refunds: { help: 'Aguarde o estorno terminar. Se ele falhou, fale com a equipe.', actions: [['Ver pagamentos', '/pagamentos'], SUPPORT] },
  settlements: { help: 'Aguarde o repasse ser liquidado.', actions: [['Ver recebimentos', '/proprietario#recebimento'], SUPPORT] },
  payouts: { help: 'Aguarde o pagamento do repasse.', actions: [['Ver recebimentos', '/proprietario#recebimento'], SUPPORT] },
  psn: { text: 'Ainda há conta PSN no seu cadastro.', help: 'Em “Meus cadastros”, use “Excluir” no console e marque a exclusão da conta. Se o console já saiu, use “Excluir conta PSN”.', actions: [CONSOLES] },
  console_integrations: { text: 'Há console seu ainda conectado.', help: 'Exclua o console em “Meus cadastros”; a conexão é desligada junto.', actions: [CONSOLES] },
  pairings: { text: 'Há pareamento Remote Play para desfazer.', help: 'A equipe faz essa revogação com você.', actions: [SUPPORT] },
  last_admin: { help: 'Transfira a administração para outra pessoa.', actions: [] },
};

/** Pendências que impedem a exclusão de uma conta: console, código, data e situação. */
export default function ImpedimentList({ impediments, guided = false, supportOnly = false }:
  { impediments: Impediment[]; guided?: boolean; supportOnly?: boolean }) {
  return <ul>{impediments.map((block) => {
    let guide: Guide | undefined = guided ? GUIDES[block.code] ?? { help: '', actions: [SUPPORT] } : undefined;
    // Card 655: sem aceite dos termos as outras telas ficam fechadas; quem resolve é a equipe, pelo suporte.
    if (guide && supportOnly) guide = { text: guide.text, help: 'Peça à equipe, pelo suporte, para resolver esta pendência.', actions: [SUPPORT] };
    return <li key={block.code}><span>{guide?.text ?? block.message}</span>
    {block.items && block.items.length > 0 && <ul>{block.items.map((item) => <li key={item.code}>
      {item.console} · {item.code} · {dateTime(item.starts_at)} · {(block.code === 'sessions' ? SESSION_STATUS : RESERVATION_STATUS)[item.status] ?? item.status}
    </li>)}</ul>}
    {guide?.help && <div className="small muted">{guide.help}</div>}
    {guide && guide.actions.length > 0 && <div className="row">{guide.actions.map(([label, href]) => <Link key={href} className="btn sm" href={href}>{label}</Link>)}</div>}
  </li>; })}</ul>;
}
