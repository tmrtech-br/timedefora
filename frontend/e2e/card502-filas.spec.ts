import { expect, test, type Page } from '@playwright/test';
import { installMockApi, makeUserSession } from './fixtures/mockApi';

const now = new Date();
const at = (minutes: number) => new Date(now.getTime() + minutes * 60_000).toISOString();
const entry = (id: string, title: string, status: string, start: number) => ({
  id, code: `LP-${id}`, status: 'confirmed', mode: 'queue', minutes: 30, starts_at: at(start), ends_at: at(start + 30), server_time: at(0),
  game: { title, slug: id, cover_url: null }, console_name: 'PS5 da Casa', console_id: id, session: null,
  queue: { position: status === 'playing' ? 1 : 2, status },
  public_queue: [{ position: 2, status, username: 'usuario_qa', minutes: 30, estimated_start_at: at(start), estimated_end_at: at(start + 30), is_me: true }],
});
const list = [
  entry('a', 'The Legend of Heroes: Trails through Daybreak II Deluxe Edition', 'playing', -5),
  entry('b', 'Astro Bot', 'waiting', 40),
  entry('c', 'Bloodborne', 'waiting', 3 * 24 * 60),
];

async function mock(page: Page, fail = false) {
  const state = { fail };
  await installMockApi(page, makeUserSession(), async ({ route, path }) => {
    if (path !== '/api/me/queues') return false;
    await route.fulfill(state.fail ? { status: 500, json: { detail: 'Falha' } } : { json: list });
    return true;
  });
  await page.goto('/minhas-filas');
  return state;
}

for (const width of [390, 820, 1440]) {
  test(`${width}px: R22, R23, R34, R35`, async ({ page }) => {
    await page.setViewportSize({ width, height: 900 });
    await mock(page);
    await expect(page.getByRole('link', { name: 'Voltar ao jogo' })).toHaveCount(1);
    await expect(page.getByRole('link', { name: 'Sala de espera' })).toHaveCount(2);
    await expect(page.getByText(/^Sua vez por volta de \d\d:\d\d · em cerca de 40 min$|^Sua vez por volta de \d\d\/\d\d \d\d:\d\d · em cerca de 40 min$/)).toBeVisible();
    // Nenhum cartão pode cortar o próprio conteúdo na altura.
    expect(await page.locator('li.card').evaluateAll((cards) => cards.every((card) => card.scrollHeight <= card.clientHeight + 1))).toBe(true);
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth)).toBe(true);
    await page.screenshot({ path: `test-results/card502-filas-${width}.png`, fullPage: true });

    await page.getByRole('button', { name: 'Ver fila do console' }).nth(2).click();
    const dialog = page.getByRole('dialog');
    await expect(dialog.getByText(/^\d\d\/\d\d \d\d:\d\d–\d\d:\d\d$/)).toBeVisible();
    const title = (await dialog.getByRole('heading').boundingBox())!;
    const close = (await dialog.getByRole('button', { name: 'Fechar' }).boundingBox())!;
    expect(close.y).toBeLessThan(title.y + title.height);
    expect(close.x).toBeGreaterThan(title.x + title.width - 1);
  });
}

test('R16: erro no lugar do esqueleto, com nova tentativa', async ({ page }) => {
  const state = await mock(page, true);
  await expect(page.getByText(/Não foi possível carregar as suas filas/)).toBeVisible();
  await expect(page.locator('main .skeleton')).toHaveCount(0);
  state.fail = false;
  await page.getByRole('button', { name: 'Tentar novamente' }).click();
  await expect(page.getByText('Astro Bot')).toBeVisible();
});

test('R23: duas reservas no mesmo console, cada cartão com a própria estimativa', async ({ page }) => {
  const first = entry('a', 'Astro Bot', 'playing', -5);
  const second = { ...entry('b', 'Bloodborne', 'waiting', 90), console_id: 'a' };
  second.queue.position = 2;
  const queue = [first.public_queue[0], second.public_queue[0]].map((item, index) => ({ ...item, position: index + 1 }));
  await installMockApi(page, makeUserSession(), async ({ route, path }) => {
    if (path !== '/api/me/queues') return false;
    await route.fulfill({ json: [{ ...first, public_queue: queue }, { ...second, public_queue: queue }] });
    return true;
  });
  await page.goto('/minhas-filas');
  const card = page.locator('li.card').filter({ hasText: 'Bloodborne' });
  await expect(card.getByText(/^Sua vez por volta de .* · em cerca de 90 min$/)).toBeVisible();
});

for (const width of [390, 820, 1440]) {
  test(`card 505 ${width}px: posição em destaque, selo de estado, ícones e alvos`, async ({ page }) => {
    await page.setViewportSize({ width, height: 900 });
    await mock(page);
    const card = page.locator('li.card').filter({ hasText: 'Astro Bot' });
    await expect(card.getByText('Posição: 2º')).toBeVisible();
    await expect(card.getByText('Aguardando', { exact: true })).toBeVisible();
    await expect(page.locator('li.card').filter({ hasText: 'Trails' }).getByText('Jogando', { exact: true })).toBeVisible();
    await expect(card.locator('ul li svg')).toHaveCount(3);
    expect(await card.locator('strong').evaluate((el) => parseFloat(getComputedStyle(el).fontSize))).toBeGreaterThanOrEqual(28);
    if (width === 390) {
      for (const action of await card.locator('.btn').all()) expect((await action.boundingBox())!.height).toBeGreaterThanOrEqual(43.5);
    }
  });
}

test('card 505: com 7 filas, 5 cartões inteiros antes de rolar', async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await installMockApi(page, makeUserSession(), async ({ route, path }) => {
    if (path !== '/api/me/queues') return false;
    await route.fulfill({ json: Array.from({ length: 7 }, (_, i) => entry(`q${i}`, `Jogo ${i}`, 'waiting', 40 + i)) });
    return true;
  });
  await page.goto('/minhas-filas');
  const region = page.getByRole('region', { name: 'Minhas reservas na fila' });
  const box = (await region.boundingBox())!;
  const fifth = (await page.locator('li.card').nth(4).boundingBox())!;
  expect(fifth.y + fifth.height).toBeLessThanOrEqual(box.y + box.height + 1);
  expect(await region.evaluate((el) => el.scrollHeight > el.clientHeight)).toBe(true);
});
