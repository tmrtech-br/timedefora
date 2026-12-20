import { expect, test } from '@playwright/test';
import game from '../fixtures/mel0142-143-game.json';
import { installMockApi, makeUserSession } from '../fixtures/mockApi';
import { assertNotProduction } from '../helpers/env';

const EXPECTED_TEXT = 'Declaro ter 18 anos ou mais (a contratação é exclusiva para maiores de 18 anos).';

for (const [device, width, height] of [['desktop', 1440, 1000], ['celular', 390, 844]] as const) {
  test(`Card 443: switch padrao 18+ alinhado e obrigatorio em /jogos/[slug] — ${device}`, async ({ page }) => {
    assertNotProduction('card443-adult-switch');
    await page.setViewportSize({ width, height });

    let adultConfirmed = false;
    const confirmCalls: unknown[] = [];
    const reservationCalls: unknown[] = [];

    await installMockApi(page, makeUserSession(['client'], { adult_confirmed: false }), async ({ route, path, method, url }) => {
      if (path === '/api/me/session') {
        await route.fulfill({ json: makeUserSession(['client'], { adult_confirmed: adultConfirmed }) });
        return true;
      }
      if (path === '/api/catalog/games/jogo-qa') {
        await route.fulfill({ json: game });
        return true;
      }
      if (path === '/api/catalog/games/jogo-qa/quote') {
        const minutes = Number(url.searchParams.get('minutes'));
        await route.fulfill({
          json: {
            available: true,
            starts_at: '2099-01-01T15:30:00Z',
            ends_at: new Date(Date.parse('2099-01-01T15:30:00Z') + minutes * 60000).toISOString(),
            console_name: 'PS5-QA',
            timezone: 'America/Fortaleza',
            price_cents: minutes * 50,
          },
        });
        return true;
      }
      if (path === '/api/me/confirm-adult' && method === 'POST') {
        confirmCalls.push(route.request().postDataJSON());
        adultConfirmed = true;
        await route.fulfill({ json: { ok: true } });
        return true;
      }
      if (path === '/api/reservations' && method === 'POST') {
        reservationCalls.push(route.request().postDataJSON());
        await route.fulfill({ json: { id: 'res-443' } });
        return true;
      }
      return false;
    });

    await page.goto('/jogos/jogo-qa');
    await page.getByRole('radio', { name: /Informar minutos/ }).check();
    await page.getByRole('spinbutton', { name: /Quantidade de minutos/ }).fill('30');

    const adultSwitch = page.getByRole('switch', { name: EXPECTED_TEXT });
    await expect(adultSwitch).toBeVisible();
    await expect(adultSwitch).not.toBeChecked();

    const reserveBtn = page.getByRole('button', { name: 'Reservar e ir para o pagamento' });
    await expect(reserveBtn).toBeDisabled();

    const geometry = await page.evaluate(() => {
      const section = document.querySelector('#reservar');
      const input = section?.querySelector('input[role="switch"]');
      const label = input?.closest('label');
      const text = label?.querySelector('span');
      const button = section?.querySelector('button.btn.primary');
      const ir = input?.getBoundingClientRect();
      const lr = label?.getBoundingClientRect();
      const tr = text?.getBoundingClientRect();
      const br = button?.getBoundingClientRect();
      return {
        inputWidth: ir?.width ?? 0,
        inputHeight: ir?.height ?? 0,
        inputLeft: ir?.left ?? -1,
        buttonLeft: br?.left ?? -2,
        labelText: text?.textContent?.trim() ?? '',
        textRight: tr?.right ?? 0,
        labelRight: lr?.right ?? 0,
        inputCenterY: ir ? ir.top + ir.height / 2 : 0,
        labelCenterY: lr ? lr.top + lr.height / 2 : 0,
        overflow: document.documentElement.scrollWidth > document.documentElement.clientWidth,
      };
    });

    expect(geometry.labelText).toBe(EXPECTED_TEXT);
    expect(Math.round(geometry.inputWidth)).toBe(46);
    expect(Math.round(geometry.inputHeight)).toBe(26);
    expect(Math.abs(geometry.inputLeft - geometry.buttonLeft)).toBeLessThanOrEqual(1);
    expect(Math.abs(geometry.inputCenterY - geometry.labelCenterY)).toBeLessThanOrEqual(2);
    expect(geometry.textRight).toBeLessThanOrEqual(geometry.labelRight + 1);
    expect(geometry.overflow).toBe(false);

    await adultSwitch.click();
    await expect(adultSwitch).toBeChecked();
    await expect(reserveBtn).toBeEnabled();

    await reserveBtn.click();
    await expect(page).toHaveURL(/\/checkout\/res-443$/);
    expect(confirmCalls).toEqual([{ confirm_adult: true }]);
    expect(reservationCalls).toEqual([{ game_id: 'game-142', minutes: 30, mode: 'queue', accept_policy: true, coupon_code: null }]);
  });
}
