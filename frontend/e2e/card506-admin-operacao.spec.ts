import { expect, test, type Locator, type Route } from '@playwright/test';
import { installMockApi, makeUserSession } from './fixtures/mockApi';
import { assertNotProduction } from './helpers/env';

// Card 506, pacote 6: jogos, operação e repasses mostram o giro no botão. Tudo mockado.
async function clickBusy(button: Locator, label: string) {
  await button.page().waitForTimeout(500);
  const before = Math.round((await button.boundingBox())!.width);
  await button.click();
  await expect(button).toHaveAttribute('aria-busy', 'true');
  await expect(button.getByText(label)).toBeAttached();
  await expect(button.locator('[data-spinner]')).toBeVisible();
  expect(Math.round((await button.boundingBox())!.width)).toBe(before);
}
async function slow(route: Route, posts: string[], json: unknown = { ok: true }) {
  posts.push(`${route.request().method()} ${new URL(route.request().url()).pathname}`);
  await new Promise((resolve) => setTimeout(resolve, 1500));
  await route.fulfill({ json });
}

test.beforeEach(() => assertNotProduction('card506-admin-operacao'));

test('atualizar lista de jogos da PSN: botão gira e envia uma vez', async ({ page }) => {
  const posts: string[] = [];
  await installMockApi(page, makeUserSession(['superadmin']), ({ route, path, method }) => {
    if (method === 'POST' && path === '/api/admin/games/title-catalog/sync') { void slow(route, posts, { complete: true }); return true; }
    if (path === '/api/admin/games/title-catalog/status') { void route.fulfill({ json: { last_sync_at: null, complete: null } }); return true; }
    if (path.startsWith('/api/admin/')) { void route.fulfill({ json: [] }); return true; }
    return false;
  });
  await page.goto('/admin/jogos');
  await clickBusy(page.getByRole('button', { name: /Atualizar lista de jogos da PSN|Atualizando lista/ }), 'Atualizando lista de jogos…');
  await expect.poll(() => posts).toEqual(['POST /api/admin/games/title-catalog/sync']);
});

test('registrar incidente: botão gira e envia uma vez', async ({ page }) => {
  const posts: string[] = [];
  await installMockApi(page, makeUserSession(['superadmin']), ({ route, path, method }) => {
    if (method === 'POST' && path === '/api/admin/incidents') { void slow(route, posts); return true; }
    if (path.startsWith('/api/admin/')) { void route.fulfill({ json: [] }); return true; }
    return false;
  });
  await page.goto('/admin/sessoes');
  await page.getByLabel('Tipo de incidente').selectOption('console_failure');
  await page.getByLabel('Descrição do incidente').fill('teste automatizado');
  await clickBusy(page.getByRole('button', { name: /^(Registrar|Registrando)/ }), 'Registrando…');
  await expect.poll(() => posts).toEqual(['POST /api/admin/incidents']);
});

test('marcar repasse como pago: botão gira e envia uma vez', async ({ page }) => {
  const posts: string[] = [];
  const payout = { id: 'p1', owner_username: 'dono', owner_email: 'dono@example.test', amount_cents: 1000, game: 'Astro Bot', reservation_code: 'R1',
    session_ended_at: '2026-12-01T12:00:00Z', destination: null, destination_kind: null, status: 'awaiting_manual', platform_funded: false };
  await installMockApi(page, makeUserSession(['superadmin']), ({ route, path, method }) => {
    if (method === 'POST' && path === '/api/admin/owner-payouts/p1/mark-paid') { void slow(route, posts); return true; }
    if (path === '/api/admin/owner-payouts') { void route.fulfill({ json: [payout] }); return true; }
    if (path.startsWith('/api/admin/')) { void route.fulfill({ json: [] }); return true; }
    return false;
  });
  await page.goto('/admin/repasses');
  await page.getByRole('button', { name: /Ações do repasse de dono/ }).click();
  await page.getByRole('menuitem', { name: 'Marcar como pago' }).click();
  const dialog = page.getByRole('dialog');
  await clickBusy(dialog.getByRole('button', { name: /^(Confirmar pagamento|Confirmando)/ }), 'Confirmando…');
  await expect(dialog).toHaveCount(0);
  expect(posts).toEqual(['POST /api/admin/owner-payouts/p1/mark-paid']);
});
