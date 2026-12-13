import { expect, test } from '@playwright/test';
import game from '../fixtures/mel0142-143-game.json';
import { installMockApi, makeUserSession } from '../fixtures/mockApi';
import { assertNotProduction } from '../helpers/env';

for (const [device, width, height] of [['desktop', 1440, 1000], ['tablet', 820, 1180], ['celular', 390, 844]] as const) {
  test(`MEL-0142/0143 resumo, agenda e reserva — ${device}`, async ({ page }, testInfo) => {
    assertNotProduction('mel0142-143');
    await page.setViewportSize({ width, height });
    let description = game.description;
    let release: (() => void) | undefined;
    let waitForQuote = false;
    const reservations: unknown[] = [];
    await installMockApi(page, makeUserSession(), async ({ route, path, method, url }) => {
      if (path === '/api/catalog/games/jogo-qa/quote') {
        if (waitForQuote) await new Promise<void>(resolve => { release = resolve; });
        const minutes = Number(url.searchParams.get('minutes'));
        await route.fulfill({ json: minutes === 60 ? { available: false, message: 'Sem horário disponível para esta duração.' } : {
          available: true, starts_at: '2099-01-01T15:30:00Z', ends_at: new Date(Date.parse('2099-01-01T15:30:00Z') + minutes * 60000).toISOString(),
          console_name: 'PS5-QA', timezone: 'America/Fortaleza', price_cents: minutes * 50,
        } }); return true;
      }
      if (path === '/api/catalog/games/jogo-qa') { await route.fulfill({ json: { ...game, description } }); return true; }
      if (path === '/api/reservations' && method === 'POST') {
        reservations.push(route.request().postDataJSON()); await route.fulfill({ json: { id: 'res-143' } }); return true;
      }
      return false;
    });
    await page.goto('/jogos/jogo-qa');
    const summary = page.getByText(game.description, { exact: true });
    await expect(summary).toBeVisible();
    await expect(summary).toHaveCSS('text-align', 'justify');
    await expect(summary).toHaveCSS('text-align-last', 'auto');
    await expect(summary).toHaveCSS('white-space', 'pre-line');
    expect(await summary.textContent()).toBe(game.description);
    await expect(page.getByRole('heading', { name: 'Jogo QA', exact: true })).not.toHaveCSS('text-align', 'justify');
    await page.getByRole('radio', { name: /Informar minutos/ }).check();
    const duration = page.getByRole('spinbutton', { name: /Quantidade de minutos/ });
    await duration.fill('30');
    const agenda = page.locator('.checkout-total dl');
    await expect(agenda.locator('dt')).toHaveText(['Próximo horário disponível', 'Término', 'Console', 'Fuso da agenda']);
    await expect(agenda.locator('dt svg')).toHaveCount(4);
    await expect(agenda.locator('dd')).toHaveText(['01/01/2099, 12:30', '01/01/2099, 13:00', 'PS5-QA', 'Horário de Brasília (America/Fortaleza)']);
    for (const row of (await agenda.locator('dt').all()).slice(0, 3)) await expect(row).toHaveCSS('border-bottom-width', '1px');
    await expect(agenda.locator('dt').last()).toHaveCSS('border-bottom-width', '0px');
    await page.screenshot({ path: testInfo.outputPath('jogo-agenda.png'), fullPage: true });
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth)).toBe(true);
    waitForQuote = true;
    await duration.fill('45');
    await expect(page.getByText('Consultando próximo horário disponível…', { exact: true })).toBeVisible();
    await expect(page.getByRole('button', { name: 'Reservar e ir para o pagamento' })).toBeDisabled();
    await expect.poll(() => Boolean(release)).toBe(true); release!(); waitForQuote = false;
    await expect(agenda.locator('dd').nth(1)).toHaveText('01/01/2099, 13:15');
    await duration.fill('60');
    await expect(page.getByText('Sem horário disponível para esta duração.')).toBeVisible();
    await expect(agenda).toHaveCount(0);
    await expect(page.getByRole('button', { name: 'Reservar e ir para o pagamento' })).toBeDisabled();
    description = 'Resumo curto.';
    await page.reload();
    await expect(page.getByText(description, { exact: true })).toHaveCSS('text-align', 'justify');
    await page.getByRole('radio', { name: /Informar minutos/ }).check(); await duration.fill('45');
    await expect(agenda.locator('dd').nth(1)).toHaveText('01/01/2099, 13:15');
    await page.getByRole('button', { name: 'Reservar e ir para o pagamento' }).click();
    await expect(page).toHaveURL(/\/checkout\/res-143$/);
    expect(reservations).toEqual([{ game_id: 'game-142', minutes: 45, mode: 'queue', accept_policy: true, coupon_code: null }]);
  });
}
