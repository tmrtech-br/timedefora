import { expect, test, type Page } from '@playwright/test';
import { installMockApi } from './fixtures/mockApi';

const session = (roles: string[], overrides: Record<string, boolean> = {}) => ({ authenticated: true, user: {
  id: 'admin', username: 'admin', roles, mfa_enabled: true, mfa_verified: true, permission_overrides: overrides,
} });
const summary = (level: 'due' | 'urgent' | null) => ({
  level,
  owners: { count: level ? 2 : 0, cents: level ? 1234567 : 0 },
  streamers: { count: level ? 1 : 0, cents: level ? 100 : 0 },
});

async function open(page: Page, state: { level: 'due' | 'urgent' | null; calls: number }, path = '/admin/sessoes', user = session(['superadmin'])) {
  await installMockApi(page, user, async ({ route, path: api }) => {
    if (api === '/api/admin/owner-reviews/agent-pending') {
      await route.fulfill({ json: { consoles: [], released_agents: 0 } });
      return true;
    }
    if (api !== '/api/admin/payout-reminder') return false;
    state.calls += 1;
    await route.fulfill({ json: summary(state.level) });
    return true;
  });
  await page.goto(path);
}
const popup = (page: Page) => page.locator('dialog[aria-label="Há repasse(s) a efetuar"], dialog[aria-label="Repasse próximo do limite"]');

test('abre como popup modal em qualquer tela do painel, com foco e links', async ({ page }) => {
  const state = { level: 'due' as const, calls: 0 };
  for (const path of ['/admin', '/admin/agora', '/admin/sessoes']) {
    await open(page, state, path);
    await expect(popup(page)).toBeVisible();
    expect(await popup(page).evaluate((node) => node.matches(':modal'))).toBe(true);
    await expect(popup(page).getByRole('button', { name: 'Fechar' })).toBeFocused();
  }
  await expect(popup(page)).toContainText('3 repasses');
  await expect(popup(page).getByRole('link', { name: /Repasses a proprietários \(2 · R\$\s12\.345,67\)/ })).toHaveAttribute('href', '/admin/repasses');
  await expect(popup(page).getByRole('link', { name: /Streamers \(1 · R\$\s1,00\)/ })).toHaveAttribute('href', '/admin/streamers');
  // Tocar num link leva à tela e o popup não fica por cima dela.
  await popup(page).getByRole('link', { name: /Streamers/ }).click();
  await expect(page).toHaveURL(/\/admin\/streamers$/);
  await expect(popup(page)).toHaveCount(0);
});

test('cabe e tem alvos de 44 px em 390, 844x390, 820 e 1440', async ({ page }) => {
  const state = { level: 'due' as const, calls: 0 };
  await open(page, state);
  for (const [width, height] of [[390, 844], [844, 390], [820, 1180], [1440, 900]]) {
    await page.setViewportSize({ width, height });
    await expect(popup(page)).toContainText('Há repasse(s) a efetuar');
    for (const target of await popup(page).locator('a, button').all()) {
      const box = (await target.boundingBox())!;
      expect(box.height).toBeGreaterThanOrEqual(43.5);
      expect(box.x).toBeGreaterThanOrEqual(0);
      expect(box.x + box.width).toBeLessThanOrEqual(width);
      expect(box.y + box.height).toBeLessThanOrEqual(height);
    }
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
    await page.screenshot({ path: `test-results/card585-${width}x${height}.png` });
  }
});

test('dispensar (Fechar ou Esc) vale para a faixa; na vermelha volta; o painel segue usável', async ({ page }) => {
  const state = { level: 'due' as 'due' | 'urgent', calls: 0 };
  await open(page, state);
  await popup(page).getByRole('button', { name: 'Fechar' }).click();
  await expect(popup(page)).toHaveCount(0);
  expect(await page.evaluate(() => getComputedStyle(document.documentElement).overflow)).not.toBe('hidden');
  await page.reload();
  await expect.poll(() => state.calls).toBeGreaterThan(1);
  await expect(popup(page)).toHaveCount(0);
  state.level = 'urgent';
  await page.goto('/admin/aprovacoes');
  await expect(popup(page)).toContainText('Repasse próximo do limite');
  await page.keyboard.press('Escape');
  await expect(popup(page)).toHaveCount(0);
  await page.reload();
  await expect(page.locator('.admin-grid')).toBeVisible();
  await page.waitForTimeout(1000);
  await expect(popup(page)).toHaveCount(0);
});

for (const [name, user] of [
  ['admin sem Financeiro', session(['admin'], { 'menu:financeiro': false })],
  ['operador', session(['operator'])],
] as const) {
  test(`${name} não vê o popup nem consulta o valor`, async ({ page }) => {
    const state = { level: 'urgent' as const, calls: 0 };
    await open(page, state, '/admin/sessoes', user);
    await expect(page.locator('.admin-grid')).toBeVisible();
    await page.waitForTimeout(1000);
    await expect(popup(page)).toHaveCount(0);
    expect(state.calls).toBe(0);
  });
}

test('sem repasse pagável não há popup', async ({ page }) => {
  const state = { level: null, calls: 0 };
  await open(page, state);
  await expect.poll(() => state.calls).toBeGreaterThan(0);
  await expect(popup(page)).toHaveCount(0);
});
