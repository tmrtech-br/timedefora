import { expect, test } from '@playwright/test';
import game from './fixtures/mel0142-143-game.json';
import { installMockApi, makeUserSession } from './fixtures/mockApi';
import { assertNotProduction } from './helpers/env';

const reservation = {
  id: 'res-405', code: 'RES-405', status: 'completed', mode: 'queue', minutes: 30,
  starts_at: '2026-12-01T15:00:00Z', ends_at: '2026-12-01T15:30:00Z', total_cents: 1500,
  game: { title: 'Jogo QA', slug: 'jogo-qa', cover_url: null }, console_name: 'PS5',
  cancellation_request: null, cancel_reason: null, resolution_notes: null, server_time: '2026-12-01T15:30:00Z',
};

for (const [device, width, height] of [['desktop', 1440, 900], ['android', 360, 800], ['iphone', 390, 844]] as const) {
  test(`Cards 405 a 407 — ${device}`, async ({ page }, testInfo) => {
    assertNotProduction('cards-405-407');
    await page.setViewportSize({ width, height });
    await installMockApi(page, makeUserSession(), async ({ route, path }) => {
      if (path === '/api/me/reservations') { await route.fulfill({ json: [reservation] }); return true; }
      if (path === '/api/reservations/res-405/waiting-room') { await route.fulfill({ json: reservation }); return true; }
      if (path === '/api/me/stats') { await route.fulfill({ json: { minutes_played: 100, sessions: 4, total_spent_cents: 1000, favorites: 0, top_games: ['Um', 'Dois', 'Três', 'Quatro'].map((title, index) => ({ title, minutes: 10 + index })) } }); return true; }
      if (path === '/api/me/linked-accounts') { await route.fulfill({ json: [] }); return true; }
      if (path === '/api/catalog/games/jogo-qa/quote') { await route.fulfill({ json: { available: true, price_cents: 1500, starts_at: '2099-01-01T15:30:00Z', ends_at: '2099-01-01T16:00:00Z' } }); return true; }
      if (path === '/api/catalog/games/jogo-qa') { await route.fulfill({ json: { ...game, public_stream: { provider: 'external', channel_name: null, external_url: 'https://example.com/aovivo', status: 'live' } } }); return true; }
      return false;
    });
    await page.goto('/sessoes');
    const detailsButton = page.getByRole('button', { name: 'Ações da reserva RES-405' });
    await detailsButton.click();
    await page.getByRole('menuitem', { name: 'Detalhes', exact: true }).click();
    const dialog = page.getByRole('dialog', { name: 'Detalhes da reserva' });
    await expect(dialog).toBeVisible();
    await expect(page).toHaveURL(/\/sessoes$/);
    await expect(dialog.locator('dt')).toHaveText(['Tipo de reserva', 'Início', 'Fim', 'Tempo contratado', 'Valor']);
    await expect(dialog.locator('dt svg')).toHaveCount(5);
    await page.screenshot({ path: testInfo.outputPath('sessoes-depois.png'), fullPage: true });
    await page.keyboard.press('Escape');
    await expect(dialog).toHaveCount(0);
    await expect(detailsButton).toBeFocused();
    await page.goto('/sessoes/res-405');
    await expect(page.getByRole('heading', { name: 'Detalhes da reserva' })).toBeVisible();
    await expect(page.locator('dt').filter({ hasText: 'Tempo contratado' })).toBeVisible();

    await page.goto('/perfil');
    const games = page.getByRole('list', { name: 'Mais jogados' });
    await expect(games.locator('li')).toHaveCount(4);
    expect(await games.evaluate(el => el.scrollHeight > el.clientHeight)).toBe(true);
    await expect(games.locator('li').first()).toContainText('10 min');
    await expect(games.locator('li span').first()).toHaveAttribute('title', 'Um');
    await expect(page.getByText('Role para ver mais jogos')).toBeVisible();
    await page.screenshot({ path: testInfo.outputPath('perfil-depois.png'), fullPage: true });

    await page.goto('/jogos/jogo-qa');
    const live = page.getByRole('heading', { name: 'Assistir ao vivo' }).locator('..');
    const heightBefore = (await live.boundingBox())!.height;
    await page.getByRole('radio', { name: /Informar minutos/ }).check();
    await page.getByRole('spinbutton', { name: /Quantidade de minutos/ }).fill('30');
    await expect(page.locator('.checkout-total')).toBeVisible();
    expect((await live.boundingBox())!.height).toBeCloseTo(heightBefore, 0);
    await page.screenshot({ path: testInfo.outputPath('jogos-depois.png'), fullPage: true });
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth)).toBe(true);
  });
}
