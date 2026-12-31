import { expect, test, type Page } from '@playwright/test';
import { installMockApi, makeUserSession } from './fixtures/mockApi';

const payment = { id: 'p1', status: 'approved', method: 'pix', provider: 'simulated', amount_cents: 1500, refunded_cents: 0,
  created_at: '2026-12-20T15:00:00Z', reservation_code: 'LP-ABC123', game_title: 'Astro Bot' };

async function mock(page: Page, { list = [payment], fail = false, simulated = true } = {}) {
  const queries: string[] = [];
  const state = { fail };
  await installMockApi(page, makeUserSession(), async ({ route, path, url }) => {
    if (path === '/api/health') { await route.fulfill({ json: { status: 'ok', database: true, payments_simulated: simulated } }); return true; }
    if (path !== '/api/me/payments') return false;
    queries.push(url.search);
    await route.fulfill(state.fail ? { status: 500, json: { detail: 'Falha' } } : { json: url.search ? [] : list });
    return true;
  });
  await page.goto('/pagamentos');
  return { queries, state };
}

for (const width of [390, 820, 1440]) {
  test(`R32: ${width}px sem valor ou status cortado`, async ({ page }) => {
    await page.setViewportSize({ width, height: 900 });
    await mock(page);
    await expect(page.getByRole('cell', { name: /15,00/ })).toBeInViewport();
    await expect(page.getByRole('cell', { name: /Aprovado/i })).toBeInViewport();
    await expect(page.getByText('simulado', { exact: true })).toBeVisible();
    const region = page.getByRole('region', { name: 'Tabela de pagamentos' });
    expect(await region.evaluate((el) => el.scrollWidth <= el.clientWidth)).toBe(true);
    await page.screenshot({ path: `test-results/card502-pag-${width}.png`, fullPage: true });
  });
}

test('R6: com pagamentos reais ligados não há selo', async ({ page }) => {
  await mock(page, { simulated: false });
  await expect(page.getByRole('cell', { name: /15,00/ })).toBeVisible();
  await expect(page.getByText('simulado', { exact: true })).toHaveCount(0);
});

test('card 659: Stripe de teste leva selo "teste", mesmo com os pagamentos reais ligados', async ({ page }) => {
  await mock(page, { simulated: false, list: [
    { ...payment, provider: 'stripe', provider_environment: 'test' } as typeof payment,
    { ...payment, id: 'p2', provider: 'mercadopago', provider_environment: 'live' } as typeof payment,
  ] });
  await expect(page.getByRole('cell', { name: /15,00/ })).toHaveCount(2);
  await expect(page.getByText('teste', { exact: true })).toHaveCount(1);
  await expect(page.getByText('simulado', { exact: true })).toHaveCount(0);
});

test('R31 e R20: filtro aplica ao mudar e o vazio filtrado limpa', async ({ page }) => {
  const { queries } = await mock(page);
  await page.getByLabel('Status').selectOption('approved');
  await expect(page.getByText('Nenhum pagamento encontrado para esses filtros.')).toBeVisible();
  expect(queries).toContain('?status=approved');
  await page.locator('.empty').getByRole('button', { name: 'Limpar filtros' }).click();
  await expect(page.getByRole('cell', { name: /15,00/ })).toBeVisible();
  await page.getByRole('searchbox').pressSequentially('astro', { delay: 50 });
  await expect.poll(() => queries).toContain('?q=astro');
  expect(queries).not.toContain('?q=a');
});

test('R20: sem pagamentos leva aos jogos', async ({ page }) => {
  await mock(page, { list: [] });
  await expect(page.getByRole('link', { name: 'Ver jogos', exact: true })).toHaveAttribute('href', '/jogos');
});

test('R17: erro fica no lugar da lista e permite tentar de novo', async ({ page }) => {
  const { state } = await mock(page, { fail: true });
  await expect(page.getByText(/Não foi possível carregar os pagamentos/)).toBeVisible();
  state.fail = false;
  await page.getByRole('button', { name: 'Tentar novamente' }).click();
  await expect(page.getByRole('cell', { name: /15,00/ })).toBeVisible();
});
