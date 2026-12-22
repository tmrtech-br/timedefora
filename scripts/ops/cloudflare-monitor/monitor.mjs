// Mesmas regras de scripts/ops/check_availability.py. Mudou lá, mude aqui.
export const ENDPOINTS = [
  { name: 'API', url: 'https://api.timedefora.com.br/health', isHealth: true },
  { name: 'site', url: 'https://timedefora.com.br/', isHealth: false },
];
export const STATE_KEY = 'state';
const ATTEMPTS = 3;
const RETRY_MS = 10_000;
const TIMEOUT_MS = 15_000;
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

// null = disponível; texto = motivo da falha.
export async function checkOnce({ url, isHealth }, fetchFn = fetch) {
  try {
    const response = await fetchFn(url, {
      headers: { 'User-Agent': 'TimeDeFora-availability-monitor/1.0', 'Cache-Control': 'no-cache' },
      cache: 'no-store',
      signal: AbortSignal.timeout(TIMEOUT_MS),
    });
    if (!response.ok) {
      await response.body?.cancel();
      return `HTTP ${response.status}`;
    }
    if (!isHealth) {
      await response.body?.cancel();
      return null;
    }
    const data = await response.json();
    return data?.status === 'ok' && data.database === true ? null : 'health indica serviço degradado';
  } catch (error) {
    return error?.name || 'Error';
  }
}

export async function check(endpoint, { fetchFn = fetch, wait = sleep } = {}) {
  let reason = null;
  for (let attempt = 0; attempt < ATTEMPTS; attempt++) {
    reason = await checkOnce(endpoint, fetchFn);
    if (reason === null) return null;
    if (attempt < ATTEMPTS - 1) await wait(RETRY_MS);
  }
  return reason;
}

// down guarda, por serviço fora do ar, desde quando. Só mudança de estado gera aviso.
export function transitions(down, results, now) {
  const next = { ...down };
  const events = [];
  for (const { name, reason } of results) {
    if (reason !== null && !next[name]) {
      next[name] = now;
      events.push({ name, up: false, reason, since: now });
    } else if (reason === null && next[name]) {
      events.push({ name, up: true, since: next[name] });
      delete next[name];
    }
  }
  return { next, events };
}

export function message(events, now) {
  const fallen = events.filter((e) => !e.up).map((e) => e.name);
  const back = events.filter((e) => e.up).map((e) => e.name);
  const subject = [
    fallen.length && `FORA DO AR: ${fallen.join(', ')}`,
    back.length && `VOLTOU: ${back.join(', ')}`,
  ].filter(Boolean).join(' | ');
  const lines = events.map((e) => (e.up
    ? `${e.name}: voltou. Estava fora desde ${e.since}.`
    : `${e.name}: indisponível (${e.reason}).`));
  return { subject: `[Time de Fora] ${subject}`, text: `${lines.join('\n')}\nVerificado em ${now} (UTC).` };
}

export async function run(env, options = {}) {
  const now = (options.now ?? new Date()).toISOString();
  const results = await Promise.all(ENDPOINTS.map(async (endpoint) => ({
    name: endpoint.name,
    reason: env.SIMULATE_FAILURE === '1' ? 'falha simulada' : await check(endpoint, options),
  })));
  const down = (await env.MONITOR_STATE.get(STATE_KEY, 'json')) ?? {};
  const { next, events } = transitions(down, results, now);
  if (!events.length) return events;
  // Envia antes de gravar: se o e-mail falhar, a próxima execução tenta de novo.
  await env.EMAIL.send({ from: env.ALERT_FROM, to: env.ALERT_TO, ...message(events, now) });
  await env.MONITOR_STATE.put(STATE_KEY, JSON.stringify(next));
  return events;
}
