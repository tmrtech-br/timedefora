import { expect, test, type Locator } from '@playwright/test';
import { installMockApi, makeUserSession } from './fixtures/mockApi';
import { continueOwnerRegistration } from './helpers/ownerActions';
import { payoutReady } from './helpers/payout';

/** Largura depois que a reserva do rótulo e a fonte já entraram no layout. Medir antes disso oscila (125 e 133). */
async function settledWidth(button: Locator) {
  await button.page().evaluate(async () => { await document.fonts.ready; });
  let previous = -1;
  let stable = 0;
  await expect.poll(async () => {
    const current = await button.evaluate((el) => {
      const stack = el.querySelector('[data-reserve]');
      const reserved = stack ? getComputedStyle(stack, '::after').content : '';
      if (reserved !== '"Salvando…"') return 0;
      return (el as HTMLElement).offsetWidth;
    });
    stable = current > 0 && current === previous ? current : 0;
    previous = current;
    return stable;
  }).toBeGreaterThan(0);
  return stable;
}

/** Card 506, nível 1 no portal do proprietário: o botão clicado gira e envia uma vez. */
test('salvar preço: o botão gira até a resposta', async ({ page }) => {
  let puts = 0;
  const consoleRow = { id: 'c1', code: 'PS5-1', name: 'PS5 da sala', platform_code: 'PS5', status: 'offline', review_status: 'draft',
    is_published: false, model: '', serial_number: null, owner_notes: '' };
  await installMockApi(page, makeUserSession(['owner', 'client']), async ({ route, path, method }) => {
    if (path.endsWith('/owner/consoles/c1/availability')) {
      if (method === 'PUT') { puts += 1; await new Promise((resolve) => setTimeout(resolve, 2000)); }
      await route.fulfill({ body: method === 'PUT' ? JSON.stringify({ min_minutes: 10, max_minutes: 120, rate_unit: 'minute', rate_cents: 200 }) : 'null',
        contentType: 'application/json' });
      return true;
    }
    const data: Record<string, unknown> = {
      '/owner/program-terms': { is_owner: true, accepted_at: '2026-11-01T00:00:00Z' },
      '/owner/consoles': [consoleRow], '/owner/payouts': [], '/owner/psn-accounts': [], '/owner/payout-destination': {},
      '/owner/consoles/c1/review': { status: 'draft', setup: { connection: true, psn: true, games: true, price: false, availability: false },
        pending: {}, pending_windows: [], missing: [], step2: { account_selected: true, sony_linked: true, sony_tested: true,
          psapp_linked: true, ps5_queried: true, profile_filled: true, can_continue: true } },
    };
    const key = Object.keys(data).find((k) => path.endsWith(k));
    if (!key) return false;
    await route.fulfill({ json: data[key] });
    return true;
  });
  await payoutReady(page);
  await page.goto('/proprietario#cadastro');
  await continueOwnerRegistration(page);
  await page.getByLabel('Preço (R$)').fill('2,00');
  const button = page.locator('button', { hasText: 'Salvar preço' });
  await expect(button).toBeEnabled();
  const before = await settledWidth(button);
  await button.click();
  await expect(button).toHaveAttribute('aria-busy', 'true');
  await expect(button).toBeDisabled();
  await expect(button.locator('[data-spinner]')).toBeVisible();
  expect(await settledWidth(button)).toBe(before);
  await expect(page.locator('[data-spinner]')).toHaveCount(1);
  await expect(page.locator('[data-spinner]')).toHaveCount(0, { timeout: 10_000 });
  expect(puts).toBe(1);
});
