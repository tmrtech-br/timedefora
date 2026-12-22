/* Card 475: confirmação de estorno integral quando há partida em andamento. */
export type LiveSession = { username?: string; code?: string; title: string; console_name: string; contract_ends_at: string; forced_end_at?: string | null };

export const LIVE_REFUND = { title: 'Há uma partida em andamento. Estornar?', confirm: 'Estornar e encerrar após a confirmação', compact: true, danger: true } as const;
export const NEEDS_CONFIRMATION = 'active_session_confirmation_required';

export function LiveRefundNotice({ session, amount, justification }: { session: LiveSession; amount?: string; justification?: string }) {
  const seconds = Math.max(0, Math.round((Date.parse(session.contract_ends_at) - Date.now()) / 1000));
  const rows: [string, string | undefined][] = [
    ['Jogador', session.username], ['Reserva', session.code], ['Jogo / console', `${session.title} · ${session.console_name}`],
    ['Tempo restante', `${Math.floor(seconds / 60)} min ${seconds % 60} s`], ['Valor do estorno', amount], ['Justificativa', justification],
  ];
  return <span className="stack">
    <span className="alert warn"><span>Quando o Mercado Pago confirmar o estorno, o jogador é avisado na tela e <b>a sessão é encerrada em 1 minuto</b>. Não dá para desfazer.</span></span>
    <span className="refund-live">{rows.filter(([, v]) => v).map(([k, v]) => <span key={k} className="refund-live-row"><span>{k}</span><b>{v}</b></span>)}</span>
  </span>;
}
