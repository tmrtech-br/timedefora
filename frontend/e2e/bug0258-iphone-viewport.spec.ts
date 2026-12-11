import { expect, test } from '@playwright/test';
import { controlFontSizes, phoneTests } from './bug0258-phone';

// BUG #258 no Chromium (emulação de celular com toque). O mesmo roteiro roda no WebKit em bug0258-iphone-webkit.spec.ts.
phoneTests('chromium', [
  { name: '375x667', width: 375, height: 667 },
  { name: '390x844 retrato', width: 390, height: 844 },
  { name: '844x390 paisagem', width: 844, height: 390 },
  { name: '430x932', width: 430, height: 932 },
]);

test.describe('BUG-258 desktop mantém a fonte dos campos', () => {
  test.use({ viewport: { width: 1366, height: 768 } });
  test('campos seguem com 14px com mouse', async ({ page }) => {
    await page.route('**/*', (route) => (route.request().method() === 'GET' ? route.continue() : route.abort('blockedbyclient')));
    await page.goto('/entrar', { waitUntil: 'domcontentloaded' });
    await expect(page.getByRole('heading', { level: 1 }).first()).toBeVisible({ timeout: 30_000 });
    const sizes = await controlFontSizes(page);
    expect(sizes.length).toBeGreaterThan(0);
    for (const c of sizes) expect(c.size, `campo ${c.id}`).toBe(14);
  });
});
