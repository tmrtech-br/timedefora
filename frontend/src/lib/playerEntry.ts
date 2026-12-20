export type PlayerEntryState = {
  tabChecked: boolean;
  sessionStatus?: string | null;
  reservationId?: string | null;
  profileGuardEnabled?: boolean;
  profilePaused?: boolean;
  token: string | null;
  myConnection?: string | null;
  sessionConnectionId?: string | null;
  duplicateTab: boolean;
  takenOver: boolean;
  entryAttempted?: boolean;
};

/**
 * Em sessões com proteção de perfil, uma aba aberta sem o token da conexão
 * precisa de clique explícito ("Jogar aqui") antes de assumir a partida.
 */
export function requiresExplicitEntry(
  state: Pick<PlayerEntryState, 'profileGuardEnabled' | 'token' | 'sessionStatus' | 'reservationId'>,
): boolean {
  return Boolean(state.profileGuardEnabled) && !state.token && state.sessionStatus === 'active' && Boolean(state.reservationId);
}

/**
 * Define se a tela de jogo pode chamar /reservations/:id/join automaticamente
 * ao abrir ou ao detectar uma aba duplicada.
 */
export function shouldAutoJoinOnLoad(state: PlayerEntryState): boolean {
  if (!state.tabChecked || state.sessionStatus !== 'active' || !state.reservationId || state.entryAttempted) return false;
  if (state.takenOver || state.profilePaused) return false;
  if (state.duplicateTab) return Boolean(state.token);
  if (state.token) return false;
  if (state.profileGuardEnabled) return false;
  return true;
}

/**
 * Define se a mesma aba pode renovar automaticamente o token após uma
 * interrupção ou nova geração do profile_guard.
 */
export function canAutoRestoreProfile(
  state: Pick<
    PlayerEntryState,
    'tabChecked' | 'duplicateTab' | 'token' | 'myConnection' | 'sessionConnectionId' | 'profileGuardEnabled' | 'sessionStatus' | 'takenOver'
  >,
): boolean {
  if (!state.tabChecked || state.duplicateTab || !state.token || !state.profileGuardEnabled) return false;
  if (state.sessionStatus !== 'active' || state.takenOver) return false;
  if (state.sessionConnectionId && state.myConnection !== state.sessionConnectionId) return false;
  return true;
}
