import { execFileSync } from 'node:child_process';
import fs from 'node:fs';
import path from 'node:path';
import type { APIRequestContext, APIResponse } from '@playwright/test';
import { assertIsolatedBackendWriteEnv, redactUrlSecrets } from './env';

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

export class QaApiClient {
  private cookies = new Map<string, string>();

  constructor(
    private readonly request: APIRequestContext,
    public readonly apiUrl: string,
  ) {}

  private captureCookies(res: APIResponse): void {
    for (const h of res.headersArray()) {
      if (h.name.toLowerCase() !== 'set-cookie') continue;
      const firstPart = h.value.split(';', 1)[0];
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

  private buildHeaders(extra?: Record<string, string>, includeCsrf = false): Record<string, string> {
    const headers: Record<string, string> = { ...(extra ?? {}) };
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

  async get(routePath: string, headers?: Record<string, string>): Promise<APIResponse> {
    const res = await this.request.get(`${this.apiUrl}${routePath}`, {
      headers: this.buildHeaders(headers, false),
      maxRedirects: 0,
    });
    this.captureCookies(res);
    return res;
  }

  async post(routePath: string, data?: unknown, headers?: Record<string, string>): Promise<APIResponse> {
    const res = await this.request.post(`${this.apiUrl}${routePath}`, {
      data,
      headers: this.buildHeaders(headers, true),
      maxRedirects: 0,
    });
    this.captureCookies(res);
    return res;
  }

  async put(routePath: string, data?: unknown, headers?: Record<string, string>): Promise<APIResponse> {
    const res = await this.request.put(`${this.apiUrl}${routePath}`, {
      data,
      headers: this.buildHeaders(headers, true),
      maxRedirects: 0,
    });
    this.captureCookies(res);
    return res;
  }

  async login(email: string, password: string): Promise<void> {
    const res = await this.post('/auth/login', { email, password });
    if (res.status() !== 200) {
      throw new Error(`Falha no login QA (${email}): HTTP ${res.status()} ${await res.text()}`);
    }
  }
}

export async function createQaBackendContext(
  request: APIRequestContext,
  suiteName: string,
): Promise<{
  baseUrl: string;
  apiUrl: string;
  databaseUrl: string;
  health: Record<string, unknown>;
  dbInfo: { database: string; server_addr: string };
  newClient: () => QaApiClient;
}> {
  const envCheck = await assertIsolatedBackendWriteEnv(suiteName);
  const dbInfo = runDbHelper<{ database: string; server_addr: string }>('verify', [], envCheck.databaseUrl);
  if (!dbInfo.database) {
    throw new Error(`[BLOQUEADO] Falha ao comprovar banco descartável (${redactUrlSecrets(envCheck.databaseUrl)}).`);
  }
  return {
    ...envCheck,
    dbInfo,
    newClient: () => new QaApiClient(request, envCheck.apiUrl),
  };
}
