'use client';

import { Hourglass, SearchCheck, Send } from 'lucide-react';
import { Alert } from '@/components/ui';
import { DataTable } from '@/components/admin/common';
import { KpiCard, SERIES, STATUS_TONE } from '@/components/admin/charts';
import { moneyWithCents as money } from '@/lib/format';
import { useApi } from '@/lib/hooks';
import { isRetainedData } from '@/lib/streamerPortal.mjs';
import styles from './RetainedValue.module.css';

export type RetainedRole = 'owner' | 'streamer';
type Item = { codigo: string; sessao: string; jogo: string; referencia: string | null; valor_centavos: number;
  situacao: 'credito' | 'analise' | 'liberado'; desde: string | null; garantido_ate: string | null };
export type Retained = {
  situacao: 'vazio' | 'valor' | 'd30' | 'd180' | 'd335' | 'apos' | 'analise' | 'reclamado';
  hoje: string;
  totais: { credito: number; analise: number; liberado: number };
  mais_antigo: { dias: number; garantido_ate: string; valor_centavos: number } | null;
  proximo_repasse: string;
  itens: Item[];
};

const TZ = 'America/Fortaleza';
const date = (iso?: string | null) => (iso ? new Date(iso).toLocaleDateString('pt-BR', { timeZone: TZ }) : '—');
const payoutAt = (iso: string) => `${new Date(iso).toLocaleDateString('pt-BR', { timeZone: TZ, weekday: 'long' })}, ${date(iso)}, às ${
  new Date(iso).toLocaleTimeString('pt-BR', { timeZone: TZ, hour: '2-digit', minute: '2-digit' })} (horário de Brasília)`;

/** Título, texto e cor do aviso fixo; `short` é a versão da faixa do Resumo. */
function notice(data: Retained, short: boolean) {
  const { totais: t, mais_antigo: old } = data;
  const credit = money(t.credito);
  const until = date(old?.garantido_ate);
  const review = t.analise ? ` Mais ${money(t.analise)} em análise.` : '';
  const left = old ? Math.max(0, Math.ceil((Date.parse(old.garantido_ate) - Date.parse(data.hoje)) / 864e5)) : 0;
  switch (data.situacao) {
    case 'valor': return short
      ? { kind: 'warn' as const, title: `Você tem ${credit} esperando sua chave Pix`, text: `O dinheiro está guardado em seu nome.${review}` }
      : { kind: 'warn' as const, title: `Complete seu cadastro para receber ${credit}`, text: 'O dinheiro está guardado em seu nome. Ele não é perdido nem fica com o Time de Fora.' };
    case 'd30': return { kind: 'warn' as const, title: short ? `${credit} esperam sua chave Pix há mais de 30 dias` : `Faz mais de 30 dias que há ${credit} esperando por você`, text: `Garantimos o prazo do valor mais antigo até pelo menos ${until}.` };
    case 'd180': return { kind: 'warn' as const, title: short ? `${credit} esperam sua chave Pix há mais de 6 meses` : `Faz mais de 6 meses que há ${credit} esperando por você`, text: `Garantimos o prazo do valor mais antigo até pelo menos ${until}.` };
    case 'd335': return { kind: 'error' as const, title: `Faltam ${left} dias do prazo garantido para ${money(old?.valor_centavos)}`, text: `O prazo garantido deste valor vai até ${until}. Cadastre sua chave Pix agora. Total esperando por você: ${credit}.` };
    case 'apos': return { kind: 'info' as const, title: short ? `${credit} continuam registrados para você` : 'O prazo garantido de 12 meses terminou. O valor continua aparecendo aqui', text: 'O prazo garantido de 12 meses terminou; daqui em diante valem os prazos da lei. Cadastre sua chave Pix ou fale com o suporte.' };
    case 'reclamado': return { kind: 'ok' as const, title: `${money(t.liberado)} liberados para envio`, text: `Seu cadastro está completo. O próximo repasse é ${payoutAt(data.proximo_repasse)}.${review}` };
    default: return null;
  }
}

function Notice({ data, short, action }: { data: Retained; short?: boolean; action?: { label: string; onClick: () => void } }) {
  const n = notice(data, Boolean(short));
  if (!n) return null;
  return (
    <Alert inline kind={n.kind}>
      <b style={{ display: 'block' }}>{n.title}</b>
      {n.text}
      {action && <span className={styles.action}><button type="button" className={short ? 'btn' : 'btn primary'} onClick={action.onClick}>{action.label}</button></span>}
    </Alert>
  );
}

/** `null` enquanto carrega, com erro ou numa API sem o recurso: aí o portal não mostra item nem faixa. */
export function useRetained(role: RetainedRole | null): Retained | null {
  const { data } = useApi<Retained>(role && `/${role}/retained`);
  return isRetainedData(data) ? data : null;
}

/** Faixa no Resumo: só aparece quando há valor parado ou recém-liberado. */
export function RetainedBanner({ data, onOpen }: { data: Retained; onOpen: () => void }) {
  return <Notice data={data} short action={{ label: 'Ver valor retido', onClick: onOpen }} />;
}

const SITUATION = {
  credito: { tone: 'amber', label: 'Crédito a reclamar', reason: 'Falta completar o cadastro' },
  analise: { tone: 'cyan', label: 'Em análise', reason: 'Sessão sendo conferida pela equipe' },
  liberado: { tone: 'green', label: 'Liberado', reason: 'Cadastro completo' },
} as const;

function RetainedList({ role, title, onGoBanking }: { role: RetainedRole; title?: string; onGoBanking?: () => void }) {
  const { data, error, reload } = useApi<Retained>(`/${role}/retained`);
  if (error) return <Alert inline kind="error"><span>{error.message} <button type="button" className="btn sm" onClick={() => { void reload(); }}>Tentar novamente</button></span></Alert>;
  if (!data) return <div className="skeleton" role="status" aria-label="Carregando valor retido" style={{ height: 180 }} />;
  const heading = title && <h3 style={{ margin: 0 }}>{title}</h3>;
  if (data.situacao === 'vazio') return <>{heading}<div className="empty"><b>Nenhum valor retido</b><br />Se algum valor ficar parado, ele aparece aqui com o motivo e o que fazer.</div></>;
  const { totais: t, mais_antigo: old } = data;
  const deadline = (item: Item) => item.situacao === 'analise' ? 'Avisaremos o resultado'
    : item.situacao === 'liberado' ? `Sai no repasse de ${date(data.proximo_repasse)}`
      : item.garantido_ate && Date.parse(item.garantido_ate) < Date.parse(data.hoje) ? 'Prazo garantido encerrado; segue registrado'
        : `Garantido até ${date(item.garantido_ate)}`;
  return (
    <>
      {heading}
      <Notice data={data} action={onGoBanking && t.credito ? { label: 'Cadastrar minha chave Pix', onClick: onGoBanking } : undefined} />
      <div className="viz-kpis">
        <KpiCard index={0} icon={Hourglass} tone={SERIES[4]} label="Crédito a reclamar" value={money(t.credito)} hint={t.credito ? 'Falta completar o cadastro' : 'Nada esperando cadastro'} />
        <KpiCard index={1} icon={SearchCheck} tone={SERIES[3]} label="Em análise" value={money(t.analise)} hint={t.analise ? 'Sendo conferido pela equipe' : 'Nenhum valor em análise'} />
        <KpiCard index={2} icon={Send} tone={STATUS_TONE.good} label="Liberado" value={money(t.liberado)} hint={t.liberado ? 'Aguardando o repasse' : 'Nada aguardando envio'} />
      </div>
      {old && (
        <section className="card stack" aria-label="Prazo do valor mais antigo">
          <h3 style={{ margin: 0 }}>Prazo do valor mais antigo</h3>
          <p className="small muted" style={{ margin: 0 }}>{old.dias >= 365 ? `Os 12 meses garantidos terminaram em ${date(old.garantido_ate)}.` : `Passaram ${old.dias} dias de 365. Garantido até pelo menos ${date(old.garantido_ate)}.`}</p>
          <div className={styles.track}><i style={{ width: `${Math.min(100, old.dias / 3.65)}%` }} /></div>
          <div className={styles.marks}><span>Início</span><span>12 meses</span></div>
          <p className="small muted" style={{ margin: 0 }}>Avisos por e-mail aos 30, 180 e 335 dias.</p>
        </section>
      )}
      <section className="card stack">
        <h3 style={{ margin: 0 }}>Extrato do valor retido</h3>
        <DataTable limit={10} mobileCards="tablet" rows={data.itens.map((item, i) => ({ ...item, id: i }))} cols={[
          ['Sessão', (r) => <>{date(r.sessao)}<br /><small className="muted">{r.codigo}</small></>],
          ['Jogo', (r) => r.jogo],
          [role === 'owner' ? 'Console' : 'Cupom', (r) => r.referencia ?? '—'],
          ['Valor', (r) => <b>{money(r.valor_centavos)}</b>],
          ['Situação', (r) => <span className={`pill ${SITUATION[r.situacao].tone}`}>{SITUATION[r.situacao].label}</span>],
          ['Motivo', (r) => SITUATION[r.situacao].reason],
          ['Prazo', deadline],
        ]} />
      </section>
    </>
  );
}

/** Tela "Valor retido". O perfil duplo vê aluguel e cupons, um depois do outro. */
export default function RetainedScreen({ roles, onGoBanking, onSupport }: {
  roles: RetainedRole[];
  onGoBanking?: () => void;
  onSupport?: () => void;
}) {
  return (
    <section className="stack" id="retido">
      <p className="small muted" style={{ margin: 0 }}>Dinheiro que você já ganhou e ainda não foi enviado.</p>
      {roles.map((role) => (
        <RetainedList key={role} role={role} onGoBanking={onGoBanking}
          title={roles.length > 1 ? (role === 'owner' ? 'Aluguel' : 'Cupons') : undefined} />
      ))}
      <section className="card stack" aria-labelledby="retained-how">
        <h3 id="retained-how" style={{ margin: 0 }}>Seu valor retido: como receber</h3>
        <p className="muted" style={{ margin: 0 }}>Se faltar a chave Pix, o valor fica guardado em seu nome. O Time de Fora <b>não fica com esse dinheiro</b>. Veja como receber:</p>
        <ol className={styles.steps}>
          <li><b>Cadastre a chave Pix</b>Em Configurações de recebimento. Se aparecer também o cadastro no Stripe, conclua.</li>
          <li><b>Aguarde o repasse</b>O valor passa para “Liberado” e sai no repasse seguinte.</li>
          <li><b>Algo errado?</b>Fale com o suporte e informe o código da sessão que aparece na lista.</li>
        </ol>
        <p className="small muted" style={{ margin: 0 }}>Prazo: garantimos pelo menos 12 meses para você reclamar, e avisamos por e-mail aos 30, 180 e 335 dias. Depois dos 12 meses valem os prazos da lei, e o valor continua registrado no seu extrato. Não há juros nem correção sobre o valor retido.</p>
        <p className="small muted" style={{ margin: 0 }}>Valor “Em análise” é outro caso: a sessão está sendo conferida pela equipe (até 10 dias úteis, ou 30 se o banco contestar o pagamento). Você é avisado do resultado e do motivo.</p>
        {onSupport && <div className="row"><button type="button" className="btn" onClick={onSupport}>Falar com o suporte</button></div>}
      </section>
    </section>
  );
}
