import type { Page } from '@playwright/test';

/** Card 676: proprietário com recebimento configurado, para o cadastro de console ficar liberado. */
export async function payoutReady(page: Page) {
  await page.route('**/api/owner/payout-destination', (route) => (route.request().method() === 'GET'
    ? route.fulfill({ json: { kind: 'pix', masked: '••••99' } }) : route.fallback()));
}
