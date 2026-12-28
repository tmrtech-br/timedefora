import { expect, test, type Route } from '@playwright/test';
import { installMockApi, makeUserSession } from './fixtures/mockApi';
import { assertNotProduction } from './helpers/env';

// Card 574: botão "Baixar diagnóstico" só para superadmin. Tudo mockado.
test.beforeEach(() => assertNotProduction('card574-diagnostico'));

// As outras partes da tela não são o assunto: 404 em vez da lista vazia padrão, que não tem o formato delas.
async function others(route: Route, path: string) {
  if (path === '/api/maintenance') { await route.fulfill({ json: { state: 'off', active: false } }); return true; }
  if (!path.startsWith('/api/admin/')) return false;
  await route.fulfill({ status: 404, json: { detail: 'fora deste teste' } });
  return true;
}

for (const width of [390, 1440]) {
  test(`superadmin baixa o arquivo do período escolhido (${width}px)`, async ({ page }) => {
    await page.setViewportSize({ width, height: 844 });
    let asked = '';
    await installMockApi(page, makeUserSession(['superadmin']), async ({ route, path }) => {
      if (path === '/api/admin/diagnostics/download') {
        asked = route.request().method() + ' ' + new URL(route.request().url()).search;
        await route.fulfill({ json: { filename: 'timedefora-diagnostico-teste.txt', content: 'linha de teste' } });
        return true;
      }
      return others(route, path);
    });
    await page.goto('/admin/sistema');
    await page.getByLabel('Período').selectOption('6');
    const download = page.waitForEvent('download');
    await page.getByRole('button', { name: 'Baixar diagnóstico' }).click();
    expect((await download).suggestedFilename()).toBe('timedefora-diagnostico-teste.txt');
    expect(asked).toBe('POST ?hours=6');
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
    if (process.env.SHOT_DIR) await page.screenshot({ path: `${process.env.SHOT_DIR}/card-574-${width}.png`, fullPage: true });
  });
}

test('administrador não vê o botão', async ({ page }) => {
  await installMockApi(page, makeUserSession(['admin']), ({ route, path }) => others(route, path));
  await page.goto('/admin/sistema');
  await expect(page.getByRole('link', { name: 'timedefora — página inicial' })).toBeVisible();
  await page.waitForLoadState('networkidle');
  await expect(page.getByRole('button', { name: 'Baixar diagnóstico' })).toHaveCount(0);
});
