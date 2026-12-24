import { expect, test, type Page } from '@playwright/test';
import { assertNotProduction } from './helpers/env';

// Card 522: a espera pela verificação de disponibilidade usa o loading do card 506. Tudo mockado.
test.beforeEach(() => assertNotProduction('card522-loading-manutencao'));

async function mock(page: Page, state: 'off' | 'active' = 'off') {
  let hold = true;
  let release = () => {};
  let pending = new Promise<void>((resolve) => { release = resolve; });
  await page.route('**/api/**', async (route) => {
    const path = new URL(route.request().url()).pathname;
    if (path === '/api/maintenance') {
      if (hold) await pending;
      return route.fulfill({ json: { state, message: 'A locadora volta em breve.' } });
    }
    return route.fulfill({ json: path === '/api/me/session' ? { authenticated: false } : [] });
  });
  return {
    release: () => { hold = false; release(); },
    holdAgain: () => { hold = true; pending = new Promise<void>((resolve) => { release = resolve; }); },
  };
}

const card = (page: Page) => page.locator('.card', { has: page.getByText('Verificando disponibilidade…') });

async function expectLoader(page: Page) {
  await expect(card(page)).toBeVisible();
  await expect(card(page).getByText('Carregando', { exact: true })).toBeVisible();
  await expect(card(page).locator('svg, img').first()).toBeVisible();
  await expect(page.locator('main p[role="status"]')).toHaveCount(0);
}

for (const width of [390, 1440]) {
  test(`primeira carga em ${width}px mostra o loading novo, não o texto solto`, async ({ page }) => {
    await page.setViewportSize({ width, height: 844 });
    const api = await mock(page);
    await page.goto('/jogos');
    await expectLoader(page);
    expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBeLessThanOrEqual(0);
    api.release();
    await expect(card(page)).toHaveCount(0);
  });

  test(`troca de versão em ${width}px: a recarga mostra o loading novo`, async ({ page }) => {
    await page.setViewportSize({ width, height: 844 });
    const api = await mock(page);
    api.release();
    await page.goto('/jogos');
    await expect(page.getByRole('heading', { level: 1 })).toBeVisible();
    api.holdAgain();
    // Arquivo da versão antiga sumiu depois do deploy: o ChunkRecovery recarrega a página.
    await Promise.all([
      page.waitForEvent('load'),
      page.evaluate(() => { setTimeout(() => window.dispatchEvent(new ErrorEvent('error', { message: 'ChunkLoadError: Loading chunk 12 failed' })), 0); }),
    ]);
    await expectLoader(page);
    api.release();
    await expect(card(page)).toHaveCount(0);
  });
}

for (const width of [390, 820, 1440]) {
  test(`home em ${width}px também mostra o loading novo`, async ({ page }) => {
    await page.setViewportSize({ width, height: 900 });
    const api = await mock(page);
    await page.goto('/');
    await expectLoader(page);
    expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBeLessThanOrEqual(0);
    api.release();
    await expect(card(page)).toHaveCount(0);
  });
}

for (const path of ['/jogos', '/']) {
  test(`manutenção detectada em ${path} aparece na hora, sem o loading por cima`, async ({ page }) => {
    const api = await mock(page, 'active');
    await page.goto(path);
    await expect(card(page)).toBeVisible();
    api.release();
    await expect(page.getByRole('heading', { name: 'Sistema em manutenção' })).toBeVisible();
    // Sem repetição: o cartão não pode estar no mesmo quadro em que a manutenção apareceu.
    expect(await card(page).count()).toBe(0);
  });
}

test('resposta rápida não faz o loading piscar', async ({ page }) => {
  const api = await mock(page);
  api.release();
  await page.addInitScript(() => {
    new MutationObserver(() => {
      if (document.body?.innerText.includes('Verificando disponibilidade')) (window as unknown as { flashed: boolean }).flashed = true;
    }).observe(document, { subtree: true, childList: true });
  });
  await page.goto('/jogos');
  await expect(page.getByRole('heading', { level: 1 })).toBeVisible();
  await page.waitForTimeout(600);
  expect(await page.evaluate(() => Boolean((window as unknown as { flashed?: boolean }).flashed))).toBe(false);
});
