/** Regras puras da etapa 2 do cadastro (cards 387 e 396). O backend é a autoridade; aqui só se decide o que mostrar. */
export type AgentState = 'assigned' | 'auto_available' | 'choice_required' | 'pending_team';
export type Step2 = {
  account_selected: boolean; sony_linked: boolean; sony_tested?: boolean; psapp_linked: boolean; ps5_queried: boolean; profile_filled?: boolean; profile_required?: boolean; can_continue: boolean;
};

export const AGENT_PENDING_MESSAGE =
  'A equipe precisa liberar o agente. Você pode continuar preenchendo o cadastro: o que depende do agente fica pendente e segue sozinho quando ele for liberado.';

export function step2Items(s?: Step2 | null, needsPsApp = true): { key: string; label: string; done: boolean }[] {
  const items = [
    { key: 'sony', label: 'Login Sony feito', done: !!s?.sony_linked },
    { key: 'tested', label: 'Login Sony testado', done: !!s?.sony_tested },
    ...(needsPsApp ? [{ key: 'psapp', label: 'PlayStation App vinculado', done: !!s?.psapp_linked },
      { key: 'ps5', label: 'PS5 consultado', done: !!s?.ps5_queried }] : []),
    { key: 'account', label: 'Conta PSN escolhida para o console', done: !!s?.account_selected },
    // O perfil só entra na lista quando a política do aparelho o exige (mesma regra do envio no servidor).
    ...(s?.profile_required ? [{ key: 'profile', label: 'Perfil do console preenchido', done: !!s?.profile_filled }] : []),
  ];
  return items;
}

/** "Salvar e continuar": tudo validado, ou — sem agente atribuído — o que não depende do agente (conta escolhida e login Sony testado). */
export function canAdvanceStep2(s: Step2 | null | undefined, agentState?: AgentState | null): boolean {
  if (!s) return false;
  if (s.can_continue) return true;
  // Qualquer estado sem agente atribuído (inclusive auto_available, se a associação automática falhar, p.ex. agente fora do ar):
  // o que não depende do agente nunca fica preso.
  const waitingAgent = !!agentState && agentState !== 'assigned';
  return waitingAgent && s.account_selected && s.sony_linked && !!s.sony_tested;
}

/** Motivo pelo qual "Vincular PlayStation App" está desabilitado (vazio = liberado). */
export function appLinkBlockReason(account: { status: string; sony_tested?: boolean }): string {
  if (account.status === 'disabled') return 'Conta desativada.';
  if (account.status !== 'linked') return 'Faça o login Sony primeiro.';
  if (!account.sony_tested) return 'Teste o login Sony antes de vincular o PlayStation App.';
  return '';
}

/** O Perfil do console só é preenchido depois do login Sony testado e (PS5) do PlayStation App vinculado (card 387). */
export function profileBlockReason(s: Step2 | null | undefined, needsPsApp: boolean): string {
  if (!s?.sony_tested) return 'Vincule e teste o login Sony da conta para preencher o perfil.';
  if (needsPsApp && !s.psapp_linked) return 'Vincule o PlayStation App à conta para preencher o perfil.';
  return '';
}
