import { expect, test, type Page } from '@playwright/test';
import { installMockApi, makeUserSession } from './fixtures/mockApi';
import { assertNotProduction } from './helpers/env';

// Card 506, P3: aviso de demora (~8 s) com Cancelar nas consultas e sem Cancelar no botão. Tudo mockado.
test.beforeEach(() => assertNotProduction('card506-demora'));

async function slowApi(page: Page, held: RegExp) {
  await page.clock.install();
  await installMockApi(page, makeUserSession(['client']), async ({ path }) => {
    if (held.test(path)) return true;   // nunca responde
    return false;
  });
}

const reads = [
  { url: '/jogar/s1', held: /^\/api\/sessions\/s1$/ },
  { url: '/jogos/gta-vi', held: /^\/api\/catalog\/games\/gta-vi$/ },
  { url: '/minhas-filas', held: /^\/api\/me\/queues$/ },
  { url: '/sessoes/historico', held: /^\/api\/me\/sessions-history$/ },
  { url: '/sessoes', held: /^\/api\/me\/reservations$/ },
  { url: '/sessoes/r1', held: /^\/api\/reservations\/r1\/waiting-room$/ },
];

for (const [i, item] of reads.entries()) {
  const width = [390, 820, 1440][i % 3];
  test(`${item.url} em ${width}px: Cancelar volta à tela anterior sem erro`, async ({ page }) => {
    await page.setViewportSize({ width, height: 900 });
    await slowApi(page, item.held);
    await page.goto('/termos');
    await page.goto(item.url);
    // O cartão precisa estar na tela antes de adiantar o relógio.
    await expect(page.locator('[aria-live="polite"] .card')).toBeVisible({ timeout: 30_000 });
    await expect(page.getByRole('button', { name: 'Cancelar', exact: true })).toHaveCount(0);
    await page.clock.runFor(8500);
    await expect(page.getByText('Está demorando mais que o normal.')).toBeVisible();
    expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBeLessThanOrEqual(0);
    await page.getByRole('button', { name: 'Cancelar', exact: true }).click();
    await expect(page).toHaveURL(/\/termos$/);
    await expect(page.locator('.alert.error')).toHaveCount(0);
  });
}

test('aberta direto no endereço: Cancelar leva à página inicial', async ({ page }) => {
  await slowApi(page, /^\/api\/me\/queues$/);
  // Aba nova aberta direto no endereço: não há tela anterior no histórico.
  await page.addInitScript(() => Object.defineProperty(History.prototype, 'length', { get: () => 1 }));
  await page.goto('/minhas-filas');
  await expect(page.locator('[aria-live="polite"] .card')).toBeVisible({ timeout: 30_000 });
  await page.clock.runFor(8500);
  await page.getByRole('button', { name: 'Cancelar', exact: true }).click();
  await expect(page).toHaveURL(/:\d+\/$/);
});

test('botão: depois de ~8 s avisa que está demorando, sem Cancelar', async ({ page }) => {
  await page.clock.install();
  const writes: string[] = [];
  await installMockApi(page, makeUserSession(['superadmin']), async ({ route, path, method }) => {
    if (method !== 'GET' && path.startsWith('/api/admin/')) { writes.push(method); return true; }
    const data: Record<string, unknown> = {
      '/api/admin/consoles': [{ id: 'c1', code: 'PS5-01', name: 'PS5 Sala', platform_code: 'PS5', owner_user_id: null }],
      '/api/admin/consoles/c1/launch-scripts': { console: { id: 'c1', name: 'PS5 Sala', platform_code: 'PS5' }, agent_ready: true, buttons: ['cross'], psn_online_id: 'conta',
        games: [{ game_id: 'g1', title: 'Jogo', slug: 'g1', steps: [], images: {} }] },
      '/api/admin/owner-reviews': [],
      '/api/admin/consoles/c1/launch-test': { state: 'connecting', ok: false, message: 'Reconhecendo o jogo', data: {} },
    };
    if (!(path in data)) return false;
    await route.fulfill({ json: data[path] });
    return true;
  });
  await page.goto('/admin/roteiros');
  await page.getByLabel('Console', { exact: true }).selectOption('c1');
  await page.getByRole('button', { name: 'Reconhecer jogo', exact: true }).click();
  const busy = page.locator('button[aria-busy="true"]');
  await page.clock.runFor(1000);
  await expect(busy.getByText('Reconhecendo…').first()).toBeAttached();
  await page.clock.runFor(8000);
  await expect(busy.getByText('Demorando…')).toBeVisible();
  await expect(busy).toHaveAttribute('title', 'Está demorando mais que o normal.');
  await expect(page.getByRole('button', { name: 'Cancelar', exact: true })).toHaveCount(0);
  expect(writes).toEqual(['POST']);
});

// O aviso de demora não pode mudar o tamanho nem o lugar do botão (rótulo curto é o pior caso).
for (const width of [390, 820, 1440]) {
  test(`botão curto em ${width}px: o aviso de demora não muda largura nem linha`, async ({ page }) => {
    await page.setViewportSize({ width, height: 900 });
    await page.clock.install();
    let calls = 0;
    await installMockApi(page, makeUserSession(['superadmin']), async ({ route, path }) => {
      if (path !== '/api/admin/overview') return false;
      if (calls++ === 0) await route.fulfill({ status: 500, json: { code: 'x', detail: 'Falhou' } });
      return true;   // a partir da segunda consulta, nunca responde
    });
    await page.goto('/admin');
    await expect.poll(() => calls).toBe(1);
    await page.getByLabel('Mês', { exact: true }).selectOption('01');
    const button = page.getByRole('button', { name: /Aplica/ });
    const idle = await button.boundingBox();
    await button.click();
    await expect(button).toHaveAttribute('aria-busy', 'true');
    await page.clock.runFor(1000);
    await expect(button.locator('[data-spinner]')).toBeVisible();
    // Na nova consulta o aviso de erro some e a página sobe: ao clicar vale o tamanho, depois o lugar também.
    const spinning = (await button.boundingBox())!;
    expect([spinning.width, spinning.height, spinning.x]).toEqual([idle!.width, idle!.height, idle!.x]);
    await page.clock.runFor(8000);
    await expect(button.getByText('Demorando…')).toBeVisible();
    expect(await button.boundingBox()).toEqual(spinning);
    // O aviso cabe dentro do próprio botão e não cobre o rótulo.
    const box = (await button.boundingBox())!;
    const note = (await button.getByText('Demorando…').boundingBox())!;
    const label = (await button.getByText('Aplicando…').last().boundingBox())!;
    expect(note.x).toBeGreaterThanOrEqual(box.x);
    expect(note.x + note.width).toBeLessThanOrEqual(box.x + box.width);
    expect(note.y + note.height).toBeLessThanOrEqual(box.y + box.height);
    expect(note.y).toBeGreaterThanOrEqual(label.y + label.height - 3);
  });
}
