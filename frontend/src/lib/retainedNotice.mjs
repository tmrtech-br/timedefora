/** Card 656: textos do aviso fixo e da faixa de "Valor retido". Cada prazo sai da data do próprio valor. */
const TZ = 'America/Fortaleza';
const real = new Intl.NumberFormat('pt-BR', { style: 'currency', currency: 'BRL' });
const money = (cents) => real.format((cents ?? 0) / 100);
const date = (iso) => (iso ? new Date(iso).toLocaleDateString('pt-BR', { timeZone: TZ }) : '—');

export function payoutAt(iso) {
  const at = new Date(iso);
  return `${at.toLocaleDateString('pt-BR', { timeZone: TZ, weekday: 'long' })}, ${date(iso)}, às ${
    at.toLocaleTimeString('pt-BR', { timeZone: TZ, hour: '2-digit', minute: '2-digit' })} (horário de Brasília)`;
}

export function retainedNotice(data, short) {
  const { totais: t, mais_antigo: old, vencendo: next, vencido_centavos: lapsed } = data;
  const credit = money(t.credito);
  const what = data.falta_pix ? 'sua chave Pix' : 'o cadastro no Stripe';
  const todo = data.falta_pix ? 'Cadastre sua chave Pix para receber.' : 'Conclua o cadastro no Stripe para receber.';
  const review = t.analise ? ` Mais ${money(t.analise)} em análise.` : '';
  const left = next ? Math.max(0, Math.ceil((Date.parse(next.garantido_ate) - Date.parse(data.hoje)) / 864e5)) : 0;
  const late = lapsed ? ` ${money(lapsed)} já passaram dos 12 meses garantidos e continuam registrados.` : '';
  const oldestUntil = `O prazo garantido do valor mais antigo (${money(old?.valor_centavos)}) vai até pelo menos ${date(old?.garantido_ate)}.`;
  switch (data.situacao) {
    case 'valor':
      return short
        ? { kind: 'warn', title: `Você tem ${credit} esperando ${what}`, text: `O dinheiro está guardado em seu nome.${review}` }
        : { kind: 'warn', title: `Falta ${what} para você receber ${credit}`, text: 'O dinheiro está guardado em seu nome. Ele não é perdido nem fica com o Time de Fora.' };
    case 'd30':
    case 'd180': {
      const since = data.situacao === 'd30' ? '30 dias' : '6 meses';
      return { kind: 'warn', title: `${credit} esperando por você, parte há mais de ${since}`, text: `${oldestUntil} ${todo}` };
    }
    case 'd335':
      return { kind: 'error', title: `Faltam ${left} dias do prazo garantido para ${money(next?.valor_centavos)}`, text: `O prazo garantido deste valor vai até ${date(next?.garantido_ate)}. ${todo} Total esperando por você: ${credit}.${late}` };
    case 'apos': {
      const rest = t.credito - lapsed;
      return {
        kind: 'info',
        title: `O prazo garantido de 12 meses de ${money(lapsed)} terminou`,
        text: `Esse valor continua aparecendo aqui e daqui em diante valem os prazos da lei.${
          rest > 0 ? ` Os outros ${money(rest)} seguem no prazo garantido; o mais próximo vai até ${date(next?.garantido_ate)}.` : ''} ${todo}`,
      };
    }
    case 'reclamado':
      return { kind: 'ok', title: `${money(t.liberado)} liberados para envio`, text: `Seu cadastro está completo. O próximo repasse é ${payoutAt(data.proximo_repasse)}.${review}` };
    default:
      return null;
  }
}
