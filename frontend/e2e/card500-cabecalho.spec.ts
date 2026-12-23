import { expect, test, type Page } from '@playwright/test';

async function mock(page: Page, simulated: boolean) {
  const reply = (body: unknown) => ({ contentType: 'application/json', body: JSON.stringify(body) });
  await page.route('**/api/**', (route) => route.fulfill(reply({})));
  await page.route('**/api/maintenance', (route) => route.fulfill(reply({ state: 'off' })));
  await page.route('**/api/me/session', (route) => route.fulfill(reply({ authenticated: false, user: null })));
  await page.route('**/api/health', (route) => route.fulfill(reply({ status: 'ok', database: true, payments_simulated: simulated })));
}

for (const width of [320, 390, 820]) {
  test(`${width}px: Cadastrar no cabeçalho, sem rolagem lateral`, async ({ page }) => {
    await page.setViewportSize({ width, height: 800 });
    await mock(page, true);
    await page.goto('/como-funciona');
    await expect(page.locator('header').getByRole('link', { name: 'Cadastrar' })).toBeVisible();
    await expect(page.locator('header').getByRole('link', { name: 'Entrar' })).toBeVisible();
    await expect(page.getByText('Pagamentos em modo de teste: nenhuma cobrança real.')).toBeInViewport();
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth)).toBe(true);
  });
}

test('com pagamentos reais ligados não há aviso de teste', async ({ page }) => {
  await mock(page, false);
  const health = page.waitForResponse('**/api/health');
  await page.goto('/como-funciona');
  await health;
  await expect(page.locator('footer')).toBeVisible();
  await expect(page.getByText(/modo de teste/)).toHaveCount(0);
});

for (const [name, stored, simulated] of [
  ['quem já viu o modo de teste', '1', true],
  ['pagamentos reais, visitante conhecido', '0', false],
  ['pagamentos reais, primeira visita', null, false],
] as const) {
  test(`o título não sai do lugar quando a resposta chega: ${name}`, async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 800 });
    await mock(page, simulated);
    if (stored) await page.addInitScript((value) => window.localStorage.setItem('tdf-test-mode', value), stored);
    const health = Promise.withResolvers<void>();
    await page.route('**/api/health', async (route) => {
      await health.promise;
      await route.fulfill({ json: { status: 'ok', database: true, payments_simulated: simulated } });
    });
    await page.goto('/como-funciona');
    const title = page.getByRole('heading', { level: 1 });
    await expect(title).toBeVisible();
    await page.evaluate(() => document.fonts.ready);
    const before = (await title.boundingBox())!.y;
    await expect(page.getByText(/modo de teste/)).toBeHidden();
    const answered = page.waitForResponse('**/api/health');
    health.resolve();
    await answered;
    await expect(page.getByText(/modo de teste/)).toHaveCount(simulated ? 1 : 0);
    if (simulated) await expect(page.getByText(/modo de teste/)).toBeVisible();
    expect((await title.boundingBox())!.y).toBe(before);
  });
}
