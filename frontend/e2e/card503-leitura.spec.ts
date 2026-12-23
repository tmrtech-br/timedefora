import { expect, test, type Page } from '@playwright/test';
import { installMockApi, makeUserSession } from './fixtures/mockApi';

// Card 503, pacote 2 (A24, A26, A28): só API simulada, sem backend.
const overview = (period: string, view: string) => ({
  period, view, kpis: { revenue_month: 0, consoles_total: 1, consoles_available: 1 }, utilization_month: [], top_games_month: [], alerts: [],
  daily: [{ day: `${period}-01`, revenue_cents: 1000, reservations: 1, minutes: 30 }], previous_revenue_month: 0,
});

async function open(page: Page) {
  await installMockApi(page, makeUserSession(['superadmin']), ({ route, path, url }) => {
    const body = path === '/api/admin/overview' ? overview(url.searchParams.get('month')!, url.searchParams.get('view')!)
      : path === '/api/admin/owner-reviews' ? [{ id: 'r1', status: 'submitted' }] : undefined;
    if (body === undefined) return false;
    route.fulfill({ json: body });
    return true;
  });
  await page.goto('/admin');
  await expect(page.getByRole('heading', { name: 'Evolução diária' })).toBeVisible();
}

test('A24 e A28: no celular o seletor fica abaixo do título e os botões têm 44 px', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await open(page);
  const title = (await page.getByRole('heading', { name: 'Evolução diária' }).boundingBox())!;
  const segment = page.getByRole('group', { name: 'Métrica do gráfico' });
  expect((await segment.boundingBox())!.y).toBeGreaterThan(title.y + title.height);
  expect((await segment.getByRole('button', { name: 'Receita' }).boundingBox())!.height).toBeGreaterThanOrEqual(44);
  await page.getByRole('button', { name: /^Menu:/ }).click();
  expect((await page.getByRole('navigation', { name: 'Seções do painel' }).getByRole('link', { name: 'Visão geral' }).boundingBox())!.height).toBeGreaterThanOrEqual(44);
});

test('A26: contador do menu com contraste de pelo menos 4,5:1', async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await open(page);
  const badge = page.getByRole('button', { name: /Consoles \(1 console/ }).locator('span').last();
  const ratio = await badge.evaluate((el) => {
    const lum = (css: string) => css.match(/\d+/g)!.slice(0, 3).map(Number)
      .map((c) => (c / 255 <= .04045 ? c / 255 / 12.92 : ((c / 255 + .055) / 1.055) ** 2.4))
      .reduce((sum, c, i) => sum + c * [.2126, .7152, .0722][i], 0);
    const style = getComputedStyle(el);
    const [a, b] = [lum(style.color), lum(style.backgroundColor)].sort((x, y) => y - x);
    return (a + .05) / (b + .05);
  });
  expect(ratio).toBeGreaterThanOrEqual(4.5);
});
