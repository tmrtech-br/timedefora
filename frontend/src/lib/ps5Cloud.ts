/** Utilitários puros do vínculo Cloud do PS5 (Card #337). Sem DUID bruto na tela. */

export type CloudBindingStatus =
  | 'active'
  | 'proposed'
  | 'approved_pending_apply'
  | 'missing'
  | 'psapp_required'
  | 'unsupported';

export type CloudBindingSummary = {
  status: CloudBindingStatus;
  display_name: string | null;
  confirmed_at: string | null;
  approved_at: string | null;
  revision: number | null;
  psapp_ready: boolean;
};

export type CloudOption = {
  name: string;
  platform: string;
  cloud_ready: boolean;
  duplicate_name: boolean;
  previously_linked_on_hardware: boolean;
  option_id: string | null;
  reason?: string;
};

export const CLOUD_STATUS_LABEL: Record<CloudBindingStatus, string> = {
  active: 'Cloud vinculado',
  proposed: 'Cloud em análise',
  approved_pending_apply: 'Cloud aprovado (aplicar)',
  missing: 'Sem vínculo Cloud',
  psapp_required: 'Falta PlayStation App',
  unsupported: 'Não aplicável',
};

export const CLOUD_STATUS_TONE: Record<CloudBindingStatus, string> = {
  active: 'green',
  proposed: 'amber',
  approved_pending_apply: 'amber',
  missing: 'amber',
  psapp_required: 'amber',
  unsupported: '',
};

export function cloudBindingNotice(
  summary: CloudBindingSummary | null | undefined,
  options: { scope: 'admin' | 'owner'; psappLinkEnabled?: boolean; hasAgent?: boolean } = { scope: 'admin' },
): { kind: 'info' | 'warn'; text: string } | null {
  const status = summary?.status ?? 'missing';
  if (status === 'unsupported' || status === 'active') return null;
  if (status === 'proposed') {
    return {
      kind: 'info',
      text: options.scope === 'owner'
        ? `Vínculo Cloud selecionado (${summary?.display_name || 'PS5'}). Aguardando aprovação da equipe.`
        : `O proprietário propôs o PS5 Cloud "${summary?.display_name || 'PS5'}". A aprovação do cadastro libera este vínculo.`,
    };
  }
  if (status === 'approved_pending_apply') {
    return {
      kind: 'info',
      text: options.scope === 'owner'
        ? `Vínculo Cloud aprovado (${summary?.display_name || 'PS5'}). Clique em "Aplicar configuração e testar" na etapa Teste para ativar.`
        : `Vínculo Cloud aprovado (${summary?.display_name || 'PS5'}), aguardando aplicação nos testes do console.`,
    };
  }
  if (options.scope === 'owner' && options.hasAgent === false) {
    return {
      kind: 'info',
      text: 'O vínculo do PlayStation App e do PS5 Cloud ficará disponível assim que a equipe vincular o agente na aprovação.',
    };
  }
  const blockNote = options.psappLinkEnabled
    ? ' Com o vínculo do PlayStation App exigido, a publicação do PS5 fica bloqueada até confirmar o vínculo Cloud.'
    : '';
  if (status === 'psapp_required') {
    return {
      kind: 'warn',
      text: `Conclua primeiro o vínculo do PlayStation App na conta PSN selecionada para listar e confirmar o PS5 Cloud.${blockNote}`,
    };
  }
  return {
    kind: 'warn',
    text: `Este PS5 ainda não possui vínculo Cloud configurado. Sem esse vínculo, a abertura automática de jogos pela nuvem e a reabertura automática ficam indisponíveis (o sistema tentará abrir pela navegação da tela).${blockNote}`,
  };
}

/** Monta payload seguro de confirmação (jamais inclui DUID bruto). */
export function cloudBindingPayload(params: {
  accountId: string;
  optionId: string;
  confirmed: boolean;
  agentId?: string | null;
}) {
  return {
    account_id: params.accountId,
    option_id: params.optionId,
    confirmed: params.confirmed === true,
    ...(params.agentId ? { agent_id: params.agentId } : {}),
  };
}
