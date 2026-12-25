import { expect, test, type Page } from '@playwright/test';
import { installMockApi, makeUserSession } from './fixtures/mockApi';
import { assertNotProduction } from './helpers/env';

// Card 506, pacote F1: chave "Liberado", status do canal, status do chamado e liberar conexões do banco. Tudo mockado.
test.beforeEach(() => assertNotProduction('card506-admin-chaves'));

const WIDTHS = [390, 820, 1440];
const reads: Record<string, unknown> = {
  '/api/admin/agents': [{ id: 'ag-1', name: 'Agente 1', host_name: 'pc', status: 'online', is_simulated: false, available_to_owners: false }],
  '/api/admin/channels': [{ id: 'ch-1', provider: 'twitch', channel_name: 'canal', status: 'offline', issues: [], shown_on: ['home'] }],
  '/api/admin/support/tickets': [{ id: 't-1', subject: 'Ajuda', username: 'jogador', category: 'other', priority: 'normal', status: 'open', updated_at: '2026-12-01T10:00:00Z' }],
  '/api/admin/support/tickets/t-1': { id: 't-1', subject: 'Ajuda', category: 'other', priority: 'normal', status: 'open', messages: [], attachments: [],
    created_at: '2026-12-01T10:00:00Z', updated_at: '2026-12-01T10:00:00Z' },
  '/api/support/tickets/t-1': { id: 't-1', subject: 'Ajuda', category: 'other', priority: 'normal', status: 'open', messages: [], attachments: [],
    created_at: '2026-12-01T10:00:00Z', updated_at: '2026-12-01T10:00:00Z' },
  '/api/admin/db/connections': { limite_pooler: 15, em_uso: 3, maximo_desta_api: 10, por_estado: [], ociosas_antigas: 0, pools: [], diagnostico: [], minutos_padrao: 10 },
};

async function mock(page: Page, fail = false) {
  const writes: string[] = [];
  await installMockApi(page, makeUserSession(['superadmin']), async ({ route, path, method }) => {
    if (method !== 'GET') {
      writes.push(`${method} ${path} ${route.request().postData() ?? ''}`);
      await new Promise((resolve) => setTimeout(resolve, 2500));
      await route.fulfill(fail ? { status: 409, json: { code: 'x', detail: 'Não deu certo' } } : { json: { ok: true, encerradas: 0, minutos: 10 } });
      return true;
    }
    if (!(path in reads)) return false;
    await route.fulfill({ json: reads[path] });
    return true;
  });
  return writes;
}

const noSideScroll = async (page: Page) =>
  expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBeLessThanOrEqual(0);

const controls = [
  { name: 'chave Liberado', url: '/admin/agentes', find: (page: Page) => page.getByRole('switch', { name: /^Liberado/ }),
    change: (page: Page) => page.getByRole('switch', { name: /^Liberado/ }).click(), write: 'PATCH /api/admin/agents/ag-1 {"available_to_owners":true}' },
  { name: 'status do canal', url: '/admin/transmissoes', find: (page: Page) => page.locator('table select'),
    change: (page: Page) => page.locator('table select').selectOption('live'), write: 'PATCH /api/admin/channels/ch-1 {"status":"live"}' },
  { name: 'status do chamado na lista', url: '/admin/suporte', find: (page: Page) => page.getByRole('combobox', { name: 'Status do chamado Ajuda' }),
    change: (page: Page) => page.getByRole('combobox', { name: 'Status do chamado Ajuda' }).selectOption('resolved'), write: 'PATCH /api/admin/support/tickets/t-1 {"status":"resolved"}' },
  { name: 'status dentro do chamado', url: '/admin/suporte/t-1', find: (page: Page) => page.getByRole('combobox', { name: 'Status do chamado Ajuda' }),
    change: (page: Page) => page.getByRole('combobox', { name: 'Status do chamado Ajuda' }).selectOption('resolved'), write: 'PATCH /api/admin/support/tickets/t-1 {"status":"resolved"}' },
];

for (const item of controls) {
  for (const width of WIDTHS) {
    test(`${item.name} em ${width}px: gira, trava e envia uma vez`, async ({ page }) => {
      await page.setViewportSize({ width, height: 844 });
      const writes = await mock(page);
      await page.goto(item.url);
      await item.change(page);
      await page.waitForTimeout(1200);
      await expect(page.locator('[data-spinner]')).toHaveCount(1);
      await expect(item.find(page)).toBeDisabled();
      await item.find(page).click({ force: true });
      await noSideScroll(page);
      await expect(page.locator('[data-spinner]')).toHaveCount(0, { timeout: 10_000 });
      await expect(item.find(page)).toBeEnabled();
      expect(writes).toEqual([item.write]);
    });
  }
  test(`${item.name} com erro: libera o controle`, async ({ page }) => {
    await mock(page, true);
    await page.goto(item.url);
    await item.change(page);
    await expect(page.getByText('Não deu certo')).toBeVisible();
    await expect(item.find(page)).toBeEnabled();
    await expect(page.locator('[data-spinner]')).toHaveCount(0);
  });
}

for (const width of WIDTHS) {
  test(`liberar conexões em ${width}px: botão gira e envia uma vez`, async ({ page }) => {
    await page.setViewportSize({ width, height: 844 });
    const writes = await mock(page);
    await page.goto('/admin/sistema');
    const release = page.getByRole('button', { name: /^(Liberar conexões ociosas|Liberando)/ });
    await release.click();
    await page.getByRole('dialog').getByRole('button', { name: 'Liberar', exact: true }).dblclick();
    await page.waitForTimeout(1200);
    await expect(release).toHaveAttribute('aria-busy', 'true');
    await expect(release).toBeDisabled();
    await expect(release.locator('[data-spinner]')).toBeVisible();
    await noSideScroll(page);
    await expect(release).not.toHaveAttribute('aria-busy', 'true', { timeout: 10_000 });
    await expect(release).toBeEnabled();
    expect(writes).toHaveLength(1);
  });
}

test('liberar conexões com erro: botão volta', async ({ page }) => {
  await mock(page, true);
  await page.goto('/admin/sistema');
  await page.getByRole('button', { name: 'Liberar conexões ociosas' }).click();
  await page.getByRole('dialog').getByRole('button', { name: 'Liberar', exact: true }).click();
  await expect(page.getByText('Não deu certo')).toBeVisible();
  await expect(page.getByRole('button', { name: 'Liberar conexões ociosas' })).toBeEnabled();
});
