import { expect, test } from '@playwright/test';
import { installMockApi, makeUserSession } from './fixtures/mockApi';

const SIZES = [[390, 844], [820, 1180], [1440, 900]] as const;
const stats = { minutes_played: 615, sessions: 14, total_spent_cents: 12350, favorites: 3,
  top_games: [{ title: 'Jogo QA', minutes: 300 }, { title: 'Outro jogo', minutes: 200 }, { title: 'Terceiro jogo', minutes: 115 }] };

for (const [width, height] of SIZES) {
  test(`${width}px: perfil com campos próximos e cartões alinhados`, async ({ page }, testInfo) => {
    await page.setViewportSize({ width, height });
    await installMockApi(page, makeUserSession(), async ({ route, path }) => {
      if (path === '/api/me/stats') { await route.fulfill({ json: stats }); return true; }
      if (path === '/api/me/linked-accounts') { await route.fulfill({ json: [] }); return true; }
      return false;
    });
    await page.goto('/perfil');
    const heading = page.getByRole('heading', { name: 'Dados pessoais' });
    await expect(heading).toBeVisible();
    await expect(page.getByText('Tempo jogado')).toBeVisible();
    await page.evaluate(() => document.fonts.ready);
    const personal = heading.locator('..');
    const name = (await personal.locator('.field').nth(0).boundingBox())!;
    const user = (await personal.locator('.field').nth(1).boundingBox())!;
    const save = (await personal.getByRole('button', { name: 'Salvar' }).boundingBox())!;
    expect(user.y - (name.y + name.height)).toBeLessThanOrEqual(12);
    expect(save.y - (user.y + user.height)).toBeLessThanOrEqual(12);
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth)).toBe(true);
    await page.screenshot({ path: testInfo.outputPath(`perfil-${width}.png`), fullPage: true });
  });
}
