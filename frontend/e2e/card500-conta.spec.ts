import { expect, test, type Page } from '@playwright/test';

const ME = {
  id: 'u1', full_name: 'Jogador Teste', username: 'jogador', email: 'j@example.com', status: 'active',
  avatar_url: null, email_verified: true, roles: ['player'], mfa_enabled: false, mfa_verified: false,
  has_password: true, unread_notifications: 0, marketing_opt_in: false, created_at: '2026-01-01T00:00:00.000Z',
};

async function mock(page: Page, broken = false) {
  const reply = (body: unknown, status = 200) => ({ status, contentType: 'application/json', body: JSON.stringify(body) });
  await page.route('**/api/**', (route) => route.fulfill(reply({})));
  await page.route('**/api/maintenance', (route) => route.fulfill(reply({ state: 'off' })));
  await page.route('**/api/me/session', (route) => route.fulfill(reply({ authenticated: true, user: ME })));
  const data: Record<string, unknown> = {
    stats: { minutes_played: 90, sessions: 2, total_spent_cents: 2500, favorites: 1, top_games: [] },
    'linked-accounts': [],
    'notification-preferences': { email_queue_updates: true, email_reminders: true, email_marketing: false, in_app_enabled: true, reminder_minutes: [10] },
    sessions: [],
    'data-requests': [],
  };
  for (const [name, body] of Object.entries(data)) {
    await page.route(`**/api/me/${name}`, (route) => route.fulfill(broken ? reply({ detail: 'falhou' }, 500) : reply(body)));
  }
}

test('perfil: Salvar só fica ativo com mudança e há botão Trocar foto', async ({ page }) => {
  await mock(page);
  await page.goto('/perfil');
  const save = page.getByRole('button', { name: 'Salvar', exact: true });
  await expect(save).toBeDisabled();
  await page.getByLabel(/^Nome completo/).fill('Outro Nome');
  await expect(save).toBeEnabled();
  await expect(page.getByRole('button', { name: 'Trocar foto' })).toBeVisible();
  await expect(page.getByText('Total gasto')).toBeVisible();
});

test('configurações: 5 min é sempre ativo e exclusão leva ao perfil', async ({ page }) => {
  await mock(page);
  await page.goto('/configuracoes');
  await expect(page.getByText('5 min · sempre ativo')).toBeVisible();
  await page.getByLabel(/^O que você quer pedir/).selectOption('deletion');
  await page.getByRole('button', { name: 'Ir para exclusão' }).click();
  await expect(page).toHaveURL(/\/perfil#account-deletion-title$/);
});

test('falha de um bloco diz o que não carregou, dentro do bloco', async ({ page }) => {
  await mock(page, true);
  await page.goto('/perfil');
  await expect(page.getByText(/Não foi possível carregar as estatísticas/)).toBeVisible();
  await expect(page.getByText(/Não foi possível carregar as contas vinculadas/)).toBeVisible();
  await page.goto('/configuracoes');
  await expect(page.getByText(/Não foi possível carregar as notificações/)).toBeVisible();
  await expect(page.getByText(/Não foi possível carregar as sessões ativas/)).toBeVisible();
});
