import { expect, test, type Page } from '@playwright/test';

const CONSOLE_ID = '11111111-1111-1111-1111-111111111111';
const NOTICE = 'Este console é só para aluguel nos horários vendidos. Não use o console nesses horários.';

async function mockOwnerPortal(page: Page) {
  await page.route('**/api/**', async (route) => {
    const path = new URL(route.request().url()).pathname;

    if (path === '/api/maintenance') {
      return route.fulfill({ json: { state: 'off' } });
    }
    if (path === '/api/me/session') {
      return route.fulfill({
        json: {
          authenticated: true,
          user: {
            id: 'owner-1',
            roles: ['owner'],
            username: 'DonoTeste',
            email: 'dono@example.test',
            email_verified: true,
            admin_mfa_required: false,
          },
        },
      });
    }
    if (path === '/api/owner/program-terms') {
      return route.fulfill({
        json: {
          id: 'terms-1',
          version: '1',
          title: 'Termos',
          body: 'Termos de uso',
          accepted_at: '2026-11-01T00:00:00Z',
          is_owner: true,
          is_staff: false,
        },
      });
    }
    if (path === '/api/owner/consoles') {
      return route.fulfill({
        json: [{
          id: CONSOLE_ID,
          code: 'PS4-DONO-01',
          name: 'PS4 Sala',
          status: 'unconfigured',
          is_published: false,
          platform_code: 'PS4',
          model: 'Slim',
          location: 'Sala',
          description: '',
          serial_number: null,
          agent_id: null,
          psn_account_id: null,
          owner_requested_psn_account_id: null,
          review_status: 'draft',
          review_notes: '',
          submitted_at: null,
          reviewed_at: null,
          approved_at: null,
          pending: {},
        }],
      });
    }
    if (path === `/api/owner/consoles/${CONSOLE_ID}/review`) {
      return route.fulfill({
        json: {
          status: 'draft',
          missing: [],
          setup: { connection: true, psn: true, games: true, price: true, availability: false },
        },
      });
    }
    if (path === `/api/owner/consoles/${CONSOLE_ID}/hours`) {
      return route.fulfill({ json: { hours: [], pending: null } });
    }
    if (path === `/api/owner/consoles/${CONSOLE_ID}/games`) {
      return route.fulfill({ json: { games: [], assignments: [], drafts: [], owned_games: [] } });
    }
    return route.fulfill({ status: 200, json: [] });
  });
}

async function expectNoticeVisibleWithoutOverflow(page: Page, viewportWidth: number) {
  const notice = page.getByText(NOTICE, { exact: true });
  await expect(notice).toBeVisible();

  const alert = page.locator('.alert', { hasText: NOTICE });
  await expect(alert).toHaveCount(1);
  await expect(alert.locator('a, button')).toHaveCount(0);

  const box = await alert.boundingBox();
  expect(box).not.toBeNull();
  expect(box!.x).toBeGreaterThanOrEqual(0);
  expect(box!.width).toBeGreaterThan(0);
  expect(box!.height).toBeGreaterThan(0);
  expect(box!.x + box!.width).toBeLessThanOrEqual(viewportWidth + 1);
}

for (const viewport of [
  { name: 'desktop', width: 1280, height: 800 },
  { name: 'mobile', width: 390, height: 844 },
]) {
  test(`aviso de console exclusivo para aluguel aparece nas duas telas do proprietário (${viewport.name})`, async ({ page }) => {
    await page.setViewportSize({ width: viewport.width, height: viewport.height });
    await mockOwnerPortal(page);

    await page.goto('/proprietario#cadastro');
    await page.getByRole('button', { name: 'Continuar cadastro' }).click();

    const tabs = page.getByRole('navigation', { name: 'Progresso do cadastro' });

    await tabs.getByRole('button', { name: 'Dados do console' }).click();
    await expect(page.getByRole('heading', { name: '1. Dados do console' })).toBeVisible();
    await expectNoticeVisibleWithoutOverflow(page, viewport.width);

    await tabs.getByRole('button', { name: 'Disponibilidade' }).click();
    await expect(page.getByRole('heading', { name: 'Dias e horários disponíveis' })).toBeVisible();
    await expectNoticeVisibleWithoutOverflow(page, viewport.width);
  });
}

test('aviso não aparece fora do portal do proprietário', async ({ page }) => {
  await page.route('**/api/**', async (route) => {
    const path = new URL(route.request().url()).pathname;

    if (path === '/api/maintenance') {
      return route.fulfill({ json: { state: 'off' } });
    }
    if (path === '/api/me/session') {
      return route.fulfill({
        json: {
          authenticated: true,
          user: {
            id: 'cust-1',
            roles: ['customer'],
            username: 'ClienteTeste',
            email: 'cliente@example.test',
            email_verified: true,
          },
        },
      });
    }
    if (path === '/api/catalog/home') {
      return route.fulfill({
        json: {
          demo_mode: false,
          sales_paused: false,
          featured: null,
          featured_games: [],
          live_queue: null,
        },
      });
    }
    return route.fulfill({ status: 200, json: [] });
  });

  await page.goto('/');
  await expect(page.getByRole('heading', { name: 'Jogos em destaque' })).toBeVisible();
  await expect(page.getByText(NOTICE)).toHaveCount(0);
});
