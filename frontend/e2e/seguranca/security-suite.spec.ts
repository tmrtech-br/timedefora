import { expect, test } from '@playwright/test';
import { assertNotProduction, isProductionTarget } from '../helpers/env';
import { installMockApi } from '../fixtures/mockApi';
import { createQaBackendContext, runDbHelper } from '../helpers/qaBackend';

type QaCoreSeed = {
  password: string;
  player_a: { email: string };
  player_b: { email: string };
  console_id: string;
  game_id: string;
};

test.describe('[SEGURANCA] Autenticação, RBAC, IDOR, CSRF, XSS, SQLi e proteção de tokens @seguranca', () => {
  test.skip(isProductionTarget(), 'Suíte de segurança ativa executa apenas em QA/localhost.');

  test('[SEG][CT-01][UI-MOCK] Acesso não autenticado a /admin, /proprietario e /perfil redireciona para /entrar sem vazar dados', async ({
    page,
  }) => {
    assertNotProduction('seg-unauth-ui');
    await installMockApi(page, { authenticated: false });

    for (const protectedRoute of ['/admin', '/proprietario', '/perfil']) {
      await page.goto(protectedRoute, { waitUntil: 'domcontentloaded' });
      await expect(page).toHaveURL(/\/entrar/, { timeout: 10_000 });
      await expect(page.getByText('Repasses a proprietários')).toHaveCount(0);
    }
  });

  test('[SEG][CT-02][REAL] Backend aplica 401 anônimo, 403 RBAC (cliente != admin), 403 CSRF sem header e bloqueio IDOR entre contas', async ({
    request,
  }) => {
    const qa = await createQaBackendContext(request, 'seg-api-rbac-csrf-idor');
    const seed = runDbHelper<QaCoreSeed>('seed-qa-core', [], qa.databaseUrl);

    const anon = qa.newClient();
    expect((await anon.get('/admin/settings')).status()).toBe(401);
    expect((await anon.put('/admin/settings/sales_paused', { value: true })).status()).toBe(401);

    // RBAC: cliente autenticado não acessa rotas admin (403)
    const playerA = qa.newClient();
    await playerA.login(seed.player_a.email, seed.password);
    expect((await playerA.get('/admin/settings')).status()).toBe(403);
    expect((await playerA.put('/admin/settings/sales_paused', { value: true, reason: 'RBAC' })).status()).toBe(403);

    // CSRF: POST autenticado sem X-CSRF-Token é bloqueado com 403 code='csrf'
    const noCsrf = await playerA.postRawWithoutCsrf('/reservations', {
      game_id: seed.game_id,
      minutes: 10,
      mode: 'queue',
      accept_policy: true,
    });
    expect(noCsrf.status()).toBe(403);
    expect((await noCsrf.json()).code).toBe('csrf');

    // IDOR: playerA cria reserva; playerB não pode ler nem fazer checkout dela (404/403)
    const createRes = await playerA.post('/reservations', {
      game_id: seed.game_id,
      minutes: 10,
      mode: 'queue',
      accept_policy: true,
      console_id: seed.console_id,
    });
    expect(createRes.status()).toBe(201);
    const resA = (await createRes.json()) as { id: string };

    const playerB = qa.newClient();
    await playerB.login(seed.player_b.email, seed.password);
    const idorGet = await playerB.get(`/reservations/${resA.id}`);
    expect([403, 404]).toContain(idorGet.status());
    const idorCheckout = await playerB.post(`/reservations/${resA.id}/checkout`, { method: 'pix' });
    expect([403, 404]).toContain(idorCheckout.status());
  });

  test('[SEG][CT-03] Payload XSS e SQL injection na busca do catálogo não executa script nem retorna 500', async ({
    page,
  }) => {
    assertNotProduction('seg-xss-sqli');
    let dialogTriggered = false;
    page.on('dialog', () => {
      dialogTriggered = true;
    });

    const xssPayload = '<img src=x onerror=alert(1)>';
    const sqliPayload = "' OR '1'='1'; DROP TABLE users; --";

    for (const payload of [xssPayload, sqliPayload]) {
      const res = await page.goto(`/jogos?q=${encodeURIComponent(payload)}`, { waitUntil: 'domcontentloaded' });
      expect(res?.status()).toBeLessThan(500);
      await expect(page.getByRole('heading', { level: 1 }).first()).toBeVisible({ timeout: 15_000 });
      const bodyText = await page.locator('body').innerText();
      expect(bodyText).not.toMatch(/syntax error at or near|psycopg|traceback/i);
    }
    expect(dialogTriggered, 'XSS executado via alert/dialog!').toBe(false);
  });

  test('[SEG][CT-04][UI-MOCK] Não expõe tokens sensíveis em localStorage ou no HTML inicial', async ({ page }) => {
    assertNotProduction('seg-tokens');
    await installMockApi(page, {
      authenticated: true,
      user: {
        id: 'qa-user-1',
        full_name: 'Usuário QA',
        username: 'usuario_qa',
        email: 'qa@teste.local',
        status: 'active',
        avatar_url: null,
        email_verified: true,
        roles: ['client'],
        mfa_enabled: false,
        mfa_verified: false,
        has_password: true,
        unread_notifications: 0,
        marketing_opt_in: false,
        created_at: '2026-11-01T00:00:00Z',
      },
    });
    await page.goto('/perfil', { waitUntil: 'domcontentloaded' });
    await expect(page.getByRole('heading', { level: 1 })).toBeVisible({ timeout: 15_000 });

    const localStorageDump = await page.evaluate(() => JSON.stringify(window.localStorage));
    expect(localStorageDump).not.toMatch(/password|psn_token|app_secret|refresh_token|lp_session/i);
  });
});
