/** Único método de conexão oferecido no seletor do console (card 385). Os demais seguem implementados e salvos, apenas ocultos. */
export const VISIBLE_CONNECTION_METHOD = 'remote_play_native';

type MethodLike = { method: string };

/**
 * Métodos exibidos no seletor: somente Remote Play nativo. Um console que já foi salvo com outro método
 * mantém esse método visível, para o formulário não perder o valor nem apagar a configuração existente.
 */
export function visibleConnectionMethods<T extends MethodLike>(methods: T[] | null | undefined, savedMethod: string | undefined): T[] {
  return (methods ?? []).filter((x) => x.method === VISIBLE_CONNECTION_METHOD
    || x.method === savedMethod);
}

/** Publicar jogo pela aba de detecção: só equipe com nível admin, jogo detectado, aprovado e ainda não publicado. */
export function canPublishDetectedGame(game: {
  title_id?: string | null; detected_at?: string | null; detection_approved_at?: string | null; game_status?: string | null;
}): boolean {
  return Boolean(game.title_id && game.detected_at && game.detection_approved_at) && game.game_status !== 'published';
}

export function canStaffPublishGames(me: { roles: string[]; permission_overrides?: Record<string, boolean> } | null | undefined): boolean {
  if (!me) return false;
  const overrides = me.permission_overrides ?? {};
  return me.roles.some((role) => role === 'admin' || role === 'superadmin')
    && overrides['level:admin'] !== false
    && overrides['menu:jogos'] !== false
    && overrides['action:PATCH:/admin/games/{gid}'] !== false;
}

type DetectedGame = { title: string; game_status?: string | null; title_id?: string | null; detected_at?: string | null };

/** Só é "não publicado" quando a API informa um status diferente de published; campo ausente (API antiga) = desconhecido, sem aviso. */
const isDetectedUnpublished = (g: DetectedGame) => Boolean(g.title_id && g.detected_at) && typeof g.game_status === 'string' && g.game_status !== 'published';

/** Títulos de jogos já detectados no console que ainda não foram publicados no catálogo. */
export function unpublishedDetectedTitles(games: DetectedGame[] | undefined | null): string[] {
  return (games ?? []).filter(isDetectedUnpublished).map((g) => g.title);
}

/** Algum jogo detectado e não publicado ainda sem aprovação do reconhecimento (o botão Publicar fica oculto até aprovar). */
export function unpublishedAwaitingApproval(games: (DetectedGame & { detection_approved_at?: string | null })[] | undefined | null): boolean {
  return (games ?? []).some((g) => isDetectedUnpublished(g) && !g.detection_approved_at);
}

export function unpublishedGameNotice(titles: string[], canPublish: boolean, awaitingApproval = false): string | null {
  if (!titles.length) return null;
  const list = titles.join(', ');
  const action = !canPublish ? 'Peça a um administrador para publicar'
    : awaitingApproval ? 'Aprove o reconhecimento na aba Detectar jogo no console para poder publicar'
    : 'Use o botão Publicar na aba Detectar jogo no console';
  return titles.length === 1
    ? `O jogo ${list} foi detectado, mas ainda não foi publicado e não aparece para os jogadores. ${action}.`
    : `Jogos detectados e ainda não publicados: ${list}. Eles não aparecem para os jogadores. ${action}.`;
}

/** Chave de dedupe do toast: um aviso ativo por console. */
export const unpublishedToastKey = (consoleId: string) => `unpublished:${consoleId}`;
