/** Cards 386/387: regras puras das etapas do vínculo PSN (Conta Sony, PlayStation App, Consultar PS5).
 *  O servidor é a autoridade; aqui só se decide o que a tela libera, sempre na ordem das etapas. */
export type LinkStepKey = 'sony' | 'app' | 'query';
export type LinkStepStatus = 'done' | 'current' | 'locked' | 'warn';

export type LinkAccount = {
  agent_id?: string | null;
  status: string;
  sony_tested?: boolean;
  ps5_queried?: boolean;
  app_link_status?: string;
  app_link_cleanup_pending?: boolean;
};

export type LinkStep = { key: LinkStepKey; status: LinkStepStatus; label: string; stateLabel: string };

export const LINK_STEP_LABEL: Record<LinkStepKey, string> = { sony: 'Conta Sony', app: 'PlayStation App', query: 'Consultar PS5' };

export function getLinkSteps(account: LinkAccount, appLinkOn: boolean, includePs5 = true): LinkStep[] {
  // Conta desativada: nada conta como concluído, mesmo com teste e PlayStation App antigos ainda registrados.
  if (account.status === 'disabled') {
    const keys: LinkStepKey[] = ['sony', ...(appLinkOn ? ['app' as const] : []), ...(includePs5 ? ['query' as const] : [])];
    return keys.map((key, i) => ({ key, label: LINK_STEP_LABEL[key], status: i === 0 ? 'current' : 'locked', stateLabel: 'Desativada' }));
  }
  const sonyDone = account.status === 'linked' && account.sony_tested === true;
  const cleanup = Boolean(account.app_link_cleanup_pending);
  const appDone = !appLinkOn || (account.app_link_status === 'active' && !cleanup);
  const queryDone = sonyDone && appDone && (!includePs5 || account.ps5_queried === true);
  const firstOpen: LinkStepKey | null = !sonyDone ? 'sony' : !appDone ? 'app' : !queryDone && includePs5 ? 'query' : null;
  const steps: LinkStep[] = [{
    key: 'sony', label: LINK_STEP_LABEL.sony,
    status: sonyDone ? 'done' : 'current',
    stateLabel: sonyDone ? 'Testada' : account.status === 'linked' ? 'Falta testar' : 'Pendente',
  }];
  if (appLinkOn) {
    steps.push({
      key: 'app', label: LINK_STEP_LABEL.app,
      status: cleanup ? 'warn' : appDone ? 'done' : firstOpen === 'app' ? 'current' : 'locked',
      stateLabel: cleanup ? 'Limpeza pendente' : appDone ? 'Vinculado' : sonyDone ? 'Pendente' : 'Bloqueado',
    });
  }
  if (includePs5) steps.push({
    key: 'query', label: LINK_STEP_LABEL.query,
    status: queryDone ? 'done' : firstOpen === 'query' ? 'current' : 'locked',
    stateLabel: queryDone ? 'Concluída' : firstOpen === 'query' ? 'Pendente' : 'Bloqueado',
  });
  return steps;
}

/** Primeira etapa ainda aberta (a tela abre nela); `null` quando o vínculo está completo. */
export function firstOpenStep(steps: LinkStep[]): LinkStepKey | null {
  return steps.find((s) => s.status !== 'done')?.key ?? null;
}

export function isLinkComplete(steps: LinkStep[]): boolean {
  return steps.every((s) => s.status === 'done');
}

/** Erros da finalização do login Sony que exigem gerar um novo endereço de login (o anterior expirou ou foi usado). */
export function isExpiredLogin(code: string, message: string): boolean {
  return ['psn_token_expired', 'login_expired'].includes(code) || /\binvalid_grant\b/.test(message);
}
