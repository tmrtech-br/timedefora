import { expect, test, type Page } from '@playwright/test';
import { installMockApi, makeUserSession } from './fixtures/mockApi';

async function open(page: Page) {
  await installMockApi(page, makeUserSession(), async ({ route, path }) => {
    if (path !== '/api/me/input-bindings') return false;
    await route.fulfill({ json: { keys: null, mouse_look: true, mouse_sensitivity: 1, show_stream_stats: false } });
    return true;
  });
  await page.goto('/controles');
  await expect(page.getByRole('button', { name: 'Salvar controles' })).toBeVisible();
}

for (const [width, height] of [[390, 844], [820, 1180], [1440, 1000]] as const) {
  test(`${width}px: R12, R13, R28, R29`, async ({ page }) => {
    await page.setViewportSize({ width, height });
    await open(page);
    await expect(page.getByText('Vale para teclado e mouse no computador.')).toBeVisible();
    if (width === 390) {
      for (const name of ['Botões', 'Direcional', 'Mouse (câmera)']) await page.getByRole('button', { name, exact: true }).click();
    }

    await page.getByRole('button', { name: /^Xis:/ }).click();
    const cancel = page.getByRole('button', { name: 'Cancelar' });
    await expect(cancel).toBeInViewport();
    expect((await cancel.boundingBox())!.height).toBeGreaterThanOrEqual(44);
    await page.keyboard.press('KeyT');
    await expect(page.getByRole('button', { name: /^Xis: T/ })).toBeVisible();

    await page.getByRole('combobox', { name: 'Curva de resposta do mouse' }).selectOption('precisao');
    await expect(page.getByText('Guardado neste navegador.')).toBeVisible();
    await expect(page.getByText(/^0,\d\d$/)).toBeVisible();

    expect(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth)).toBe(true);
    await page.screenshot({ path: `test-results/card502-controles-${width}.png`, fullPage: true });

    // Com mudança pendente, o link do cabeçalho pergunta antes de sair.
    await page.locator('header').getByRole('link', { name: /página inicial/ }).click();
    const dialog = page.getByRole('dialog', { name: 'Sair sem salvar?' });
    await expect(dialog).toBeVisible();
    await dialog.getByRole('button', { name: 'Voltar' }).click();
    await expect(page).toHaveURL(/\/controles$/);
    await page.locator('header').getByRole('link', { name: /página inicial/ }).click();
    await dialog.getByRole('button', { name: 'Sair sem salvar' }).click();
    await expect(page).toHaveURL(/\/$/);
  });
}

test('R12: recarregar com mudança pendente dispara o aviso do navegador; R14: padrão pede confirmação', async ({ page }) => {
  await open(page);
  await page.getByRole('button', { name: /^Xis:/ }).click();
  await page.keyboard.press('KeyT');
  const warned = page.waitForEvent('dialog');
  const reload = page.evaluate(() => window.location.reload());
  const native = await warned;
  expect(native.type()).toBe('beforeunload');
  await native.dismiss();
  await reload;
  await expect(page.getByRole('button', { name: /^Xis: T/ })).toBeVisible();
});
