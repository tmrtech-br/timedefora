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
        ? `Vínculo Cloud aprovado (${summary?.display_name || 'PS5'}). Clique em "Aplicar configuração e testar" na etapa Teste de conexão com o console para ativar.`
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

/** R3: banner visível no topo do console PS5 quando falta vínculo Cloud (inclusive com psapp_link_enabled=false). */
export function cloudMissingBanner(
  summary: CloudBindingSummary | null | undefined,
  options: { scope?: 'admin' | 'owner'; psappLinkEnabled?: boolean; method?: string | null } = {},
): { title: string; text: string; actionLabel: string } | null {
  const status = summary?.status;
  if (!status || status === 'unsupported' || status === 'active' || status === 'proposed' || status === 'approved_pending_apply') {
    return null;
  }
  if (!options.method || options.method === 'unconfigured' || options.method === 'simulated') {
    return null;
  }
  if (options.psappLinkEnabled) {
    if (status === 'psapp_required') {
      return {
        title: 'Publicação bloqueada: falta o vínculo do PlayStation App e do PS5 Cloud',
        text: options.scope === 'owner'
          ? 'Conclua o vínculo do PlayStation App na conta PSN, confirme o PS5 Cloud em "Conexão" e aguarde a aprovação da equipe antes de publicar.'
          : 'Conclua o vínculo do PlayStation App na conta PSN e confirme o vínculo Cloud do PS5 em "Método de conexão e transmissão" antes de publicar este console.',
        actionLabel: options.scope === 'owner' ? 'Ir para Conexão' : 'Ir para Conexão e transmissão',
      };
    }
    return {
      title: 'Publicação bloqueada: falta o vínculo Cloud do PS5',
      text: options.scope === 'owner'
        ? 'Confirme o vínculo Cloud do PS5 em "Conexão" e aguarde a aprovação da equipe antes de publicar.'
        : 'Confirme o vínculo Cloud do PS5 em "Método de conexão e transmissão" antes de publicar este console.',
      actionLabel: 'Confirmar vínculo Cloud agora',
    };
  }
  return {
    title: 'Atenção: PS5 sem vínculo Cloud configurado',
    text: 'A publicação ainda está permitida enquanto a exigência do PlayStation App estiver desligada, mas a abertura e a reabertura automática de jogos pela nuvem ficarão indisponíveis neste console até confirmar o vínculo Cloud em "Método de conexão e transmissão".',
    actionLabel: 'Configurar vínculo Cloud',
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

/** Normaliza nome de console com a mesma regra restritiva do backend (strip + casefold, sem colapsar espaços internos). */
export function normalizeConsoleName(name: string | null | undefined): string {
  return (name || '').trim().toLowerCase();
}

/**
 * Pré-seleciona a opção Cloud correspondente ao PS5 escolhido no Remote Play somente quando
 * a correspondência é inequívoca (nunca compara nem infere DUID, nunca escolhe nomes duplicados).
 */
export function pickMatchingCloudOption(
  remoteDisplayName: string | null | undefined,
  options: CloudOption[],
): CloudOption | null {
  const selectable = options.filter((opt) => Boolean(opt.option_id) && !opt.duplicate_name);
  if (!selectable.length) return null;
  const normalizedTarget = normalizeConsoleName(remoteDisplayName);
  if (normalizedTarget) {
    const byName = selectable.filter((opt) => normalizeConsoleName(opt.name) === normalizedTarget);
    if (byName.length === 1) return byName[0];
  }
  const previousHw = selectable.filter((opt) => opt.previously_linked_on_hardware);
  if (previousHw.length === 1) return previousHw[0];
  if (options.length === 1 && selectable.length === 1) return selectable[0];
  return null;
}

/**
 * Campos extras para o salvamento unificado de conexão (admin e proprietário).
 * Só envia a confirmação Cloud quando há opção escolhida explicitamente (console Remote Play ou "Usar outro console Cloud"); o servidor exige `ps5_cloud_confirmed`, derivado da escolha.
 */
export function unifiedCloudFields(params: {
  optionId?: string | null;
  confirmed?: boolean;
}): { ps5_cloud_option_id?: string; ps5_cloud_confirmed?: true } {
  const optionId = (params.optionId || '').trim();
  if (!optionId || params.confirmed !== true) return {};
  return { ps5_cloud_option_id: optionId, ps5_cloud_confirmed: true };
}

/**
 * Card #362: decide a seleção Cloud a partir do console Remote Play escolhido.
 * Escolher o console JÁ é a confirmação (não existe checkbox). Só há seleção automática quando o
 * usuário escolheu o console explicitamente e (a) o console Cloud tem o MESMO nome (único, sem duplicidade) ou
 * (b) o servidor reconhece o vínculo anterior do MESMO aparelho físico e conta (nome pode ter mudado).
 * Qualquer outra correspondência (opção única, console inferido, aparelho diferente)
 * nunca é confirmada sozinha: o usuário usa "Usar outro console Cloud" e escolhe explicitamente.
 */
export function resolveCloudAutoSelection(params: {
  remoteName: string | null | undefined;
  explicitRemoteChoice: boolean;
  options: CloudOption[];
}): { optionId: string; confirmed: true; auto: true } | null {
  if (params.explicitRemoteChoice !== true) return null;
  const target = normalizeConsoleName(params.remoteName);
  if (!target) return null;
  const usable = params.options.filter((opt) => Boolean(opt.option_id) && !opt.duplicate_name);
  const sameName = usable.filter((opt) => normalizeConsoleName(opt.name) === target);
  if (sameName.length === 1) return { optionId: sameName[0].option_id as string, confirmed: true, auto: true };
  if (sameName.length > 1) return null;
  // Mesmo aparelho físico e mesma conta (reconhecido pelo servidor em `previously_linked_on_hardware`):
  // restaura o vínculo anterior mesmo com o nome do console Cloud diferente (console renomeado).
  const hardware = usable.filter((opt) => opt.previously_linked_on_hardware);
  if (hardware.length === 1) return { optionId: hardware[0].option_id as string, confirmed: true, auto: true };
  return null;
}

/** Estado da seleção Cloud no formulário unificado. `manual` = console Cloud escolhido na tela "Usar outro console Cloud". */
export type CloudSelectionState = { optionId: string; confirmed: boolean; auto: boolean; manual: boolean };

export const CLOUD_SELECTION_EMPTY: CloudSelectionState = { optionId: '', confirmed: false, auto: false, manual: false };

export type CloudSelectionEvent =
  /** Troca de console/rota/conta/nova consulta: descarta tudo. */
  | { type: 'reset' }
  /** Console Remote Play escolhido (ou inferido) com as opções Cloud carregadas. */
  | { type: 'remote'; remoteName: string | null | undefined; explicit: boolean; options: CloudOption[] }
  /** "Usar este" na tela "Usar outro console Cloud": a escolha explícita é a confirmação. */
  | { type: 'manual_select'; optionId: string };

/** Transição pura da seleção Cloud; o componente apenas aplica o resultado. */
export function nextCloudSelection(prev: CloudSelectionState, event: CloudSelectionEvent): CloudSelectionState {
  switch (event.type) {
    case 'reset':
      return CLOUD_SELECTION_EMPTY;
    case 'manual_select':
      return event.optionId
        ? { optionId: event.optionId, confirmed: true, auto: false, manual: true }
        : CLOUD_SELECTION_EMPTY;
    case 'remote': {
      const resolved = resolveCloudAutoSelection({ remoteName: event.remoteName, explicitRemoteChoice: event.explicit, options: event.options });
      if (resolved) return { optionId: resolved.optionId, confirmed: true, auto: true, manual: false };
      // Sem correspondência: descarta inferência anterior; escolha manual do usuário é preservada.
      return prev.auto ? CLOUD_SELECTION_EMPTY : prev;
    }
  }
}
