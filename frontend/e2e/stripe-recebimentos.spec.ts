import { expect, test, type Page } from '@playwright/test';
import { installMockApi } from './fixtures/mockApi';

const user = { authenticated: true, user: { id: 'dono', username: 'dono', roles: ['client', 'owner'], mfa_enabled: false, mfa_verified: false, permission_overrides: {} } };
type State = { enabled: boolean; status: 'pending' | 'restricted' | 'active'; links: number; synced: string[]; codes?: number; sent?: string[] };

async function open(page: Page, state: State, path = '/recebimentos') {
  await installMockApi(page, user, async ({ route, path: api }) => {
    const view = { enabled: state.enabled, status: state.enabled ? state.status : null };
    if (api === '/api/me/stripe-account') { await route.fulfill({ json: view }); return true; }
    if (api === '/api/me/stripe-account/sync') {
      state.synced.push(route.request().url().split('?')[1] ?? '');
      state.status = 'active';
      await route.fulfill({ json: { enabled: true, status: 'active' } });
      return true;
    }
    if (api === '/api/me/stripe-account/code') {
      state.codes = (state.codes ?? 0) + 1;
      await route.fulfill({ json: { message: 'ok' } });
      return true;
    }
    if (api === '/api/me/stripe-account/link') {
      (state.sent ??= []).push(route.request().postDataJSON().code);
      state.links += 1;
      await route.fulfill({ json: { url: '/recebimentos?stripe=aberto' } });
      return true;
    }
    return false;
  });
  await page.goto(path);
}

test('pendente: botão abre o link novo e cabe nos 4 tamanhos', async ({ page }) => {
  const state: State = { enabled: true, status: 'pending', links: 0, synced: [] };
  await open(page, state);
  await expect(page.getByText('Pendente: falta concluir o cadastro')).toBeVisible();
  const button = page.getByRole('button', { name: 'Completar cadastro no Stripe' });
  for (const [width, height] of [[390, 844], [844, 390], [820, 1180], [1440, 900]]) {
    await page.setViewportSize({ width, height });
    await expect(button).toBeVisible();
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
    if (width <= 844) expect((await button.boundingBox())!.height).toBeGreaterThanOrEqual(43.5);
    await page.screenshot({ path: `test-results/card597-cadastro-${width}x${height}.png` });
  }
  await button.click();
  const input = page.getByLabel(/Código enviado ao seu e-mail/);
  await expect(input).toBeVisible();
  expect(state.links).toBe(0);                       // sem código não há link
  await input.fill('12345678');
  await page.setViewportSize({ width: 390, height: 844 });
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
  await page.screenshot({ path: 'test-results/card597-cadastro-codigo.png' });
  await page.getByRole('button', { name: 'Abrir o cadastro no Stripe' }).click();
  await expect(page).toHaveURL(/stripe=aberto$/);
  expect(state.sent).toEqual(['12345678']);
});

test('volta do Stripe relê a conta uma vez; link vencido pede novo código', async ({ page }) => {
  const state: State = { enabled: true, status: 'pending', links: 0, synced: [] };
  await open(page, state, '/recebimentos?retorno=1');
  await expect(page.getByText('Ativo: cadastro concluído')).toBeVisible();
  expect(state.synced).toEqual(['returned=true']);
  await expect(page.getByRole('button', { name: 'Completar cadastro no Stripe' })).toHaveCount(0);
  state.status = 'pending';
  await page.goto('/recebimentos?renovar=1');
  await expect(page.getByText('O link anterior venceu')).toBeVisible();
  expect(state.links).toBe(0);                       // link vencido não gera outro sem novo código
});

test('fora do teste não oferece cadastro', async ({ page }) => {
  await open(page, { enabled: false, status: 'pending', links: 0, synced: [] });
  await expect(page.getByText('Não há cadastro de recebimento pendente')).toBeVisible();
  await expect(page.getByRole('button', { name: 'Completar cadastro no Stripe' })).toHaveCount(0);
});
