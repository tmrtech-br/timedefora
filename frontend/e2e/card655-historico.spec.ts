import { expect, test } from '@playwright/test';

// Card 655: histórico público com API simulada.
for (const width of [390, 1440]) {
  test(`histórico dos termos e texto antigo (${width}px)`, async ({ page }, testInfo) => {
    await page.setViewportSize({ width, height: 900 });
    await page.route('**/api/**', (route) => {
      const path = new URL(route.request().url()).pathname;
      const reply = (json: unknown) => route.fulfill({ json });
      if (path === '/api/me/session') return reply({ authenticated: false });
      if (path === '/api/maintenance') return reply({ state: 'off' });
      if (path === '/api/policies/terms/versions') return reply([
        { version: '1.6', title: 'Termos', valid_from: '2027-02-10T12:00:00Z', valid_until: null, is_current: true, changes: ['Aviso de 30 dias.'] },
        { version: '1.4', title: 'Termos', valid_from: '2027-01-02T12:00:00Z', valid_until: '2027-02-10T12:00:00Z', is_current: false, changes: [] },
      ]);
      if (path === '/api/policies/terms/versions/1.4') return reply({ version: '1.4', title: 'Termos de Uso', body: '## Objeto\nTexto antigo.',
        valid_from: '2027-01-02T12:00:00Z', valid_until: '2027-02-10T12:00:00Z', is_current: false });
      return reply([]);
    });
    await page.goto('/historico-termos');
    await expect(page.getByText('Vale hoje')).toBeVisible();
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1)).toBe(true);
    await page.screenshot({ path: testInfo.outputPath(`historico-${width}.png`), fullPage: true });
    await page.getByRole('link', { name: 'Ver o texto desta versão' }).last().click();
    await expect(page.getByText('Versão antiga: não vale mais.')).toBeVisible();
    await expect(page.getByText('Texto antigo.')).toBeVisible();
    await page.screenshot({ path: testInfo.outputPath(`antiga-${width}.png`), fullPage: true });
  });
}

test('servidor sem o histórico mostra aviso, não erro', async ({ page }) => {
  await page.route('**/api/**', (route) => {
    const path = new URL(route.request().url()).pathname;
    if (path.endsWith('/versions')) return route.fulfill({ status: 404, json: { detail: 'Not Found' } });
    return route.fulfill({ json: path === '/api/me/session' ? { authenticated: false } : path === '/api/maintenance' ? { state: 'off' } : [] });
  });
  await page.goto('/historico-termos');
  await expect(page.getByText('O histórico ainda não está disponível.')).toBeVisible();
});
