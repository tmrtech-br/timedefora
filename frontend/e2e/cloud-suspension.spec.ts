import { expect, test, type Page } from '@playwright/test';

async function setup(page: Page, role = 'superadmin', active = true, unavailable = false) {
  const releases: unknown[] = [];
  let queries = 0;
  await page.route('**/api/**', async (route) => {
    const path = new URL(route.request().url()).pathname;
    if (path === '/api/maintenance') return route.fulfill({ json: { state: 'off' } });
    if (path === '/api/me/session') return route.fulfill({ json: { authenticated: true, user: {
      id: 'staff', username: 'Equipe', full_name: 'Equipe', email_verified: true,
      roles: [role], admin_mfa_required: false, permission_overrides: {},
    } } });
    if (path === '/api/admin/consoles') return route.fulfill({ json: [{
      id: 'console', name: 'PS5 Teste', code: 'PS5-01', platform_code: 'PS5', status: 'online',
      connection: { method: 'remote_play_native' },
    }] });
    if (path.endsWith('/cloud-suspension/release')) {
      releases.push(route.request().postDataJSON());
      active = false;
      return route.fulfill({ json: { ok: true } });
    }
    if (path.endsWith('/cloud-suspension')) {
      queries++;
      if (unavailable) return route.fulfill({ status: 502, json: { detail: 'Agente indisponível' } });
      return route.fulfill({ json: { active, blocked_until: active ? '2100-01-01T15:00:00Z' : null } });
    }
    return route.fulfill({ json: [] });
  });
  await page.goto('/admin/consoles');
  await expect(page.getByText('PS5 Teste', { exact: true })).toBeVisible();
  return { releases, queries: () => queries };
}

test('superadmin confirma após conferir console e informar motivo', async ({ page }) => {
  const state = await setup(page);
  await expect(page.getByText(/suspensa até/)).toContainText('12:00:00');
  await expect(page.getByRole('row').filter({ hasText: 'PS5 Teste' }).getByRole('button', { name: /^Ações/ })).toHaveCount(1);
  await page.getByRole('button', { name: 'Ações de PS5 Teste' }).click();
  await page.getByRole('menuitem', { name: 'Liberar suspensão', exact: true }).click();
  await expect(page.getByText(/Confira o console antes/)).toBeVisible();
  const screenshot = test.info().outputPath('confirmacao-suspensao.png');
  await page.screenshot({ path: screenshot });
  await test.info().attach('confirmacao-suspensao', { path: screenshot, contentType: 'image/png' });
  const confirm = page.getByRole('button', { name: 'Confirmar liberação da suspensão' });
  await expect(confirm).toBeDisabled();
  await page.getByLabel('Motivo da liberação da suspensão').fill('curto');
  await expect(confirm).toBeDisabled();
  await page.getByLabel('Motivo da liberação da suspensão').fill('Conferi o console antes de liberar');
  await confirm.click();
  await page.getByRole('button', { name: 'Ações de PS5 Teste' }).click();
  await expect(page.getByRole('menuitem', { name: 'Liberar suspensão', exact: true })).toHaveCount(0);
  expect(state.releases).toEqual([{ reason: 'Conferi o console antes de liberar' }]);
});

for (const role of ['admin', 'operator']) {
  test(`${role} não consulta nem vê liberação de suspensão`, async ({ page }) => {
    const state = await setup(page, role);
    await page.getByRole('button', { name: 'Ações de PS5 Teste' }).click();
  await expect(page.getByRole('menuitem', { name: 'Liberar suspensão', exact: true })).toHaveCount(0);
    expect(state.queries()).toBe(0);
  });
}

test('sem suspensão ativa não mostra botão', async ({ page }) => {
  const state = await setup(page, 'superadmin', false);
  await expect.poll(state.queries).toBeGreaterThan(0);
  await page.getByRole('button', { name: 'Ações de PS5 Teste' }).click();
  await expect(page.getByRole('menuitem', { name: 'Liberar suspensão', exact: true })).toHaveCount(0);
});

test('agente indisponível exibe erro sem permitir liberação', async ({ page }) => {
  await setup(page, 'superadmin', true, true);
  await expect(page.getByText('Suspensão cloud: Agente indisponível')).toBeVisible();
  await page.getByRole('button', { name: 'Ações de PS5 Teste' }).click();
  await expect(page.getByRole('menuitem', { name: 'Liberar suspensão', exact: true })).toHaveCount(0);
});
