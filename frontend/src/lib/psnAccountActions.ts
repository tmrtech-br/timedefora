export type PsnPlatform = 'PS4' | 'PS5';

export type PsnAccountStateInput = {
  agent_id: string | null;
  status: string;
  app_link_status?: string;
  app_link_cleanup_pending?: boolean;
};

export type Ps5StepState = 'done' | 'current' | 'locked' | 'pending_cleanup';

export type Ps5ActionState = {
  sonyLinked: boolean;
  appActive: boolean;
  appCleanupPending: boolean;
  appLinkVisible: boolean;
  requiresAppRevokeOnSonyUnlink: boolean;
  sonyStatusLabel: 'Vinculado' | 'Não vinculado';
  appStatusLabel: 'Vinculado' | 'Limpeza pendente' | 'Não vinculado';
  queryStatusLabel: 'Disponível' | 'Bloqueado';
  sonyAction: {
    mode: 'link' | 'unlink';
    label: 'Vincular Sony' | 'Desvincular Sony';
    variant: 'primary' | 'danger';
    disabled: boolean;
  };
  testAuth: {
    label: 'Testar autenticação';
    disabled: boolean;
  };
  appAction: {
    mode: 'link' | 'revoke' | 'cleanup';
    label: 'Vincular PlayStation App' | 'Desvincular PlayStation App' | 'Concluir limpeza do PlayStation App';
    variant: 'primary' | 'danger';
    disabled: boolean;
  };
  queryPs5: {
    label: 'Consultar PS5';
    disabled: boolean;
  };
  steps: {
    sony: 'done' | 'current';
    app: Ps5StepState;
    query: 'done' | 'locked';
  };
};

/**
 * Regras de estado do modal de ações da conta PS5 (Card #334).
 *
 * - Com `appLinkOn=true`: fluxo em 3 etapas (Conta Sony > PlayStation App > Consultar PS5).
 *   - Sem vínculos: somente `Vincular Sony` habilitado (salvo limpeza pendente #333).
 *   - Apenas Sony vinculada: `Desvincular Sony`, `Testar autenticação` e `Vincular PlayStation App` habilitados; `Consultar PS5` bloqueado.
 *   - Sony + PlayStation App vinculados: `Desvincular Sony`, `Testar autenticação`, `Desvincular PlayStation App` e `Consultar PS5` habilitados.
 * - Com `appLinkOn=false`: etapa PlayStation App oculta; `Consultar PS5` libera somente com a Sony vinculada.
 */
export function getPs5ActionState(
  account: PsnAccountStateInput,
  { appLinkOn, busy }: { appLinkOn: boolean; busy: boolean },
): Ps5ActionState {
  const hasAgent = Boolean(account.agent_id);
  const sonyLinked = account.status === 'linked';
  const hasAppCleanupPending = Boolean(account.app_link_cleanup_pending);
  const hasActiveAppLink = account.app_link_status === 'active' && !hasAppCleanupPending;
  const appCleanupPending = appLinkOn && hasAppCleanupPending;
  const appActive = appLinkOn && hasActiveAppLink;
  // Mesmo com a flag psapp_link_enabled desligada na UI, se existir vínculo ativo ou limpeza
  // pendente do PlayStation App no banco, Desvincular Sony deve revogar/limpar antes do PATCH.
  const requiresAppRevokeOnSonyUnlink = hasActiveAppLink || hasAppCleanupPending;

  const appActionMode: 'link' | 'revoke' | 'cleanup' = appCleanupPending
    ? 'cleanup'
    : appActive
      ? 'revoke'
      : 'link';

  const appActionLabel =
    appActionMode === 'cleanup'
      ? 'Concluir limpeza do PlayStation App'
      : appActionMode === 'revoke'
        ? 'Desvincular PlayStation App'
        : 'Vincular PlayStation App';

  const appActionDisabled =
    busy || (appActionMode === 'link' ? !sonyLinked || !hasAgent : false);

  const queryReady = hasAgent && sonyLinked && (!appLinkOn || appActive);
  const queryPs5Disabled = busy || !queryReady;

  const appStep: Ps5StepState = appCleanupPending
    ? 'pending_cleanup'
    : appActive
      ? 'done'
      : sonyLinked
        ? 'current'
        : 'locked';

  return {
    sonyLinked,
    appActive,
    appCleanupPending,
    appLinkVisible: appLinkOn,
    requiresAppRevokeOnSonyUnlink,
    sonyStatusLabel: sonyLinked ? 'Vinculado' : 'Não vinculado',
    appStatusLabel: appCleanupPending ? 'Limpeza pendente' : appActive ? 'Vinculado' : 'Não vinculado',
    queryStatusLabel: queryReady ? 'Disponível' : 'Bloqueado',
    sonyAction: {
      mode: sonyLinked ? 'unlink' : 'link',
      label: sonyLinked ? 'Desvincular Sony' : 'Vincular Sony',
      variant: sonyLinked ? 'danger' : 'primary',
      disabled: busy || (!sonyLinked && !hasAgent),
    },
    testAuth: {
      label: 'Testar autenticação',
      disabled: busy || !sonyLinked || !hasAgent,
    },
    appAction: {
      mode: appActionMode,
      label: appActionLabel,
      variant: appActionMode === 'link' ? 'primary' : 'danger',
      disabled: appActionDisabled,
    },
    queryPs5: {
      label: 'Consultar PS5',
      disabled: queryPs5Disabled,
    },
    steps: {
      sony: sonyLinked ? 'done' : 'current',
      app: appStep,
      query: sonyLinked && (!appLinkOn || appActive) && hasAgent ? 'done' : 'locked',
    },
  };
}

export type UnlinkSonyPs5Deps = {
  path: string;
  password: string;
  requiresAppRevoke: boolean;
  appLinkVersion: string;
  post: <T>(url: string, body?: unknown) => Promise<T>;
  get: <T>(url: string, init?: { headers?: Record<string, string> }) => Promise<T>;
  patch: <T>(url: string, body?: unknown) => Promise<T>;
  onRefresh: () => Promise<void> | void;
  formatAppError: (error: unknown) => string;
};

/**
 * Desvincula a conta Sony no PS5. Quando o PlayStation App está ativo ou com limpeza
 * pendente (#333), revoga/limpa primeiro via endpoints seguros (senha + MFA) ANTES do
 * PATCH disabled. Se a revogação falhar, o PATCH não é chamado.
 */
export async function executeUnlinkSonyPs5({
  path,
  password,
  requiresAppRevoke,
  appLinkVersion,
  post,
  get,
  patch,
  onRefresh,
  formatAppError,
}: UnlinkSonyPs5Deps): Promise<{ message: string; cleanupPending: boolean }> {
  let cleanupPending = false;
  if (requiresAppRevoke) {
    try {
      const started = await post<{ authorization: string; expires_at: string }>(`${path}/app-link/start`, {
        password,
        action: 'revoke',
        version: appLinkVersion,
      });
      const appState = await get<{ revision: number }>(`${path}/app-link/state?action=revoke`, {
        headers: { 'X-PSApp-Authorization': started.authorization },
      });
      const revoked = await post<{ state?: string; cleanup_pending?: boolean }>(`${path}/app-link/revoke`, {
        authorization: started.authorization,
        revision: appState.revision,
      });
      cleanupPending = Boolean(revoked?.cleanup_pending);
    } catch (error) {
      throw new Error(formatAppError(error));
    }
  }

  try {
    await patch(path, { status: 'disabled' });
  } catch (error) {
    await onRefresh();
    throw error;
  }

  await onRefresh();
  if (!requiresAppRevoke) {
    return { message: 'Conta Sony desvinculada.', cleanupPending: false };
  }
  return {
    message: cleanupPending
      ? 'Conta Sony desvinculada e PlayStation App revogado. A limpeza no agente ficou pendente e pode ser concluída depois.'
      : 'Conta Sony e PlayStation App desvinculados.',
    cleanupPending,
  };
}
