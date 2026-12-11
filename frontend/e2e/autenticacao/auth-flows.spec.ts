import { expect, test } from '@playwright/test';
import { assertNotProduction, isProductionTarget } from '../helpers/env';
import { DEFAULT_FEATURES, installMockApi, makeUserSession } from '../fixtures/mockApi';
import { createQaBackendContext, runDbHelper } from '../helpers/qaBackend';

type QaCoreSeed = {
  password: string;
  player_a: { email: string };
};

test.describe('[AUTH] Autenticação, recuperação, Google OAuth e termos versionados @autenticacao', () => {
  test.skip(isProductionTarget(), 'Fluxos de autenticação rodam apenas fora de produção.');

  test('[AUTH][CT-01][UI-MOCK] Login exibe erro genérico em credencial inválida e redireciona quando autenticado', async ({
    page,
  }) => {
    assertNotProduction('auth-login-ui');
    let loggedIn = false;
    const attempts: Array<{ email?: string }> = [];

    await installMockApi(page, { authenticated: false }, ({ route, path, method }) => {
      if (path === '/api/me/session') {
        route.fulfill({ json: loggedIn ? makeUserSession(['client']) : { authenticated: false } });
        return true;
      }
      if (path === '/api/auth/login' && method === 'POST') {
        const body = route.request().postDataJSON() as { email?: string; password?: string };
        attempts.push({ email: body.email });
        if (body.password === 'errada') {
          route.fulfill({ status: 401, json: { detail: 'E-mail ou senha inválidos.' } });
        } else {
          loggedIn = true;
          route.fulfill({ json: { mfa_required: false, email_verified: true } });
        }
        return true;
      }
      return false;
    });

    await page.goto('/entrar', { waitUntil: 'domcontentloaded' });
    await page.locator('input[type="email"]').fill('jogador@teste.local');
    await page.locator('input[type="password"]').fill('errada');
    await page.getByRole('button', { name: 'Entrar', exact: true }).click();
    await expect(page.getByText(/E-mail ou senha inválidos/i)).toBeVisible({ timeout: 10_000 });
    await expect(page).toHaveURL(/\/entrar$/);

    await page.locator('input[type="password"]').fill('SenhaCerta!2026');
    await page.getByRole('button', { name: 'Entrar', exact: true }).click();
    await expect(page).not.toHaveURL(/\/entrar$/, { timeout: 10_000 });
    expect(attempts).toHaveLength(2);
  });

  test('[AUTH][CT-02][UI-MOCK] Botão Google OAuth respeita feature flag google_login_enabled', async ({ page }) => {
    assertNotProduction('auth-google-flag');
    await installMockApi(
      page,
      { authenticated: false },
      undefined,
      { ...DEFAULT_FEATURES, google_login_enabled: false },
    );

    await page.goto('/entrar', { waitUntil: 'domcontentloaded' });
    await expect(page.getByRole('heading', { level: 1 })).toBeVisible();
    await expect(page.getByRole('link', { name: /Google/i }).or(page.getByRole('button', { name: /Google/i }))).toHaveCount(0);
  });

  test('[AUTH][CT-03][UI-MOCK] Recuperação de senha envia e-mail exato e exibe mensagem neutra', async ({ page }) => {
    assertNotProduction('auth-recovery-ui');
    const calls: Array<{ path: string; body: Record<string, unknown> }> = [];

    await installMockApi(page, { authenticated: false }, ({ route, path, method }) => {
      if (path === '/api/auth/password/forgot' && method === 'POST') {
        calls.push({ path, body: route.request().postDataJSON() as Record<string, unknown> });
        route.fulfill({ json: { message: 'Se houver uma conta com este e-mail, enviaremos instruções em instantes.' } });
        return true;
      }
      return false;
    });

    await page.goto('/recuperar-senha', { waitUntil: 'domcontentloaded' });
    await expect(page.getByRole('heading', { level: 1 })).toBeVisible();
    await page.locator('input[type="email"]').fill('naoexiste@teste.local');
    await page.getByRole('button', { name: /Enviar/i }).click();
    await expect.poll(() => calls.length).toBe(1);
    expect(calls[0].body).toMatchObject({ email: 'naoexiste@teste.local' });
    await expect(page.getByText(/Se houver uma conta com este e-mail/i)).toBeVisible();
  });

  test('[AUTH][CT-04][REAL] Backend rejeita senha errada (401), emite cookies na senha certa (200) e não vaza conta em forgot', async ({
    request,
  }) => {
    const qa = await createQaBackendContext(request, 'auth-real');
    const seed = runDbHelper<QaCoreSeed>('seed-qa-core', [], qa.databaseUrl);

    const client = qa.newClient();
    const badLogin = await client.post('/auth/login', { email: seed.player_a.email, password: 'WrongPassword123' });
    expect(badLogin.status()).toBe(401);

    const okLogin = await client.post('/auth/login', { email: seed.player_a.email, password: seed.password });
    expect(okLogin.status()).toBe(200);
    expect((await client.get('/me/session')).status()).toBe(200);

    // Resposta idêntica para e-mail existente vs inexistente
    const f1 = await qa.newClient().post('/auth/password/forgot', { email: seed.player_a.email });
    const f2 = await qa.newClient().post('/auth/password/forgot', { email: 'inexistente_qa@teste.local' });
    expect(f1.status()).toBe(200);
    expect(f2.status()).toBe(200);
    expect(await f1.json()).toEqual(await f2.json());
  });
});
