import { execFileSync, spawn } from 'node:child_process';
import fs from 'node:fs';
import path from 'node:path';
import type { APIRequestContext } from '@playwright/test';
import { assertIsolatedBackendWriteEnv, redactUrlSecrets, safeLocalFetch, verifyBackendDatabaseBinding } from './env';

const HELPER_PY = path.resolve(__dirname, 'qa_db_helper.py');

function resolveQaPython(): string {
  const explicit = process.env.E2E_PYTHON_PATH?.trim();
  if (explicit && fs.existsSync(explicit)) return explicit;

  const localAppData = process.env.LOCALAPPDATA;
  if (localAppData) {
    const candidate = path.join(localAppData, 'LocadoraOnline-qa', 'venv313', 'Scripts', 'python.exe');
    if (fs.existsSync(candidate)) return candidate;
  }
  return 'python';
}

export function runDbHelper<T = Record<string, unknown>>(command: string, args: string[], databaseUrl: string): T {
  const py = resolveQaPython();
  const stdout = execFileSync(py, [HELPER_PY, command, ...args], {
    env: {
      ...process.env,
      E2E_DATABASE_URL: databaseUrl,
    },
    encoding: 'utf8',
    timeout: 60_000,
  });
  return JSON.parse(stdout.trim()) as T;
}

export async function startDbLockAndReduce(
  reservationId: string,
  newOwnerCents: number,
  holdMs: number,
  databaseUrl: string,
): Promise<{ done: Promise<{ locked_and_committed: boolean; settlement_id: string; new_owner_cents: number }> }> {
  const py = resolveQaPython();
  const child = spawn(
    py,
    [HELPER_PY, 'aud0003-lock-reduce', reservationId, String(newOwnerCents), String(holdMs)],
    {
      env: { ...process.env, E2E_DATABASE_URL: databaseUrl },
      stdio: ['ignore', 'pipe', 'pipe'],
    },
  );

  let stdout = '';
  let stderr = '';
  let locked = false;
  let onLocked: (() => void) | null = null;
  let onEarlyExit: ((err: Error) => void) | null = null;

  const exitPromise = new Promise<{ locked_and_committed: boolean; settlement_id: string; new_owner_cents: number }>(
    (resolve, reject) => {
      child.stdout.on('data', (chunk) => {
        stdout += chunk.toString('utf8');
        if (!locked && stdout.includes('LOCKED')) {
          locked = true;
          onLocked?.();
        }
      });
      child.stderr.on('data', (chunk) => {
        stderr += chunk.toString('utf8');
      });
      child.once('error', (err) => {
        onEarlyExit?.(err);
        reject(err);
      });
      child.once('exit', (code) => {
        if (!locked) {
          const err = new Error(`Helper encerrou antes do LOCKED (code=${code}): ${stderr}`);
          onEarlyExit?.(err);
          reject(err);
          return;
        }
        if (code !== 0) {
          reject(new Error(`Helper lock-reduce falhou (code=${code}): ${stderr}`));
          return;
        }
        const lines = stdout.trim().split(/\r?\n/);
        const lastLine = lines[lines.length - 1] || '{}';
        resolve(JSON.parse(lastLine) as { locked_and_committed: boolean; settlement_id: string; new_owner_cents: number });
      });
    },
  );

  await new Promise<void>((resolve, reject) => {
    if (locked) {
      resolve();
      return;
    }
    const timer = setTimeout(() => {
      child.kill();
      reject(new Error(`Timeout aguardando LOCKED do helper DB (${stderr})`));
    }, 15_000);
    onLocked = () => {
      clearTimeout(timer);
      resolve();
    };
    onEarlyExit = (err) => {
      clearTimeout(timer);
      reject(err);
    };
  });

  return { done: exitPromise };
}

export class QaHttpResponse {
  constructor(
    private readonly statusCode: number,
    private readonly rawBody: string,
    public readonly rawHeaders: Headers,
  ) {}

  status(): number {
    return this.statusCode;
  }

  ok(): boolean {
    return this.statusCode >= 200 && this.statusCode < 300;
  }

  async text(): Promise<string> {
    return this.rawBody;
  }

  async json<T = any>(): Promise<T> {
    return JSON.parse(this.rawBody) as T;
  }
}

export class QaApiClient {
  private cookies = new Map<string, string>();

  constructor(public readonly apiUrl: string) {}

  private captureCookies(headers: Headers): void {
    const setCookies = typeof headers.getSetCookie === 'function' ? headers.getSetCookie() : [];
    for (const rawCookie of setCookies) {
      const firstPart = rawCookie.split(';', 1)[0];
      const eq = firstPart.indexOf('=');
      if (eq > 0) {
        const name = firstPart.slice(0, eq).trim();
        const val = firstPart.slice(eq + 1).trim();
        if (val === '""' || val === '') {
          this.cookies.delete(name);
        } else {
          this.cookies.set(name, val);
        }
      }
    }
  }

  private buildHeaders(extra?: Record<string, string>, includeCsrf = false, hasJson = false): Record<string, string> {
    const headers: Record<string, string> = { connection: 'close', ...(extra ?? {}) };
    if (hasJson && !headers['Content-Type'] && !headers['content-type']) {
      headers['Content-Type'] = 'application/json';
    }
    if (this.cookies.size > 0) {
      headers.cookie = Array.from(this.cookies.entries())
        .map(([k, v]) => `${k}=${v}`)
        .join('; ');
    }
    if (includeCsrf) {
      const csrf = this.cookies.get('lp_csrf');
      if (csrf) headers['X-CSRF-Token'] = decodeURIComponent(csrf);
    }
    return headers;
  }

  private async request(
    method: string,
    routePath: string,
    data?: unknown,
    extraHeaders?: Record<string, string>,
  ): Promise<QaHttpResponse> {
    const hasJson = data !== undefined;
    const includeCsrf = method !== 'GET' && method !== 'HEAD';
    const res = await safeLocalFetch(`${this.apiUrl}${routePath}`, {
      method,
      headers: this.buildHeaders(extraHeaders, includeCsrf, hasJson),
      body: hasJson ? JSON.stringify(data) : undefined,
      checkDns: false,
    });
    this.captureCookies(res.headers);
    const bodyText = await res.text();
    return new QaHttpResponse(res.status, bodyText, res.headers);
  }

  get(routePath: string, headers?: Record<string, string>): Promise<QaHttpResponse> {
    return this.request('GET', routePath, undefined, headers);
  }

  post(routePath: string, data?: unknown, headers?: Record<string, string>): Promise<QaHttpResponse> {
    return this.request('POST', routePath, data, headers);
  }

  async postMultipart(
    routePath: string,
    fieldName: string,
    fileName: string,
    mimeType: string,
    bytes: Uint8Array,
    includeCsrf = true,
  ): Promise<QaHttpResponse> {
    const form = new FormData();
    const copy = new Uint8Array(bytes.byteLength);
    copy.set(bytes);
    form.append(fieldName, new Blob([copy], { type: mimeType }), fileName);
    const headers = this.buildHeaders(undefined, includeCsrf, false);
    const res = await safeLocalFetch(`${this.apiUrl}${routePath}`, {
      method: 'POST',
      headers,
      body: form,
      checkDns: false,
    });
    this.captureCookies(res.headers);
    return new QaHttpResponse(res.status, await res.text(), res.headers);
  }

  async postRawWithoutCsrf(routePath: string, data?: unknown): Promise<QaHttpResponse> {
    const hasJson = data !== undefined;
    const res = await safeLocalFetch(`${this.apiUrl}${routePath}`, {
      method: 'POST',
      headers: this.buildHeaders(undefined, false, hasJson),
      body: hasJson ? JSON.stringify(data) : undefined,
      checkDns: false,
    });
    this.captureCookies(res.headers);
    return new QaHttpResponse(res.status, await res.text(), res.headers);
  }

  put(routePath: string, data?: unknown, headers?: Record<string, string>): Promise<QaHttpResponse> {
    return this.request('PUT', routePath, data, headers);
  }

  async login(email: string, password: string): Promise<void> {
    const res = await this.post('/auth/login', { email, password });
    if (res.status() !== 200) {
      throw new Error(`Falha no login QA (${email}): HTTP ${res.status()} ${await res.text()}`);
    }
  }

  async loginWithMfa(email: string, password: string, databaseUrl: string): Promise<void> {
    await this.login(email, password);
    const setupRes = await this.post('/me/mfa/setup', {});
    if (setupRes.status() !== 200) {
      throw new Error(`Falha no MFA setup QA (${email}): HTTP ${setupRes.status()} ${await setupRes.text()}`);
    }
    const { secret } = (await setupRes.json()) as { secret: string };
    const { code } = runDbHelper<{ code: string }>('totp', [secret], databaseUrl);
    const confirmRes = await this.post('/me/mfa/confirm', { code });
    if (confirmRes.status() !== 200) {
      throw new Error(`Falha no MFA confirm QA (${email}): HTTP ${confirmRes.status()} ${await confirmRes.text()}`);
    }
  }
}

export async function createQaBackendContext(
  _request: APIRequestContext,
  suiteName: string,
): Promise<{
  baseUrl: string;
  apiUrl: string;
  databaseUrl: string;
  health: Record<string, unknown>;
  dbInfo: { database: string; server_addr: string; bindingVerified: boolean };
  newClient: () => QaApiClient;
}> {
  const envCheck = await assertIsolatedBackendWriteEnv(suiteName);
  const dbInfo = runDbHelper<{ database: string; server_addr: string }>('verify', [], envCheck.databaseUrl);
  if (!dbInfo.database) {
    throw new Error(`[BLOQUEADO] Falha ao comprovar banco descartável (${redactUrlSecrets(envCheck.databaseUrl)}).`);
  }
  await verifyBackendDatabaseBinding(
    envCheck.apiUrl,
    {
      create: () =>
        runDbHelper<{ slug: string; nonce: string; database: string }>(
          'probe-binding',
          ['create'],
          envCheck.databaseUrl,
        ),
      cleanup: (slug) => {
        try {
          runDbHelper('probe-binding', ['delete', slug], envCheck.databaseUrl);
        } catch {
          // Limpeza best-effort de sonda em banco descartável
        }
      },
    },
    { checkDns: false },
  );
  return {
    ...envCheck,
    dbInfo: { ...dbInfo, bindingVerified: true },
    newClient: () => new QaApiClient(envCheck.apiUrl),
  };
}
