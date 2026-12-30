/** Card 504, ajustes visuais do QA: dados cadastrados organizados e campos do Pix lado a lado. */
import { expect, test } from '@playwright/test';
import { CONSOLE, mock, open } from './helpers/card504';

test('B1: perfil do console mostra os dados em quadro com rótulos alinhados', async ({ page }) => {
  await mock(page, { draftStep: 1 });
  await page.route(`**/api/owner/consoles/${CONSOLE}/profile`, (route) => route.fulfill({ json: { version: 1, requirement_enabled: true, deadline: null, expired_at: null,
    profile: { id: 'p', version: 1, display_name: 'Jogador Um', psn_online_id: 'jogador_um', state: 'proposto', is_current: true } } }));
  await open(page);
  const card = page.getByRole('region', { name: 'Perfil do console', exact: true }).locator('.owner-data');
  await expect(card).toContainText('Aguardando aprovação');
  const [first, second] = [await card.locator('dt').nth(0).boundingBox(), await card.locator('dt').nth(1).boundingBox()];
  expect(first!.x).toBe(second!.x);
});

for (const [width, side] of [[390, false], [820, true], [1440, true]] as const) {
  test(`B3: campos do Pix em ${width}px`, async ({ page }) => {
    await page.setViewportSize({ width, height: 900 });
    await mock(page);
    await page.goto('/proprietario#recebimento');
    await page.getByRole('button', { name: /^Pix para receber aluguel \(proprietário\)/ }).click();
    // Com chave cadastrada e sem Stripe, o formulário já aparece ao abrir o cartão.
    const y = async (name: RegExp) => (await page.getByLabel(name).boundingBox())!.y;
    const boxes = [await y(/^Tipo de chave Pix/), await y(/^Chave Pix(?! atual)/), await y(/^Senha atual/)];
    expect(Math.max(...boxes) - Math.min(...boxes) < 4).toBe(side);
  });
}
