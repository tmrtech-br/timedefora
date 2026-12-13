import { lookup } from 'node:dns/promises';
import net from 'node:net';
import path from 'node:path';
import type { Page } from '@playwright/test';

export class SafetyError extends Error {
  constructor(message: string) {
    super(message);
    this.name = 'SafetyError';
  }
}

export const ALLOWED_HOSTS = new Set(['127.0.0.1', 'localhost', '::1']);
export const ALLOWED_LOCAL_ENVS = new Set(['development', 'test', 'qa', 'local']);
export const FORBIDDEN_ENVS = new Set(['production', 'prod', 'staging', 'stage', 'stg', 'preview', 'live']);

export const FORBIDDEN_DOMAINS = [
  'timedefora.com.br',
  'api.timedefora.com.br',
  'supabase.co',
  'supabase.com',
  'pooler.supabase.com',
  'mercadopago.com',
  'mercadopago.com.br',
  'api.mercadopago.com',
  'resend.com',
  'api.resend.com',
  'googleapis.com',
  'cloudflare.com',
] as const;

export const FORBIDDEN_CREDENTIAL_ENV_VARS = [
  'MP_ACCESS_TOKEN',
  'MP_WEBHOOK_SECRET',
  'RESEND_API_KEY',
  'SMTP_HOST',
  'SMTP_USER',
  'SMTP_PASSWORD',
  'SUPABASE_URL',
  'SUPABASE_SERVICE_ROLE_KEY',
  'SUPABASE_ANON_KEY',
  'GOOGLE_CLIENT_ID',
  'GOOGLE_CLIENT_SECRET',
  'CLOUDFLARE_TURN_KEY_ID',
  'CLOUDFLARE_TURN_API_TOKEN',
  'OPENAI_API_KEY',
  'ANTHROPIC_API_KEY',
  'GEMINI_API_KEY',
  'GOOGLE_API_KEY',
] as const;

export const SECRET_KEY_ENV_VARS = [
  'APP_SECRET_KEY',
  'DELETION_EMAIL_HMAC_KEYS',
  'TDF_CLIENT_IP_SECRET',
  'TDF_CLIENT_IP_SECRET_PREV',
] as const;

export const LIVE_SECRET_PREFIXES = [
  'app_usr-',
  're_',
  'sk-',
  'sk_',
  'ghp_',
  'gho_',
  'eyj',
  'sb_secret_',
  'sbp_',
] as const;

export const PROXY_ENV_VARS = [
  'HTTP_PROXY',
  'HTTPS_PROXY',
  'ALL_PROXY',
  'http_proxy',
  'https_proxy',
  'all_proxy',
] as const;

export const RESERVED_FORBIDDEN_DB_NAMES = new Set([
  'postgres',
  'template0',
  'template1',
  'production',
  'prod',
  'main',
  'locaplay',
]);

export const FORBIDDEN_DB_SUBSTRINGS = [
  'prod',
  'production',
  'staging',
  'stage',
  'stg',
  'live',
  'release',
] as const;

const DISPOSABLE_DB_NAME_RE = /^(?:(?:perf|test|e2e)(?:_[a-z0-9]+)*|[a-z0-9]+(?:_[a-z0-9]+)*_(?:perf|test|e2e))$/;
const CONNINFO_SECRET_RE = /\b(password|pass|token|secret|apikey|api_key|key)=([^\s]+)/gi;
const QUERY_SECRET_RE = /([?&](?:password|pass|token|secret|apikey|api_key|key)=)([^&\s]+)/gi;
const BEARER_RE = /\b(Bearer\s+)[A-Za-z0-9._\-+/=]+/gi;
const EMBEDDED_URL_RE = /[a-zA-Z][a-zA-Z0-9+.-]*:\/\/[^\s'"<>]+/g;

export type DnsRecord = { address: string; family: number };
export type DnsLookupFn = (hostname: string) => Promise<DnsRecord[]>;

async function defaultDnsLookup(hostname: string): Promise<DnsRecord[]> {
  return lookup(hostname, { all: true });
}

function redactSingleUrl(rawUrl: string): string {
  try {
    const parsed = new URL(rawUrl);
    if (parsed.username || parsed.password) {
      const host = normalizeHost(parsed.hostname);
      const formattedHost = host.includes(':') ? `[${host}]` : host;
      const port = parsed.port ? `:${parsed.port}` : '';
      return `${parsed.protocol}//***@${formattedHost}${port}${parsed.pathname}${parsed.search}${parsed.hash}`;
    }
    return rawUrl;
  } catch {
    return '<redacted-url>';
  }
}

export function redactUrlSecrets(raw: string): string {
  if (!raw) return '';
  return raw
    .replace(CONNINFO_SECRET_RE, '$1=***')
    .replace(QUERY_SECRET_RE, '$1***')
    .replace(EMBEDDED_URL_RE, (m) => redactSingleUrl(m));
}

export function sanitizeText(raw: string): string {
  return redactUrlSecrets(raw).replace(BEARER_RE, '$1***');
}

export function normalizeHost(host: string | null | undefined): string {
  if (!host) return '';
  let h = host.trim().toLowerCase();
  if (h.startsWith('[') && h.endsWith(']')) {
    h = h.slice(1, -1);
  }
  return h;
}

export function containsForbiddenDomain(value: string): boolean {
  const lower = value.toLowerCase();
  return FORBIDDEN_DOMAINS.some((dom) => lower.includes(dom));
}

export function isLoopbackIp(ip: string): boolean {
  const clean = ip.split('%')[0].trim().toLowerCase();
  if (clean === '::1') return true;
  if (clean.startsWith('::ffff:')) {
    return isLoopbackIp(clean.slice('::ffff:'.length));
  }
  if (net.isIPv4(clean)) {
    return clean.startsWith('127.');
  }
  return false;
}

export function isProductionDirectory(pathStr: string): boolean {
  if (!pathStr) return false;
  const norm = pathStr.replaceAll('/', '\\').toLowerCase();
  if (norm.includes('\\_worktrees\\')) return false;
  return /(^|\\)locaplay(\\|$)/.test(norm);
}

export function assertNotProductionDir(cwd: string = process.cwd()): void {
  const resolved = path.resolve(cwd);
  if (isProductionDirectory(resolved)) {
    throw new SafetyError(
      '[BLOQUEADO POR SEGURANÇA] Executor QA não pode rodar dentro do diretório de produção (locaplay/).',
    );
  }
}

export function getBaseUrl(env: NodeJS.ProcessEnv = process.env): string {
  return (env.E2E_BASE_URL || 'http://127.0.0.1:3018').trim().replace(/\/+$/, '');
}

export function getApiUrl(env: NodeJS.ProcessEnv = process.env): string {
  return (env.E2E_API_URL || '').trim().replace(/\/+$/, '');
}

export function getDatabaseUrl(env: NodeJS.ProcessEnv = process.env): string {
  return (env.E2E_DATABASE_URL || env.TEST_DATABASE_URL || env.DATABASE_URL || '').trim();
}

export function assertSafeTargetUrlSync(rawUrl: string | undefined, label = 'alvo'): string {
  if (typeof rawUrl !== 'string' || !rawUrl.trim()) {
    throw new SafetyError(`[BLOQUEADO POR SEGURANÇA] URL de ${label} ausente; ausência = bloqueio.`);
  }
  const candidate = rawUrl.trim();
  if (/\s/.test(candidate)) {
    throw new SafetyError(`[BLOQUEADO POR SEGURANÇA] URL de ${label} contém espaços ou quebras inválidas.`);
  }

  let parsed: URL;
  try {
    parsed = new URL(candidate);
  } catch {
    throw new SafetyError(`[BLOQUEADO POR SEGURANÇA] URL de ${label} inválida: ${redactUrlSecrets(candidate)}.`);
  }

  if (parsed.protocol !== 'http:' && parsed.protocol !== 'https:') {
    throw new SafetyError(
      `[BLOQUEADO POR SEGURANÇA] Esquema inválido na URL de ${label}: ${parsed.protocol}.`,
    );
  }
  if (parsed.username || parsed.password || candidate.includes('@')) {
    throw new SafetyError(
      `[BLOQUEADO POR SEGURANÇA] URL de ${label} não pode conter credenciais ou '@'.`,
    );
  }

  if (parsed.port === '8000') {
    throw new SafetyError('[BLOQUEADO POR SEGURANÇA] Porta 8000 reservada para produção.');
  }
  const host = normalizeHost(parsed.hostname);
  if (containsForbiddenDomain(candidate) || containsForbiddenDomain(host) || !ALLOWED_HOSTS.has(host)) {
    throw new SafetyError(
      `[BLOQUEADO POR SEGURANÇA] Alvo proibido para ${label}: ${redactUrlSecrets(candidate)}. Use apenas 127.0.0.1, localhost ou ::1.`,
    );
  }

  return candidate.replace(/\/+$/, '');
}

export async function assertHostResolvesLoopback(
  host: string,
  dnsLookup: DnsLookupFn = defaultDnsLookup,
): Promise<void> {
  const norm = normalizeHost(host);
  if (!ALLOWED_HOSTS.has(norm)) {
    throw new SafetyError(`[BLOQUEADO POR SEGURANÇA] Host não local para resolução DNS: ${norm}.`);
  }
  if (net.isIP(norm)) {
    if (!isLoopbackIp(norm)) {
      throw new SafetyError(`[BLOQUEADO POR SEGURANÇA] IP não loopback: ${norm}.`);
    }
    return;
  }

  let records: DnsRecord[];
  try {
    records = await dnsLookup(norm);
  } catch (err) {
    throw new SafetyError(
      `[BLOQUEADO POR SEGURANÇA] Falha ao resolver host local ${norm}: ${err instanceof Error ? err.message : String(err)}.`,
    );
  }
  if (!records.length) {
    throw new SafetyError(`[BLOQUEADO POR SEGURANÇA] Nenhum endereço resolvido para ${norm}.`);
  }
  for (const rec of records) {
    if (!isLoopbackIp(rec.address)) {
      throw new SafetyError(
        `[BLOQUEADO POR SEGURANÇA] Host ${norm} resolveu para IP não loopback (${rec.address}); possível adulteração de DNS/hosts.`,
      );
    }
  }
}

export async function assertSafeTargetUrl(
  rawUrl: string | undefined,
  opts: { label?: string; checkDns?: boolean; dnsLookup?: DnsLookupFn } = {},
): Promise<string> {
  const safe = assertSafeTargetUrlSync(rawUrl, opts.label ?? 'alvo');
  if (opts.checkDns !== false) {
    const parsed = new URL(safe);
    await assertHostResolvesLoopback(parsed.hostname, opts.dnsLookup);
  }
  return safe;
}

export function isLocalTarget(rawUrl = getBaseUrl()): boolean {
  try {
    assertSafeTargetUrlSync(rawUrl, 'alvo');
    return true;
  } catch {
    return false;
  }
}

export function isProductionTarget(rawUrl?: string, apiUrl?: string, env: NodeJS.ProcessEnv = process.env): boolean {
  const frontendCandidate = rawUrl ?? getBaseUrl(env);
  if (!isLocalTarget(frontendCandidate)) return true;
  const apiCandidate = apiUrl ?? getApiUrl(env);
  if (apiCandidate && !isLocalTarget(apiCandidate)) return true;
  return false;
}

export function assertNoExternalProxy(env: NodeJS.ProcessEnv = process.env): void {
  for (const key of PROXY_ENV_VARS) {
    const val = env[key];
    if (typeof val === 'string' && val.trim() !== '') {
      throw new SafetyError(
        `[BLOQUEADO POR SEGURANÇA] Proxy configurado em ${key}; proxies são proibidos para impedir vazamento de tráfego.`,
      );
    }
  }
}

export function assertNoRealCredentials(env: NodeJS.ProcessEnv = process.env): void {
  for (const key of FORBIDDEN_CREDENTIAL_ENV_VARS) {
    const val = env[key];
    if (typeof val === 'string' && val.trim() !== '') {
      throw new SafetyError(
        `[BLOQUEADO POR SEGURANÇA] Credencial real/externa detectada em ${key}; remova antes de rodar QA.`,
      );
    }
  }
  for (const key of SECRET_KEY_ENV_VARS) {
    const val = (env[key] || '').trim().toLowerCase();
    if (!val) continue;
    if (LIVE_SECRET_PREFIXES.some((prefix) => val.startsWith(prefix))) {
      throw new SafetyError(
        `[BLOQUEADO POR SEGURANÇA] Segredo com formato de chave externa/produção em ${key}.`,
      );
    }
  }
}

export function assertQaOptIn(env: NodeJS.ProcessEnv = process.env): void {
  if ((env.E2E_QA_OPT_IN || '').trim() !== '1') {
    throw new SafetyError(
      '[BLOQUEADO POR SEGURANÇA] Suítes QA bloqueadas por padrão. Defina E2E_QA_OPT_IN=1 explicitamente para ambiente local isolado.',
    );
  }
}

export function assertWriteOptIn(env: NodeJS.ProcessEnv = process.env): void {
  assertQaOptIn(env);
  if ((env.E2E_ALLOW_WRITE || '').trim() !== '1') {
    throw new SafetyError(
      '[BLOQUEADO POR SEGURANÇA] Escrita QA bloqueada por padrão. Defina E2E_ALLOW_WRITE=1 explicitamente junto com E2E_QA_OPT_IN=1.',
    );
  }
}

export function isQaWriteEnabled(env: NodeJS.ProcessEnv = process.env): boolean {
  try {
    assertWriteOptIn(env);
    assertNotProductionDir();
    assertNoExternalProxy(env);
    assertNoRealCredentials(env);
    assertSafeTargetUrlSync(getBaseUrl(env), 'E2E_BASE_URL');
    const apiUrl = getApiUrl(env);
    if (!apiUrl) return false;
    assertSafeTargetUrlSync(apiUrl, 'E2E_API_URL');
    assertSafeDatabaseUrlSync(getDatabaseUrl(env));
    return true;
  } catch {
    return false;
  }
}

function assertDisposableDbName(dbname: string): void {
  if (!dbname || RESERVED_FORBIDDEN_DB_NAMES.has(dbname)) {
    throw new SafetyError(`[BLOQUEADO POR SEGURANÇA] Nome de banco reservado ou ausente: ${dbname || '<vazio>'}.`);
  }
  if (FORBIDDEN_DB_SUBSTRINGS.some((sub) => dbname.includes(sub))) {
    throw new SafetyError(
      `[BLOQUEADO POR SEGURANÇA] Nome do banco '${dbname}' contém substring proibida de produção/staging.`,
    );
  }
  if (!DISPOSABLE_DB_NAME_RE.test(dbname)) {
    throw new SafetyError(
      `[BLOQUEADO POR SEGURANÇA] Nome do banco '${dbname}' deve seguir padrão descartável (prefixo/sufixo test_/perf_/e2e_ ou _test/_perf/_e2e).`,
    );
  }
}

export function parseDatabaseFields(dbUrl: string): { hosts: string[]; dbname: string; services: string[] } {
  const hosts: string[] = [];
  const services: string[] = [];
  let dbname = '';

  if (dbUrl.includes('://')) {
    let parsed: URL;
    try {
      parsed = new URL(dbUrl);
    } catch {
      throw new SafetyError('[BLOQUEADO POR SEGURANÇA] URL de banco inválida.');
    }
    const scheme = parsed.protocol.replace(/:$/, '').toLowerCase();
    if (!['postgresql', 'postgres', 'postgresql+psycopg'].includes(scheme)) {
      throw new SafetyError(`[BLOQUEADO POR SEGURANÇA] Esquema de banco inválido: ${scheme}.`);
    }
    if (parsed.hostname) {
      hosts.push(normalizeHost(parsed.hostname));
    }
    dbname = (parsed.pathname || '').replace(/^\/+/, '').trim().toLowerCase();
    for (const key of ['host', 'hostaddr']) {
      for (const v of parsed.searchParams.getAll(key)) {
        for (const part of v.split(',')) {
          if (part.trim()) hosts.push(normalizeHost(part));
        }
      }
    }
    for (const s of parsed.searchParams.getAll('service')) {
      if (s.trim()) services.push(s.trim());
    }
  } else {
    const tokens = dbUrl.match(/(?:[^\s'"]+|'[^']*'|"[^"]*")+/g) || [];
    for (const tok of tokens) {
      const eq = tok.indexOf('=');
      if (eq <= 0) continue;
      const k = tok.slice(0, eq).trim().toLowerCase();
      const v = tok.slice(eq + 1).trim().replace(/^['"]|['"]$/g, '');
      if (k === 'host' || k === 'hostaddr') {
        for (const part of v.split(',')) {
          if (part.trim()) hosts.push(normalizeHost(part));
        }
      } else if (k === 'dbname') {
        dbname = v.toLowerCase();
      } else if (k === 'service' && v) {
        services.push(v);
      }
    }
  }

  return { hosts, dbname, services };
}

export function assertSafeDatabaseUrlSync(dbUrl: string | undefined): string {
  if (typeof dbUrl !== 'string' || !dbUrl.trim()) {
    throw new SafetyError('[BLOQUEADO POR SEGURANÇA] URL de banco ausente; ausência = bloqueio.');
  }
  const candidate = dbUrl.trim();
  if (containsForbiddenDomain(candidate)) {
    throw new SafetyError('[BLOQUEADO POR SEGURANÇA] Banco remoto/produção proibido.');
  }

  const { hosts, dbname, services } = parseDatabaseFields(candidate);
  if (services.length > 0) {
    throw new SafetyError('[BLOQUEADO POR SEGURANÇA] Parâmetro service/PGSERVICE é proibido no banco de QA.');
  }
  if (hosts.length === 0) {
    throw new SafetyError('[BLOQUEADO POR SEGURANÇA] Host do banco ausente; exija host explícito 127.0.0.1/localhost/::1.');
  }
  for (const host of hosts) {
    if (containsForbiddenDomain(host) || !ALLOWED_HOSTS.has(host)) {
      throw new SafetyError(
        `[BLOQUEADO POR SEGURANÇA] Host de banco não local: ${host}. Use apenas PostgreSQL local isolado.`,
      );
    }
  }

  assertDisposableDbName(dbname);
  return candidate;
}

export async function assertSafeDatabaseUrl(
  dbUrl: string | undefined,
  opts: { checkDns?: boolean; dnsLookup?: DnsLookupFn } = {},
): Promise<string> {
  const safe = assertSafeDatabaseUrlSync(dbUrl);
  if (opts.checkDns !== false) {
    const { hosts } = parseDatabaseFields(safe);
    for (const host of hosts) {
      await assertHostResolvesLoopback(host, opts.dnsLookup);
    }
  }
  return safe;
}

export function validateHealthPayload(data: unknown): Record<string, unknown> {
  if (!data || typeof data !== 'object' || Array.isArray(data)) {
    throw new SafetyError('[BLOQUEADO POR SEGURANÇA] Resposta de /health inválida (esperado objeto JSON).');
  }
  const payload = data as Record<string, unknown>;
  if (payload.status !== 'ok') {
    throw new SafetyError(`[BLOQUEADO POR SEGURANÇA] /health não saudável (status=${String(payload.status)}).`);
  }
  if (payload.database !== true) {
    throw new SafetyError('[BLOQUEADO POR SEGURANÇA] /health indica banco indisponível.');
  }

  const rawEnv = payload.env;
  if (typeof rawEnv !== 'string' || !rawEnv.trim()) {
    throw new SafetyError('[BLOQUEADO POR SEGURANÇA] /health não informou env.');
  }
  const envVal = rawEnv.trim().toLowerCase();
  if (FORBIDDEN_ENVS.has(envVal) || !ALLOWED_LOCAL_ENVS.has(envVal)) {
    throw new SafetyError(
      `[BLOQUEADO POR SEGURANÇA] /health retornou env='${envVal}' proibido; exige ambiente isolado (development/test/qa/local).`,
    );
  }

  const rawPay = payload.payment_provider;
  if (typeof rawPay !== 'string' || rawPay.trim().toLowerCase() !== 'simulated') {
    throw new SafetyError(
      `[BLOQUEADO POR SEGURANÇA] /health retornou payment_provider='${String(rawPay)}'; exigido 'simulated'.`,
    );
  }
  if (payload.payments_simulated !== true) {
    throw new SafetyError('[BLOQUEADO POR SEGURANÇA] /health retornou payments_simulated != true.');
  }

  const rawEmail = payload.email_provider;
  if (typeof rawEmail !== 'string' || rawEmail.trim().toLowerCase() !== 'dev') {
    throw new SafetyError(
      `[BLOQUEADO POR SEGURANÇA] /health retornou email_provider='${String(rawEmail)}'; exigido 'dev'.`,
    );
  }

  if (payload.real_consoles_validated === true) {
    throw new SafetyError('[BLOQUEADO POR SEGURANÇA] /health indica consoles físicos reais ativos.');
  }

  return payload;
}

export async function safeLocalFetch(
  url: string,
  opts: RequestInit & { fetchImpl?: typeof fetch; dnsLookup?: DnsLookupFn; checkDns?: boolean } = {},
): Promise<Response> {
  const { fetchImpl = fetch, dnsLookup, checkDns = true, headers, ...init } = opts;
  assertNoExternalProxy();
  const safeUrl = await assertSafeTargetUrl(url, { label: 'requisição HTTP', checkDns, dnsLookup });
  const mergedHeaders = new Headers(headers);
  if (!mergedHeaders.has('connection')) {
    mergedHeaders.set('connection', 'close');
  }
  const response = await fetchImpl(safeUrl, { ...init, headers: mergedHeaders, redirect: 'manual' });
  if (response.status >= 300 && response.status < 400) {
    const location = response.headers.get('location') || '';
    throw new SafetyError(
      `[BLOQUEADO POR SEGURANÇA] Redirect HTTP ${response.status} bloqueado (destino: ${redactUrlSecrets(location) || '<vazio>'}).`,
    );
  }
  return response;
}

export async function verifyTargetApiIsolation(
  apiUrl: string,
  opts: { fetchImpl?: typeof fetch; dnsLookup?: DnsLookupFn; checkDns?: boolean } = {},
): Promise<Record<string, unknown>> {
  const safeApi = await assertSafeTargetUrl(apiUrl, {
    label: 'E2E_API_URL',
    checkDns: opts.checkDns,
    dnsLookup: opts.dnsLookup,
  });
  let resp: Response;
  try {
    resp = await safeLocalFetch(`${safeApi}/health`, {
      method: 'GET',
      fetchImpl: opts.fetchImpl,
      dnsLookup: opts.dnsLookup,
      checkDns: opts.checkDns,
    });
  } catch (err) {
    if (err instanceof SafetyError) throw err;
    throw new SafetyError(
      `[BLOQUEADO POR SEGURANÇA] Falha ao consultar /health da API (${safeApi}): ${err instanceof Error ? err.message : String(err)}.`,
    );
  }
  if (resp.status !== 200) {
    throw new SafetyError(`[BLOQUEADO POR SEGURANÇA] ${safeApi}/health retornou HTTP ${resp.status}; esperado 200.`);
  }
  let body: unknown;
  try {
    body = await resp.json();
  } catch {
    throw new SafetyError(`[BLOQUEADO POR SEGURANÇA] ${safeApi}/health não retornou JSON válido.`);
  }
  return validateHealthPayload(body);
}

export type DbBindingProbe = {
  create: () => { slug: string; nonce: string; database: string };
  cleanup: (slug: string) => void;
};

/**
 * Comprova ativamente que a API alvo lê exatamente o mesmo banco descartável configurado em E2E_DATABASE_URL.
 * Como /health não expõe current_database(), inserimos e removemos uma sonda efêmera em E2E_DATABASE_URL
 * e exigimos que GET /catalog/games?q=<nonce> na API devolva exatamente o slug da sonda.
 */
export async function verifyBackendDatabaseBinding(
  apiUrl: string,
  probe: DbBindingProbe,
  opts: { fetchImpl?: typeof fetch; dnsLookup?: DnsLookupFn; checkDns?: boolean } = {},
): Promise<{ database: string; slug: string }> {
  const safeApi = await assertSafeTargetUrl(apiUrl, {
    label: 'E2E_API_URL',
    checkDns: opts.checkDns,
    dnsLookup: opts.dnsLookup,
  });
  const created = probe.create();
  try {
    const resp = await safeLocalFetch(`${safeApi}/catalog/games?q=${encodeURIComponent(created.nonce)}`, {
      method: 'GET',
      headers: { connection: 'close' },
      fetchImpl: opts.fetchImpl,
      dnsLookup: opts.dnsLookup,
      checkDns: opts.checkDns,
    });
    if (resp.status !== 200) {
      throw new SafetyError(
        `[BLOQUEADO POR SEGURANÇA] Falha ao comprovar vínculo API<->DB (${safeApi}/catalog/games retornou HTTP ${resp.status}).`,
      );
    }
    let items: unknown;
    try {
      items = await resp.json();
    } catch {
      throw new SafetyError('[BLOQUEADO POR SEGURANÇA] Resposta inválida ao comprovar vínculo API<->DB.');
    }
    const matched =
      Array.isArray(items) &&
      items.some((it) => it && typeof it === 'object' && (it as { slug?: unknown }).slug === created.slug);
    if (!matched) {
      throw new SafetyError(
        `[BLOQUEADO POR SEGURANÇA] API alvo (${safeApi}) não enxergou a sonda do banco descartável '${created.database}'. API e E2E_DATABASE_URL apontam para bancos diferentes.`,
      );
    }
    return { database: created.database, slug: created.slug };
  } finally {
    probe.cleanup(created.slug);
  }
}

export async function verifyFrontendIsolation(
  baseUrl: string,
  opts: { fetchImpl?: typeof fetch; dnsLookup?: DnsLookupFn; checkDns?: boolean } = {},
): Promise<void> {
  const safeBase = await assertSafeTargetUrl(baseUrl, {
    label: 'E2E_BASE_URL',
    checkDns: opts.checkDns,
    dnsLookup: opts.dnsLookup,
  });
  try {
    await safeLocalFetch(`${safeBase}/`, {
      method: 'GET',
      fetchImpl: opts.fetchImpl,
      dnsLookup: opts.dnsLookup,
      checkDns: opts.checkDns,
    });
  } catch (err) {
    if (err instanceof SafetyError) throw err;
    throw new SafetyError(
      `[BLOQUEADO POR SEGURANÇA] Falha ao verificar frontend (${safeBase}): ${err instanceof Error ? err.message : String(err)}.`,
    );
  }
}

export function assertNotProduction(
  suiteName: string,
  rawUrl?: string,
  env: NodeJS.ProcessEnv = process.env,
): void {
  assertQaOptIn(env);
  assertNotProductionDir();
  assertNoExternalProxy(env);
  assertNoRealCredentials(env);

  const frontendUrl = assertSafeTargetUrlSync(rawUrl ?? getBaseUrl(env), `E2E_BASE_URL (${suiteName})`);
  const apiUrl = getApiUrl(env);
  if (apiUrl) {
    assertSafeTargetUrlSync(apiUrl, `E2E_API_URL (${suiteName})`);
  }
  const dbUrl = getDatabaseUrl(env);
  if (dbUrl) {
    assertSafeDatabaseUrlSync(dbUrl);
  }
  if (!frontendUrl) {
    throw new SafetyError(`[BLOQUEADO POR SEGURANÇA] Suíte "${suiteName}" sem URL local válida.`);
  }
}

export async function assertIsolatedBackendWriteEnv(
  suiteName: string,
  opts: { env?: NodeJS.ProcessEnv; fetchImpl?: typeof fetch; dnsLookup?: DnsLookupFn; checkDns?: boolean } = {},
): Promise<{ baseUrl: string; apiUrl: string; databaseUrl: string; health: Record<string, unknown> }> {
  const env = opts.env ?? process.env;
  assertWriteOptIn(env);
  assertNotProductionDir();
  assertNoExternalProxy(env);
  assertNoRealCredentials(env);

  const baseUrl = await assertSafeTargetUrl(getBaseUrl(env), {
    label: `E2E_BASE_URL (${suiteName})`,
    checkDns: opts.checkDns,
    dnsLookup: opts.dnsLookup,
  });
  const apiUrlRaw = getApiUrl(env);
  if (!apiUrlRaw) {
    throw new SafetyError(
      `[BLOQUEADO POR SEGURANÇA] E2E_API_URL é obrigatório para suíte de escrita "${suiteName}" (não assume :8000).`,
    );
  }
  const apiUrl = await assertSafeTargetUrl(apiUrlRaw, {
    label: `E2E_API_URL (${suiteName})`,
    checkDns: opts.checkDns,
    dnsLookup: opts.dnsLookup,
  });
  const databaseUrl = await assertSafeDatabaseUrl(getDatabaseUrl(env), {
    checkDns: opts.checkDns,
    dnsLookup: opts.dnsLookup,
  });

  await verifyFrontendIsolation(baseUrl, {
    fetchImpl: opts.fetchImpl,
    dnsLookup: opts.dnsLookup,
    checkDns: opts.checkDns,
  });
  const health = await verifyTargetApiIsolation(apiUrl, {
    fetchImpl: opts.fetchImpl,
    dnsLookup: opts.dnsLookup,
    checkDns: opts.checkDns,
  });

  return { baseUrl, apiUrl, databaseUrl, health };
}

export async function installExternalNetworkGuard(page: Page): Promise<{ blockedRequests: string[] }> {
  const blockedRequests: string[] = [];

  await page.route('**/*', async (route) => {
    const reqUrl = route.request().url();
    if (reqUrl.startsWith('data:') || reqUrl.startsWith('blob:') || reqUrl.startsWith('about:')) {
      return route.continue();
    }
    try {
      assertSafeTargetUrlSync(reqUrl, 'navegador');
      return route.continue();
    } catch {
      blockedRequests.push(`${route.request().method()} ${redactUrlSecrets(reqUrl)}`);
      return route.abort('blockedbyclient');
    }
  });

  page.on('response', (res) => {
    const status = res.status();
    if (status >= 300 && status < 400) {
      const location = res.headers()['location'];
      if (!location) return;
      try {
        const resolved = new URL(location, res.url()).toString();
        assertSafeTargetUrlSync(resolved, 'redirect');
      } catch {
        blockedRequests.push(`REDIRECT ${status} -> ${redactUrlSecrets(location)}`);
      }
    }
  });

  return { blockedRequests };
}
