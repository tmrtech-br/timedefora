/** Cache de estado de publicação por jogo (fallback quando a listagem não traz game_status). Limitado e com dedupe de requisições em andamento. */
const MAX_ENTRIES = 100;
const TTL_MS = 60_000;
const cache = new Map<string, { status: string; at: number }>();
const inflight = new Map<string, Promise<string | undefined>>();

export function cachedGameStatus(gameId: string, now = Date.now()): string | undefined {
  const hit = cache.get(gameId);
  if (!hit) return undefined;
  if (now - hit.at > TTL_MS) { cache.delete(gameId); return undefined; }
  return hit.status;
}

export function rememberGameStatus(gameId: string, status: string, now = Date.now()) {
  cache.delete(gameId);
  cache.set(gameId, { status, at: now });
  while (cache.size > MAX_ENTRIES) cache.delete(cache.keys().next().value as string);
}

/** Estado do jogo: do cache ou 1 GET (compartilhado entre chamadas simultâneas). */
export function loadGameStatus(gameId: string, fetcher: (id: string) => Promise<{ status?: string } | null | undefined>): Promise<string | undefined> {
  const hit = cachedGameStatus(gameId);
  if (hit) return Promise.resolve(hit);
  const running = inflight.get(gameId);
  if (running) return running;
  const promise = fetcher(gameId).then((g) => {
    if (g?.status) rememberGameStatus(gameId, g.status);
    return g?.status;
  }).catch(() => undefined).finally(() => { inflight.delete(gameId); });
  inflight.set(gameId, promise);
  return promise;
}

export function clearGameStatusCache() { cache.clear(); inflight.clear(); }
