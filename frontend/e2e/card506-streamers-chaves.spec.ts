import { expect, test, type Page } from '@playwright/test';
import { installMockApi, makeUserSession } from './fixtures/mockApi';
import { assertNotProduction } from './helpers/env';

// Card 506, pacote 8.6: streamer (salvar, novo cupom, pausar, excluir) e confirmação das chaves. Tudo mockado.
test.beforeEach(() => assertNotProduction('card506-streamers-chaves'));

const streamer = { id: 'st1', name: 'Canal', status: 'active', platforms: ['twitch'], commission_bps: 1000, available_cents: 0, receivable_cents: 0,
  held_cents: 0, paid_cents: 0, pix_key_type: null, destination_masked: null, coupon_code: null, has_active_coupon: false, email: '', contact: '', channel_url: '',
  started_on: null, notes: '', owner_user_id: null, email_sent: false, coupons: [], commissions: [], payouts: [], coupons_used: 0, coupons_available: 0 };

// Segura a escrita até o teste liberar, para observar o que fica ocupado.
async function mock(page: Page, status = 200) {
  const writes: string[] = [];
  let release = () => {};
  const held = new Promise<void>((resolve) => { release = resolve; });
  await installMockApi(page, makeUserSession(['admin', 'superadmin']), async ({ route, path, method }) => {
    if (method !== 'GET' && path.startsWith('/api/admin/')) {
      writes.push(`${method} ${path.slice(4)}`);
      await held;
      await route.fulfill({ status, json: status === 200 ? { ...streamer, archived: false } : { error: { code: 'x', message: 'Recusado' } } });
      return true;
    }
    const data: Record<string, unknown> = {
      '/api/admin/streamers': { items: [streamer], total: 1, totals: null },
      '/api/admin/streamers/commissions/review': [],
      '/api/admin/streamers/owner-accounts': [],
      '/api/admin/settings': { values: {}, defaults: {}, critical: [] },
      '/api/admin/settings/payment-account': { account: { nickname: 'Loja', email_masked: 'l***' }, provider: 'mercadopago', environment: 'test', token_configured: true,
        webhook_secret_configured: true, webhook_url: 'https://api.exemplo.test/webhooks/mercadopago', last_webhook: null, payments_live: false },
      '/api/admin/settings/payment-account/pendencies': { pending_payments: 0, open_refunds: 0, items: [] },
    };
    if (!(path in data)) return false;
    await route.fulfill({ json: data[path] });
    return true;
  });
  return { writes, release };
}

async function onlyBusy(page: Page, name: string, label: string) {
  const busy = page.locator('button[aria-busy="true"]');
  await expect(busy).toHaveCount(1);
  await expect(busy).toContainText(name);
  await expect(busy.getByText(label)).toBeAttached();
  await expect(busy.locator('[data-spinner]')).toBeVisible();
}

async function openForm(page: Page) {
  await page.goto('/admin/streamers');
  await page.getByRole('button', { name: 'Ações de Canal' }).click();
  await page.getByRole('menuitem', { name: 'Editar' }).click();
  return page.getByRole('dialog', { name: 'Editar Canal' });
}

for (const [name, label] of [['Salvar', 'Salvando…'], ['Cadastrar novo cupom do streamer', 'Salvando…']] as const) {
  test(`streamer, ${name}: só o botão clicado gira`, async ({ page }) => {
    const { writes, release } = await mock(page);
    const dialog = await openForm(page);
    await dialog.getByRole('button', { name, exact: true }).dblclick();
    await onlyBusy(page, name, label);
    expect(writes).toEqual(['PATCH /admin/streamers/st1']);
    release();
    await expect(page.locator('button[aria-busy="true"]')).toHaveCount(0);
  });
}

test('streamer: erro devolve o botão', async ({ page }) => {
  const { release } = await mock(page, 409);
  const dialog = await openForm(page);
  release();
  const button = dialog.getByRole('button', { name: 'Cadastrar novo cupom do streamer', exact: true });
  await button.click();
  await expect(dialog.getByRole('alert')).toContainText('Não foi possível');
  await expect(button).toBeEnabled();
  await expect(button).not.toHaveAttribute('aria-busy', 'true');
});

test('pausar: a linha mostra o rótulo da própria ação, não o do e-mail', async ({ page }) => {
  const { writes, release } = await mock(page);
  await page.goto('/admin/streamers');
  const menu = page.getByRole('button', { name: 'Ações de Canal' });
  await menu.click();
  await page.getByRole('menuitem', { name: 'Pausar' }).click();
  await expect(menu).toHaveAttribute('aria-busy', 'true');
  await expect(page.getByRole('status', { name: 'Salvando…' })).toBeVisible();
  await expect(page.getByRole('status', { name: 'Enviando e-mail…' })).toHaveCount(0);
  expect(writes).toEqual(['PATCH /admin/streamers/st1']);
  release();
  await expect(menu).not.toHaveAttribute('aria-busy', 'true');
});

test('excluir: a linha fica ocupada até a resposta', async ({ page }) => {
  const { writes, release } = await mock(page);
  await page.goto('/admin/streamers');
  const menu = page.getByRole('button', { name: 'Ações de Canal' });
  await menu.click();
  await page.getByRole('menuitem', { name: 'Excluir' }).click();
  await page.getByLabel('Motivo da exclusão').fill('teste automatizado');
  await page.getByRole('dialog').getByRole('button', { name: 'Excluir', exact: true }).click();
  await expect(page.getByRole('status', { name: 'Excluindo…' })).toBeVisible();
  await expect(menu).toHaveAttribute('aria-busy', 'true');
  expect(writes).toEqual(['DELETE /admin/streamers/st1']);
  release();
  await expect(menu).not.toHaveAttribute('aria-busy', 'true');
});

for (const width of [390, 820, 1440]) {
  test(`confirmar chaves em ${width}px: botão gira e envia uma vez`, async ({ page }) => {
    await page.setViewportSize({ width, height: 900 });
    const { writes, release } = await mock(page);
    await page.goto('/admin/parametros');
    await page.getByRole('button', { name: /^Conta de pagamentos e recebimentos/ }).click();
    const form = page.getByLabel('Formulário de credenciais do Mercado Pago');
    await form.locator('input[id$="-token"]').fill('TEST-token-ficticio');
    await form.getByRole('button', { name: /etapa 2 de 2/ }).click();
    await form.locator('input[id$="-reason"]').fill('teste automatizado');
    for (let i = 1; i <= 6; i++) await form.getByRole('textbox', { name: `Dígito ${i} de 6` }).fill(String(i));
    await form.locator('.mp-confirm-box input[type="checkbox"]').last().check();
    const button = form.getByRole('button', { name: /Confirmar e salvar chaves|Validando e salvando/ });
    await button.dblclick();
    await onlyBusy(page, 'Confirmar e salvar chaves', 'Validando e salvando…');
    expect(writes).toEqual(['PUT /admin/settings/payment-account']);
    expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBeLessThanOrEqual(0);
    release();
    await expect(page.locator('button[aria-busy="true"]')).toHaveCount(0);
  });
}
