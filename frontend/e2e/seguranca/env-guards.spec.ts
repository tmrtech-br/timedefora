import { execFileSync } from 'node:child_process';
import fs from 'node:fs';
import path from 'node:path';
import { expect, test } from '@playwright/test';
import {
  assertIsolatedBackendWriteEnv,
  assertNoExternalProxy,
  assertNoRealCredentials,
  assertNotProduction,
  assertQaOptIn,
  assertSafeDatabaseUrl,
  assertSafeTargetUrl,
  assertWriteOptIn,
  installExternalNetworkGuard,
  isProductionTarget,
  isQaWriteEnabled,
  redactUrlSecrets,
  safeLocalFetch,
  SafetyError,
  sanitizeText,
  validateHealthPayload,
  verifyBackendDatabaseBinding,
  verifyTargetApiIsolation,
} from '../helpers/env';

const SAFE_ENV: NodeJS.ProcessEnv = {
  E2E_QA_OPT_IN: '1',
  E2E_ALLOW_WRITE: '1',
  E2E_BASE_URL: 'http://127.0.0.1:3018',
  E2E_API_URL: 'http://127.0.0.1:8018',
  E2E_DATABASE_URL: 'postgresql://postgres@127.0.0.1:5438/locaplay_e2e_test',
};

const loopbackDns = async () => [{ address: '127.0.0.1', family: 4 }];

function makeFetch(healthOverrides: Record<string, unknown> = {}, status = 200, headers: Record<string, string> = {}) {
  return (async (input: RequestInfo | URL) => {
    const url = typeof input === 'string' ? input : input instanceof URL ? input.href : input.url;
    if (url.endsWith('/health')) {
      return new Response(
        JSON.stringify({
          status: 'ok',
          database: true,
          env: 'test',
          payment_provider: 'simulated',
          payments_simulated: true,
          email_provider: 'dev',
          real_consoles_validated: false,
          ...healthOverrides,
        }),
        { status, headers: { 'content-type': 'application/json', ...headers } },
      );
    }
    return new Response('<html>ok</html>', { status: 200 });
  }) as typeof fetch;
}

test.describe('[GUARDAS] Isolamento de ambiente, allowlist, opt-in e bloqueio fail-closed @seguranca @guardas', () => {
  test('[GUARDAS][CT-01] Bloqueia por padrão sem opt-in explícito (E2E_QA_OPT_IN=1 e E2E_ALLOW_WRITE=1)', () => {
    for (const bad of [undefined, '', '0', 'false', 'true', 'yes']) {
      const env = { ...SAFE_ENV, E2E_QA_OPT_IN: bad };
      expect(() => assertQaOptIn(env)).toThrow(SafetyError);
      expect(() => assertNotProduction('guard-test', undefined, env)).toThrow(SafetyError);
      expect(isQaWriteEnabled(env)).toBe(false);
    }

    for (const badWrite of [undefined, '', '0', 'false', 'true']) {
      const env = { ...SAFE_ENV, E2E_ALLOW_WRITE: badWrite };
      expect(() => assertWriteOptIn(env)).toThrow(SafetyError);
      expect(isQaWriteEnabled(env)).toBe(false);
    }

    expect(isQaWriteEnabled(SAFE_ENV)).toBe(true);
  });

  test('[GUARDAS][CT-02] Valida frontend e E2E_API_URL independentemente com allowlist estrita', async () => {
    // Frontend localhost + API produção -> bloqueado
    const prodApiEnv: NodeJS.ProcessEnv = {
      ...SAFE_ENV,
      E2E_BASE_URL: 'http://localhost:3000',
      E2E_API_URL: 'https://api.timedefora.com.br',
    };
    expect(isProductionTarget(undefined, undefined, prodApiEnv)).toBe(true);
    expect(() => assertNotProduction('split-prod-api', undefined, prodApiEnv)).toThrow(SafetyError);
    expect(isQaWriteEnabled(prodApiEnv)).toBe(false);

    // Frontend produção + API localhost -> bloqueado
    const prodFrontEnv: NodeJS.ProcessEnv = {
      ...SAFE_ENV,
      E2E_BASE_URL: 'https://timedefora.com.br',
      E2E_API_URL: 'http://127.0.0.1:8018',
    };
    expect(isProductionTarget(undefined, undefined, prodFrontEnv)).toBe(true);
    expect(() => assertNotProduction('split-prod-front', undefined, prodFrontEnv)).toThrow(SafetyError);

    // Escrita real exige E2E_API_URL explícita (não assume :8000)
    const missingApiEnv: NodeJS.ProcessEnv = { ...SAFE_ENV };
    delete missingApiEnv.E2E_API_URL;
    expect(isQaWriteEnabled(missingApiEnv)).toBe(false);
    await expect(
      assertIsolatedBackendWriteEnv('missing-api', { env: missingApiEnv, fetchImpl: makeFetch(), dnsLookup: loopbackDns }),
    ).rejects.toThrow(SafetyError);

    // URLs com credenciais, esquemas inválidos, espaços ou domínios externos são rejeitadas
    for (const badUrl of [
      '',
      'http://user:pass@127.0.0.1:8018',
      'ftp://127.0.0.1:8018',
      'http://127.0.0.1:8018/path with space',
      'http://192.168.1.10:8018',
      'https://foo.supabase.co',
      'https://timedefora.com.br',
    ]) {
      await expect(assertSafeTargetUrl(badUrl, { label: 'teste', dnsLookup: loopbackDns })).rejects.toThrow(SafetyError);
    }

    for (const goodUrl of ['http://127.0.0.1:8018/', 'http://localhost:3018', 'http://[::1]:8018']) {
      await expect(assertSafeTargetUrl(goodUrl, { label: 'teste', dnsLookup: loopbackDns })).resolves.toBeTruthy();
    }
  });

  test('[GUARDAS][CT-03] Localhost não garante isolamento: /health staging, smtp, real payment ou consoles reais bloqueiam', async () => {
    const badHealthCases: Array<Record<string, unknown>> = [
      { env: 'staging' },
      { env: 'production' },
      { env: '' },
      { email_provider: 'smtp' },
      { email_provider: 'resend' },
      { payment_provider: 'mercadopago' },
      { payments_simulated: false },
      { real_consoles_validated: true },
      { database: false },
      { status: 'degraded' },
    ];

    for (const override of badHealthCases) {
      expect(() =>
        validateHealthPayload({
          status: 'ok',
          database: true,
          env: 'test',
          payment_provider: 'simulated',
          payments_simulated: true,
          email_provider: 'dev',
          real_consoles_validated: false,
          ...override,
        }),
      ).toThrow(SafetyError);

      await expect(
        assertIsolatedBackendWriteEnv('localhost-staging', {
          env: SAFE_ENV,
          fetchImpl: makeFetch(override),
          dnsLookup: loopbackDns,
        }),
      ).rejects.toThrow(SafetyError);
    }

    // Ambiente local verdadeiramente isolado passa no gate completo
    const ok = await assertIsolatedBackendWriteEnv('isolated-ok', {
      env: SAFE_ENV,
      fetchImpl: makeFetch(),
      dnsLookup: loopbackDns,
    });
    expect(ok.apiUrl).toBe('http://127.0.0.1:8018');
    expect(ok.health.env).toBe('test');
  });

  test('[GUARDAS][CT-04] Valida banco descartável e bloqueia nomes reservados/produção/remotos', async () => {
    for (const badDb of [
      '',
      'postgresql://postgres@127.0.0.1:5432/locaplay',
      'postgresql://postgres@127.0.0.1:5432/postgres',
      'postgresql://postgres@127.0.0.1:5432/prod_test',
      'postgresql://postgres@127.0.0.1:5432/staging_test',
      'postgresql://postgres@127.0.0.1:5432/live_e2e',
      'postgresql://postgres@db.abc.supabase.co:5432/locaplay_test',
      'postgresql://postgres@127.0.0.1:5432/locaplay_test?service=prod',
      'postgresql://postgres@10.0.0.5:5432/locaplay_test',
    ]) {
      await expect(assertSafeDatabaseUrl(badDb, { dnsLookup: loopbackDns })).rejects.toThrow(SafetyError);
    }

    for (const goodDb of [
      'postgresql://postgres@127.0.0.1:5438/locaplay_e2e_test',
      'postgresql://postgres@localhost:5432/locaplay_test',
      'postgresql://postgres@127.0.0.1:5439/perf_qa',
    ]) {
      await expect(assertSafeDatabaseUrl(goodDb, { dnsLookup: loopbackDns })).resolves.toBe(goodDb);
    }
  });

  test('[GUARDAS][CT-05] Bloqueia proxies, credenciais reais, DNS rebinding e redirects externos (HTTP e Playwright)', async ({ page }) => {
    expect(() => assertNoExternalProxy({ HTTPS_PROXY: 'http://127.0.0.1:8888' })).toThrow(SafetyError);
    expect(() => assertNoRealCredentials({ MP_ACCESS_TOKEN: 'APP_USR-123' })).toThrow(SafetyError);
    expect(() => assertNoRealCredentials({ SUPABASE_SERVICE_ROLE_KEY: 'eyJhbGciOiJIUzI1NiJ9.xxx' })).toThrow(SafetyError);
    expect(() => assertNoRealCredentials({ APP_SECRET_KEY: 'sk_live_abc123' })).toThrow(SafetyError);

    // DNS rebinding: localhost resolve para IP público
    await expect(
      assertSafeTargetUrl('http://localhost:8018', {
        label: 'rebinding',
        dnsLookup: async () => [{ address: '54.10.20.30', family: 4 }],
      }),
    ).rejects.toThrow(/não loopback/i);

    // Redirect HTTP 302 para produção bloqueado
    const redirectFetch = (async () =>
      new Response(null, { status: 302, headers: { location: 'https://timedefora.com.br/entrar' } })) as typeof fetch;
    await expect(
      safeLocalFetch('http://127.0.0.1:8018/health', { fetchImpl: redirectFetch, dnsLookup: loopbackDns }),
    ).rejects.toThrow(/Redirect HTTP 302 bloqueado/i);
    await expect(
      verifyTargetApiIsolation('http://127.0.0.1:8018', { fetchImpl: redirectFetch, dnsLookup: loopbackDns }),
    ).rejects.toThrow(/Redirect HTTP 302 bloqueado/i);

    // Guard no navegador bloqueia requisições/redirects para fora do localhost
    const guard = await installExternalNetworkGuard(page);
    await page.route('http://127.0.0.1:3018/local-redirect', (route) =>
      route.fulfill({ status: 302, headers: { Location: 'https://timedefora.com.br/' } }),
    );
    await page.route('http://127.0.0.1:3018/local-page', (route) =>
      route.fulfill({
        contentType: 'text/html',
        body: '<html><body><img src="https://timedefora.com.br/pixel.png" /></body></html>',
      }),
    );
    await page.goto('http://127.0.0.1:3018/local-page', { waitUntil: 'domcontentloaded' });
    expect(guard.blockedRequests.some((r) => r.includes('timedefora.com.br'))).toBe(true);

    // Sanitização de segredos
    expect(redactUrlSecrets('postgresql://user:supersecret@127.0.0.1:5438/locaplay_e2e_test?password=abc')).not.toContain('supersecret');
    expect(redactUrlSecrets('postgresql://user:supersecret@127.0.0.1:5438/locaplay_e2e_test?password=abc')).not.toContain('=abc');
    expect(sanitizeText('Authorization: Bearer secret-jwt-token')).toBe('Authorization: Bearer ***');
  });

  test('[GUARDAS][CT-06] Comprova vínculo API<->DB via sonda e valida ?host=/?hostaddr=/?service= no helper Python', async () => {
    const cleanups: string[] = [];
    const probe = {
      create: () => ({ slug: 'qa-probe-abc123', nonce: 'abc123', database: 'locaplay_e2e_test' }),
      cleanup: (slug: string) => {
        cleanups.push(slug);
      },
    };

    // Caso 1: API enxerga exatamente a sonda inserida no banco descartável -> OK
    const matchingFetch = (async () =>
      new Response(JSON.stringify([{ slug: 'qa-probe-abc123', title: 'QA Probe abc123' }]), {
        status: 200,
        headers: { 'content-type': 'application/json' },
      })) as typeof fetch;

    const bound = await verifyBackendDatabaseBinding('http://127.0.0.1:8018', probe, {
      fetchImpl: matchingFetch,
      dnsLookup: loopbackDns,
    });
    expect(bound).toEqual({ database: 'locaplay_e2e_test', slug: 'qa-probe-abc123' });
    expect(cleanups).toEqual(['qa-probe-abc123']);

    // Caso 2: API ligada em outro banco (sonda ausente) -> bloqueia fail-closed e executa cleanup
    const mismatchFetch = (async () =>
      new Response(JSON.stringify([]), {
        status: 200,
        headers: { 'content-type': 'application/json' },
      })) as typeof fetch;

    await expect(
      verifyBackendDatabaseBinding('http://127.0.0.1:8018', probe, {
        fetchImpl: mismatchFetch,
        dnsLookup: loopbackDns,
      }),
    ).rejects.toThrow(/bancos diferentes/i);
    expect(cleanups).toEqual(['qa-probe-abc123', 'qa-probe-abc123']);

    // Helper Python qa_db_helper.assert_disposable_db também bloqueia ?host=/hostaddr=/service=/PGHOST=
    const localAppData = process.env.LOCALAPPDATA || '';
    const venvPy = path.join(localAppData, 'LocadoraOnline-qa', 'venv313', 'Scripts', 'python.exe');
    const pyBin = process.env.E2E_PYTHON_PATH || (fs.existsSync(venvPy) ? venvPy : 'python');
    const helperDir = path.resolve(__dirname, '..', 'helpers');
    const pyScript = [
      'import json, sys, os',
      `sys.path.insert(0, ${JSON.stringify(helperDir)})`,
      'from qa_db_helper import assert_disposable_db',
      'bad = [',
      '  "postgresql://postgres@127.0.0.1:5438/locaplay_e2e_test?host=evil.com",',
      '  "postgresql://postgres@127.0.0.1:5438/locaplay_e2e_test?host=127.0.0.1,8.8.8.8",',
      '  "postgresql://postgres@127.0.0.1:5438/locaplay_e2e_test?hostaddr=54.10.20.30",',
      '  "postgresql://postgres@127.0.0.1:5438/locaplay_e2e_test?service=prod",',
      '  "host=10.0.0.5 dbname=locaplay_e2e_test",',
      ']',
      'blocked = []',
      'for dsn in bad:',
      '  try:',
      '    assert_disposable_db(dsn)',
      '  except RuntimeError as exc:',
      '    blocked.append(str(exc))',
      'env_blocked = []',
      'for key, value in [("PGHOST", "192.0.2.10"), ("PGHOSTADDR", "192.0.2.10"), ("PGSERVICE", "prod"), ("PGSERVICEFILE", "remote-service.conf")]:',
      '  os.environ[key] = value',
      '  try:',
      '    assert_disposable_db("postgresql://postgres@127.0.0.1:55492/locaplay_e2e_test")',
      '  except RuntimeError as exc:',
      '    assert key in str(exc), str(exc)',
      '    env_blocked.append(key)',
      '  finally:',
      '    os.environ.pop(key, None)',
      'ok = assert_disposable_db("postgresql://postgres@127.0.0.1:5438/locaplay_e2e_test?host=localhost")',
      'print(json.dumps({"count": len(blocked), "ok": ok, "env_blocked": env_blocked}))',
    ].join('\n');

    const pyOut = JSON.parse(
      execFileSync(pyBin, ['-c', pyScript], { encoding: 'utf8', env: { ...process.env, PGHOST: '', PGHOSTADDR: '', PGSERVICE: '', PGSERVICEFILE: '' } }),
    ) as { count: number; ok: string; env_blocked: string[] };
    expect(pyOut.env_blocked).toEqual(['PGHOST', 'PGHOSTADDR', 'PGSERVICE', 'PGSERVICEFILE']);
    expect(pyOut.count).toBe(5);
    expect(pyOut.ok).toContain('locaplay_e2e_test');
  });
});

// Pure URL validation only: never connects to the reserved production port.
test('[GUARDAS][313] Porta 8000 bloqueada sem transporte', async () => {
  for (const host of ['127.0.0.1', 'localhost', '[::1]']) {
    await expect(assertSafeTargetUrl(`http://${host}:8000`, { checkDns: false })).rejects.toThrow(/8000/);
  }
  await expect(assertSafeTargetUrl('http://127.0.0.1:55493', { checkDns: false })).resolves.toContain('55493');
});
