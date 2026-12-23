import { expect, test } from '@playwright/test';
import { installMockApi } from './fixtures/mockApi';

for (const width of [390, 820, 1440]) {
  test(`${width}px: preço, prazo e sem texto justificado`, async ({ page }) => {
    await page.setViewportSize({ width, height: 900 });
    await installMockApi(page, { authenticated: false, user: null });
    await page.goto('/como-funciona');
    await expect(page.getByText('A partir de R$ 1,00/min')).toBeVisible();
    await expect(page.getByText(/pelo menos 120 minutos/)).toBeVisible();
    await expect(page.getByRole('link', { name: 'Ver jogos e preços' })).toHaveAttribute('href', '/jogos');
    const bad = await page.locator('main').evaluate((main) => [...main.querySelectorAll('*')].filter((el) => {
      const style = getComputedStyle(el);
      return style.textAlign === 'justify' || (el.textContent?.trim() && parseFloat(style.fontSize) < 12);
    }).map((el) => el.outerHTML.slice(0, 80)));
    expect(bad).toEqual([]);
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth)).toBe(true);
    if (width === 390) expect((await page.getByRole('link', { name: 'Ver jogos e preços' }).boundingBox())!.height).toBeGreaterThanOrEqual(44);
    await page.screenshot({ path: `test-results/card502-como-${width}.png`, fullPage: true });
  });
}
