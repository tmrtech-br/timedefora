import { expect, test, type Locator, type Route } from '@playwright/test';
import { installMockApi, makeUserSession } from './fixtures/mockApi';
import { assertNotProduction } from './helpers/env';

// Card 506, pacote 3: ações do painel admin mostram o giro no botão. Tudo mockado.
async function expectBusy(button: Locator, label: string, before: number) {
  await expect(button).toHaveAttribute('aria-busy', 'true');
  await expect(button.getByText(label)).toBeAttached();
  await expect(button.locator('[data-spinner]')).toBeVisible();
  expect(Math.round((await button.boundingBox())!.width)).toBe(before);
}
// A janela abre com animação de escala: esperar antes de medir a largura.
const width = async (button: Locator) => { await button.page().waitForTimeout(500); return Math.round((await button.boundingBox())!.width); };

async function slow(route: Route, posts: string[]) {
  posts.push(`${route.request().method()} ${new URL(route.request().url()).pathname}`);
  await new Promise((resolve) => setTimeout(resolve, 1500));
  await route.fulfill({ json: { id: 'x', code: 'PROMO10', discount_type: 'percent', discount_value: 10, active: true } });
}

test.beforeEach(() => assertNotProduction('card506-admin'));

test('criar cupom e criar pacote: botão gira e envia uma vez', async ({ page }) => {
  const posts: string[] = [];
  await installMockApi(page, makeUserSession(['superadmin']), ({ route, path, method }) => {
    if (method === 'POST' && (path === '/api/admin/coupons' || path === '/api/admin/packages')) { void slow(route, posts); return true; }
    if (path === '/api/admin/coupons' || path === '/api/admin/packages' || path === '/api/admin/games') { void route.fulfill({ json: [] }); return true; }
    return false;
  });
  await page.goto('/admin/precos');

  await page.getByRole('button', { name: 'Novo cadastro' }).first().click();
  let dialog = page.getByRole('dialog');
  await dialog.getByLabel('Nome').fill('Pacote teste');
  await dialog.getByLabel('Preço (R$)').fill('10');
  let button = dialog.getByRole('button', { name: /^(Criar|Criando)/ });
  let before = await width(button);
  await button.click();
  await expectBusy(button, 'Criando…', before);
  await expect(dialog).toHaveCount(0);

  await page.getByRole('button', { name: 'Novo cadastro' }).nth(1).click();
  dialog = page.getByRole('dialog');
  await dialog.getByLabel('Código').fill('PROMO10');
  await dialog.getByLabel('Valor', { exact: false }).first().fill('10');
  button = dialog.getByRole('button', { name: /^(Criar|Criando)/ });
  before = await width(button);
  await button.click();
  await expectBusy(button, 'Criando…', before);
  await expect(dialog).toHaveCount(0);
  expect(posts).toEqual(['POST /api/admin/packages', 'POST /api/admin/coupons']);
});

test('parâmetros: Confirmar gira e grava uma vez', async ({ page }) => {
  const posts: string[] = [];
  const values = { hold_minutes: 10 };
  await installMockApi(page, makeUserSession(['superadmin']), ({ route, path, method }) => {
    if (method === 'PUT' && path === '/api/admin/settings/hold_minutes') { void slow(route, posts); return true; }
    if (path === '/api/admin/settings') { void route.fulfill({ json: { values, defaults: values, critical: [] } }); return true; }
    return false;
  });
  await page.goto('/admin/parametros');
  await page.getByRole('button', { name: 'Expandir tudo' }).click();
  await page.getByLabel('Tempo para pagar a reserva').fill('15');
  await page.locator('.param', { hasText: 'Tempo para pagar a reserva' }).getByRole('button', { name: 'Salvar' }).click();
  const button = page.getByRole('dialog').getByRole('button', { name: /^(Confirmar|Salvando)/ });
  const before = await width(button);
  await button.click();
  await expectBusy(button, 'Salvando…', before);
  await expect(page.getByRole('dialog')).toHaveCount(0);
  expect(posts).toEqual(['PUT /api/admin/settings/hold_minutes']);
});
