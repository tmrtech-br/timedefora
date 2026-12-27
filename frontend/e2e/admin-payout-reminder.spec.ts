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
const banner = (page: Page) => page.locator('aside[aria-label="Lembrete de repasse"]');

test('cabe e tem alvos de 44 px em 390, 844x390, 820 e 1440', async ({ page }) => {
  const state = { level: 'due' as const, calls: 0 };
  await open(page, state);
  for (const [width, height] of [[390, 844], [844, 390], [820, 1180], [1440, 900]]) {
    await page.setViewportSize({ width, height });
    await expect(banner(page)).toContainText('Há repasse(s) a efetuar');
    await expect(banner(page)).toContainText('3 repasses');
    for (const target of await banner(page).locator('a, button').all()) {
      const box = (await target.boundingBox())!;
      expect(box.height).toBeGreaterThanOrEqual(43.5);
      expect(box.x + box.width).toBeLessThanOrEqual(width);
    }
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
    await page.screenshot({ path: `test-results/card585-${width}x${height}.png` });
  }
  await expect(banner(page).getByRole('link', { name: /Repasses a proprietários/ })).toHaveAttribute('href', '/admin/repasses');
  await expect(banner(page).getByRole('link', { name: /Streamers/ })).toHaveAttribute('href', '/admin/streamers');
});

test('dispensar vale para a faixa; na faixa vermelha o aviso volta', async ({ page }) => {
  const state = { level: 'due' as 'due' | 'urgent', calls: 0 };
  await open(page, state);
  await page.getByRole('button', { name: 'Dispensar aviso de repasse' }).click();
  await expect(banner(page)).toHaveCount(0);
  await page.reload();
  await expect.poll(() => state.calls).toBeGreaterThan(1);
  await expect(banner(page)).toHaveCount(0);
  state.level = 'urgent';
  await page.goto('/admin/aprovacoes');
  await expect(banner(page)).toContainText('Repasse próximo do limite');
  await expect(banner(page)).toHaveAttribute('role', 'alert');
});

test('admin sem Financeiro não vê o aviso nem consulta o valor', async ({ page }) => {
  const state = { level: 'urgent' as const, calls: 0 };
  await open(page, state, '/admin/sessoes', session(['admin'], { 'menu:financeiro': false }));
  await expect(page.locator('.admin-grid')).toBeVisible();
  await page.waitForTimeout(1000);
  await expect(banner(page)).toHaveCount(0);
  expect(state.calls).toBe(0);
});
