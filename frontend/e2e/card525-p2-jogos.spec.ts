/** Card 525 (P2): aba "Jogos vinculados" na ordem e no grid do protótipo. Servidor simulado. */
import { expect, test, type Page } from '@playwright/test';
import { ACCOUNT, CONSOLE, mock, open } from './helpers/card504';

async function games(page: Page) {
  await mock(page, { draftStep: 3, setup: { connection: true, psn: true } });
  const refreshes: string[] = [];
  await page.route(`**/api/owner/consoles/${CONSOLE}/games`, (route) => route.fulfill({ json: {
    games: [], assignments: [{ id: 'a1', title: 'Jogo Publicado', starts_at: '2026-12-25T03:00:00Z', ends_at: '2026-12-31T03:00:00Z', status: 'active', game_status: 'published' }],
    drafts: [], owned_games: [{ id: 'g1', title: 'Jogo Publicado', status: 'published' }],
    inventory: { result: 'success', psn_account_id: ACCOUNT, captured_at: new Date().toISOString(), expires_at: new Date(Date.now() + 300_000).toISOString(),
      games: [{ id: 'g1', title: 'Jogo Publicado' }], pending: [{ code: 'PPSA01317_00', reason: 'unknown', name: 'Corrida 7' }] },
  } }));
  await page.route('**/games/refresh?**', async (route) => {
    refreshes.push(route.request().url());
    await new Promise((resolve) => setTimeout(resolve, 400));
    await route.fulfill({ json: { result: 'success', games: [], pending: [] } });
  });
  await open(page);
  await expect(page.getByRole('heading', { name: 'Jogos', exact: true })).toBeVisible();
  return refreshes;
}

const box = async (page: Page, locator: ReturnType<Page['getByRole']>) => (await locator.boundingBox())!;

for (const [width, height] of [[390, 844], [844, 390], [820, 1180], [1440, 900]] as const) {
  test(`P2: ordem e grid em ${width}x${height}`, async ({ page }) => {
    await page.setViewportSize({ width, height });
    await games(page);
    const create = page.getByRole('button', { name: 'Novo cadastro' });
    const refresh = page.getByRole('button', { name: 'Atualizar lista' });
    await expect(create).toHaveClass(/primary/);
    await expect(refresh).not.toHaveClass(/primary/);
    const [first, second] = [await box(page, create), await box(page, refresh)];
    expect(Math.abs(first.y - second.y)).toBeLessThan(8);
    expect(second.x).toBeGreaterThan(first.x);
    const order = [
      page.getByText('Jogos instalados neste PS5', { exact: true }), page.getByRole('separator', { name: 'Fim dos jogos instalados' }),
      page.getByText('Jogos instalados sem cadastro', { exact: true }), page.getByRole('separator').filter({ hasText: 'Meus jogos' }),
      page.getByRole('combobox', { name: /^Jogo/ }), page.getByRole('button', { name: 'Adicionar período do jogo' }),
      page.getByText('Período ativo', { exact: true }), page.getByRole('button', { name: 'Salvar e continuar' }),
    ];
    let last = first.y;
    for (const item of order) { const next = await box(page, item); expect(next.y).toBeGreaterThan(last); last = next.y; }
    const suggest = await box(page, page.getByRole('button', { name: 'Sugerir jogo' }));
    const name = await box(page, page.getByText('Corrida 7', { exact: true }));
    expect(suggest.x).toBeGreaterThan(name.x + name.width);
    await expect(page.locator('.pill', { hasText: 'Período ativo' })).toBeVisible();
    const fields = [page.getByRole('combobox', { name: /^Jogo/ }), page.getByRole('group', { name: 'Disponível de' }).locator('input[placeholder]'),
      page.getByLabel('Hora · Disponível de'), page.getByRole('group', { name: 'Até' }).locator('input[placeholder]'), page.getByLabel('Hora · Até')];
    const tops = await Promise.all(fields.map(async (field) => (await box(page, field)).y));
    if (width === 1440) expect(Math.max(...tops) - Math.min(...tops)).toBeLessThan(8);
    if (width === 390) {
      expect(tops[1]).toBeGreaterThan(tops[0]);
      for (const button of [create, refresh, page.getByRole('button', { name: 'Sugerir jogo' })]) expect((await box(page, button)).height).toBeGreaterThanOrEqual(43.5);
    }
    expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBeLessThanOrEqual(0);
  });
}

test('P2: clique duplo em Atualizar lista faz um pedido só', async ({ page }) => {
  const refreshes = await games(page);
  await page.getByRole('button', { name: 'Atualizar lista' }).dblclick();
  await expect(page.getByText('Lista atualizada.')).toBeVisible();
  expect(refreshes).toHaveLength(1);
});
