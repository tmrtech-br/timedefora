import { expect, test, type Page } from '@playwright/test';

async function mockAuth(page: Page, options: { mfaRequired: boolean; roles?: string[] }) {
  let loggedIn = false;
  // Isole também as páginas de destino e a disponibilidade do serviço.
  const responses: Record<string, unknown> = {
    '/maintenance': { state: 'off' },
    '/features': { google_login_enabled: false },
    '/health': { payments_simulated: true },
    '/auth/google/status': { configured: false },
    // A home pede ?part=public e ?part=live.
    '/catalog/home**': { featured: null, featured_games: [], live_queue: null, demo_mode: true, sales_paused: false },
    '/me/queues': [],
  };
  for (const [path, json] of Object.entries(responses)) {
    await page.route(`**/api${path}`, (route) => route.fulfill({ json }));
  }
  await page.route('**/api/me/session', async (route) => {
    if (!loggedIn) {
      await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ authenticated: false }) });
      return;
    }
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        authenticated: true,
        user: {
          id: 'e2e-user',
          full_name: 'Usuário Teste',
          username: 'usuario_teste',
          email: 'teste@locaplay.local',
          status: 'active',
          avatar_url: null,
          email_verified: true,
          roles: options.roles ?? ['customer'],
          mfa_enabled: options.mfaRequired,
          mfa_verified: false,
          has_password: true,
          unread_notifications: 0,
          marketing_opt_in: false,
          created_at: '2026-01-01T00:00:00Z',
        },
      }),
    });
  });
  await page.route('**/api/auth/login', async (route) => {
    loggedIn = true;
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({ mfa_required: options.mfaRequired, email_verified: true }),
    });
  });
}

async function submitLogin(page: Page, proximo: string) {
  await page.goto(`/entrar?proximo=${encodeURIComponent(proximo)}`);
  await page.getByLabel('E-mail').fill('teste@locaplay.local');
  await page.getByLabel(/^Senha/).first().fill('SenhaForte123!');
  const origin = new URL(page.url()).origin;
  // Aguarde a navegação (incluindo compilação inicial no Next dev) antes de
  // conferir o destino exato; nenhuma navegação é realizada pelo teste.
  await Promise.all([
    page.waitForURL((url) => url.pathname !== '/entrar'),
    page.getByRole('button', { name: 'Entrar', exact: true }).click(),
  ]);
  expect(new URL(page.url()).origin).toBe(origin);
}

for (const external of ['https://exemplo.externo.invalid/phish', '//exemplo.externo.invalid', '/\\exemplo.externo.invalid', '/\t/exemplo.externo.invalid']) {
  test(`bloqueia redirecionamento externo após login (${external})`, async ({ page }) => {
    await mockAuth(page, { mfaRequired: false });
    await submitLogin(page, external);
    await expect(page).toHaveURL((url) => url.pathname === '/');
  });
}

test('permite redirecionamento interno após login', async ({ page }) => {
  await mockAuth(page, { mfaRequired: false });
  await submitLogin(page, '/minhas-filas');
  await expect(page).toHaveURL((url) => url.pathname === '/minhas-filas');
});

test('preserva destino interno ao redirecionar para /mfa', async ({ page }) => {
  await mockAuth(page, { mfaRequired: true, roles: ['admin'] });
  await submitLogin(page, '/admin');
  await expect(page).toHaveURL((url) => url.pathname === '/mfa' && url.searchParams.get('proximo') === '/admin');
});

test('bloqueia destino externo ao redirecionar para /mfa', async ({ page }) => {
  await mockAuth(page, { mfaRequired: true, roles: ['admin'] });
  await submitLogin(page, '//exemplo.externo.invalid');
  await expect(page).toHaveURL((url) => url.pathname === '/mfa' && url.searchParams.get('proximo') === '/');
});
