import { expect, test, type Page } from '@playwright/test';
import { installMockApi, makeUserSession } from '../fixtures/mockApi';
import { assertNotProduction } from '../helpers/env';

const base = { description: '', discount_type: 'percent', discount_value: 10, max_redemptions: null, per_user_limit: 1,
  min_minutes: null, game_id: null, valid_until: null, active: true, used: 0, pending: 0, state: 'active' };

async function open(page: Page) {
  const calls: { method: string; path: string; body: unknown }[] = [];
  const rows = [
    { ...base, id: 'c1', code: 'ATIVO' },
    { ...base, id: 'c2', code: 'DESLIGADO', active: false, state: 'disabled' },
    { ...base, id: 'c3', code: 'VENCIDO', valid_until: '2026-01-01T12:00:00Z', state: 'expired' },
    { ...base, id: 'c4', code: 'ESGOTADO', max_redemptions: 2, used: 1, pending: 1, state: 'exhausted' },
  ];
  await installMockApi(page, makeUserSession(['admin']), ({ route, path, method }) => {
    if (!path.startsWith('/api/admin/coupons')) return false;
    const body = route.request().postDataJSON?.() ?? null;
    calls.push({ method, path, body });
    if (method === 'GET') route.fulfill({ json: rows });
    else if (method === 'POST') route.fulfill({ status: 201, json: { ...base, ...body, id: 'c9' } });
    else route.fulfill({ json: { ...rows.find((r) => path.endsWith(r.id))!, ...body } });
    return true;
  });
  await page.goto('/admin/precos');
  return calls;
}

for (const width of [1440, 820, 390]) {
  test(`cupons mostram estado e permitem editar em ${width}px`, async ({ page }) => {
    assertNotProduction('card-cupons');
    await page.setViewportSize({ width, height: 900 });
    const calls = await open(page);
    const section = page.getByRole('region', { name: 'Cupons' });
    for (const [code, label] of [['ATIVO', 'Ativado'], ['DESLIGADO', 'Desativado'], ['VENCIDO', 'Vencido'], ['ESGOTADO', 'Esgotado']])
      await expect(section.getByRole('row').filter({ hasText: code }).getByText(label, { exact: true })).toBeVisible();
    await expect(section.getByText('+1 aguardando pagamento')).toBeVisible();

    const reads = () => calls.filter((c) => c.method === 'GET').length;
    const before = reads(); // em desenvolvimento o React busca duas vezes ao montar

    await section.getByRole('button', { name: 'Ações do cupom VENCIDO' }).click();
    await page.getByRole('menuitem', { name: 'Editar' }).click();
    const dialog = page.getByRole('dialog', { name: 'Editar cupom VENCIDO' });
    await dialog.getByLabel('Limite por usuário').fill('0');
    await dialog.getByRole('button', { name: 'Salvar alterações' }).click();
    await expect(page.getByText('Limite por usuário deve ser 1 ou mais.')).toBeVisible();
    await dialog.getByLabel('Limite por usuário').fill('3');
    await dialog.getByLabel('Descrição (opcional)').fill('Campanha antiga');
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
    await page.screenshot({ path: `test-results/cupons-editar-${width}.png` });
    await dialog.getByRole('button', { name: 'Salvar alterações' }).click();
    await expect(dialog).toBeHidden();
    await expect(section.getByText('Campanha antiga')).toBeVisible();
    // Só os campos alterados (a validade vencida não é reenviada) e sem recarregar a lista.
    expect(calls.filter((c) => c.method === 'PATCH')).toEqual([{ method: 'PATCH', path: '/api/admin/coupons/c3', body: { description: 'Campanha antiga', per_user_limit: 3 } }]);
    expect(reads()).toBe(before);
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
    await section.scrollIntoViewIfNeeded();
    await page.screenshot({ path: `test-results/cupons-${width}.png`, fullPage: true });
  });
}

test('criar cupom insere na grade sem buscar a lista de novo', async ({ page }) => {
  assertNotProduction('card-cupons');
  const calls = await open(page);
  const section = page.getByRole('region', { name: 'Cupons' });
  await section.getByRole('button', { name: 'Novo cadastro' }).click();
  const dialog = page.getByRole('dialog', { name: 'Novo cupom' });
  await expect(section.getByRole('row').filter({ hasText: 'ATIVO' })).toBeVisible();
  const before = calls.filter((c) => c.method === 'GET').length;
  await dialog.getByLabel('Código').fill('NOVO10');
  await dialog.getByRole('button', { name: 'Criar' }).click();
  await expect(dialog).toBeHidden();
  await expect(section.getByRole('row').filter({ hasText: 'NOVO10' })).toBeVisible();
  expect(calls.filter((c) => c.method === 'GET')).toHaveLength(before);
});

test('API ainda sem o estado (publicação antes do reinício) não quebra a grade', async ({ page }) => {
  assertNotProduction('card-cupons');
  await installMockApi(page, makeUserSession(['admin']), ({ route, path }) => {
    if (path !== '/api/admin/coupons') return false;
    route.fulfill({ json: [{ id: 'v1', code: 'ANTIGO', discount_type: 'percent', discount_value: 5, max_redemptions: null, per_user_limit: 1, active: false, used: 0 }] });
    return true;
  });
  await page.goto('/admin/precos');
  const row = page.getByRole('region', { name: 'Cupons' }).getByRole('row').filter({ hasText: 'ANTIGO' });
  await expect(row.getByText('Desativado', { exact: true })).toBeVisible();
});
