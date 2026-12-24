import { expect, test, type Locator, type Page } from '@playwright/test';

const ADMIN_USER = {
  id: 'admin-1',
  full_name: 'Admin Teste',
  username: 'admin',
  email: 'admin@locaplay.local',
  status: 'active',
  avatar_url: null,
  email_verified: true,
  roles: ['superadmin'],
  mfa_enabled: true,
  mfa_verified: true,
  has_password: true,
  admin_mfa_required: false,
  permission_overrides: {},
  unread_notifications: 0,
  marketing_opt_in: false,
  created_at: '2026-01-01T00:00:00Z',
};

async function mockAdminApi(page: Page) {
  await page.route('**/api/**', async (route) => {
    const url = new URL(route.request().url());
    const path = url.pathname;
    if (path.endsWith('/me/session')) {
      return route.fulfill({ json: { authenticated: true, user: ADMIN_USER } });
    }
    // Este endpoint devolve um objeto, não uma lista.
    if (path.includes('/admin/owner-reviews/agent-pending')) {
      return route.fulfill({ json: { consoles: [], released_agents: 0 } });
    }
    if (
      path.includes('/admin/owner-reviews')
      || path.includes('/admin/agents')
      || path.includes('/admin/capture-devices')
      || path.includes('/admin/control-adapters')
    ) {
      return route.fulfill({ json: [] });
    }
    return route.fulfill({ json: {} });
  });
}

async function mustBox(locator: Locator) {
  await expect(locator).toBeVisible();
  const box = await locator.boundingBox();
  expect(box).not.toBeNull();
  expect(box!.width).toBeGreaterThan(0);
  expect(box!.height).toBeGreaterThan(0);
  return box!;
}

for (const viewport of [
  { width: 1280, height: 800 },
  { width: 390, height: 844 },
]) {
  test.describe(`Espaçamento no painel admin (${viewport.width}px)`, () => {
    test.use({ viewport });

    test.beforeEach(async ({ page }) => {
      await mockAdminApi(page);
    });

    test('/admin/aprovacoes mantém filtros e botão próximos sem sobreposição ou corte', async ({ page }) => {
      await page.goto('/admin/aprovacoes');

      const search = page.getByLabel('Buscar cadastro');
      const status = page.getByLabel('Situação');
      const refreshBtn = page.getByRole('button', { name: 'Atualizar status' });

      const searchBox = await mustBox(search);
      const statusBox = await mustBox(status);
      const btnBox = await mustBox(refreshBtn);

      expect(searchBox.x + searchBox.width).toBeLessThanOrEqual(viewport.width);
      expect(statusBox.x + statusBox.width).toBeLessThanOrEqual(viewport.width);
      expect(btnBox.x + btnBox.width).toBeLessThanOrEqual(viewport.width);

      if (viewport.width >= 1280) {
        expect(Math.abs(btnBox.y - searchBox.y)).toBeLessThanOrEqual(2);
        expect(Math.abs(btnBox.y - statusBox.y)).toBeLessThanOrEqual(2);
        const horizontalGap = btnBox.x - (statusBox.x + statusBox.width);
        expect(horizontalGap).toBeGreaterThanOrEqual(4);
        expect(horizontalGap).toBeLessThanOrEqual(16);
      } else {
        expect(statusBox.y).toBeGreaterThanOrEqual(searchBox.y + searchBox.height);
        const verticalGap = btnBox.y - (statusBox.y + statusBox.height);
        expect(verticalGap).toBeGreaterThanOrEqual(0);
        expect(verticalGap).toBeLessThanOrEqual(12);
      }
    });

    test('/admin/agentes card Capturadoras HDMI aproxima título, subtítulo e botão Novo cadastro', async ({ page }) => {
      await page.goto('/admin/agentes');

      const card = page.locator('section.card').filter({
        has: page.getByRole('heading', { name: 'Capturadoras HDMI' }),
      });
      const title = card.getByRole('heading', { name: 'Capturadoras HDMI' });
      const subtitle = card.getByText(/Cada console precisa de uma entrada de captura independente/);
      const newBtn = card.getByRole('button', { name: 'Novo cadastro' });

      const titleBox = await mustBox(title);
      const subBox = await mustBox(subtitle);
      const btnBox = await mustBox(newBtn);

      expect(subBox.x + subBox.width).toBeLessThanOrEqual(viewport.width);
      expect(btnBox.x + btnBox.width).toBeLessThanOrEqual(viewport.width);

      const titleToSub = subBox.y - (titleBox.y + titleBox.height);
      const subToBtn = btnBox.y - (subBox.y + subBox.height);

      expect(titleToSub).toBeGreaterThanOrEqual(0);
      expect(titleToSub).toBeLessThanOrEqual(10);
      expect(subToBtn).toBeGreaterThanOrEqual(0);
      expect(subToBtn).toBeLessThanOrEqual(16);
    });
  });
}
