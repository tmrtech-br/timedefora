import type { Page } from '@playwright/test';

/** O rascunho local mantém botão próprio; cadastros listados usam o menu da linha. */
export async function continueOwnerRegistration(page: Page) {
  const registrations = page.locator('.owner-registration-grid');
  const local = registrations.locator('.owner-local-draft').getByRole('button', { name: 'Continuar cadastro', exact: true }).first();
  const menu = registrations.getByRole('button', { name: /^Ações de / }).first();
  await local.or(menu).first().waitFor({ state: 'visible' });
  if (await local.isVisible()) {
    await local.click();
    return;
  }
  await menu.click();
  await page.getByRole('menuitem', { name: 'Continuar cadastro', exact: true }).click();
}
