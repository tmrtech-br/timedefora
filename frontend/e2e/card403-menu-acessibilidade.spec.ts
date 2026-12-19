import { test, expect, type Page } from '@playwright/test';

async function setup(page: Page) {
  const writes: { path: string; body: unknown }[] = [];
  await page.route('**/api/**', async route => {
    const path = new URL(route.request().url()).pathname;
    if (path === '/api/me/session') return route.fulfill({ json: { authenticated: true, user: { id: 'admin', username: 'admin', roles: ['superadmin'], email_verified: true, admin_mfa_required: false, mfa_enabled: true, mfa_verified: true } } });
    if (path === '/api/maintenance') return route.fulfill({ json: { state: 'off' } });
    if ((path === '/api/admin/packages/p1' || path === '/api/admin/feedback/f1') && route.request().method() === 'PATCH') {
      writes.push({ path, body: route.request().postDataJSON() });
      return route.fulfill({ json: { ok: true } });
    }
    if (path === '/api/admin/packages') return route.fulfill({ json: [{ id: 'p1', name: 'PACOTE', minutes: 30, price_cents: 1000, active: true }] });
    if (path === '/api/admin/feedback') return route.fulfill({ json: { summary: { total: 1, average: 5, with_comment: 1, by_rating: { '5': 1 } }, items: [{ id: 'f1', rating: 5, comment: 'Ótimo', created_at: '2026-12-01T12:00:00Z', hidden_at: null, hidden_reason: '', username: 'jogador', game: 'Jogo', console: 'PS5', reservation_code: 'R1', end_reason: 'time_up', seconds_used: 30, input_device: 'gamepad' }] } });
    if (path === '/api/admin/coupons') return route.fulfill({ json: [
      { id: 'c1', code: 'TESTE1', active: true, discount_type: 'percent', discount_value: 10, used: 0 },
      { id: 'c2', code: 'TESTE2', active: true, discount_type: 'percent', discount_value: 10, used: 0 },
      ...Array.from({ length: 6 }, (_, i) => ({ id: `extra-${i}`, code: `EXTRA${i}`, active: true, discount_type: 'percent', discount_value: 10, used: 0 })),
    ] });
    return route.fulfill({ json: [] });
  });
  await page.goto('/admin/precos');
  await expect(page.getByRole('button', { name: 'Ações do cupom TESTE1' })).toBeVisible();
  return writes;
}

test('menu devolve foco após cancelar e Tab segue a ordem nos dois sentidos', async ({ page }) => {
  await setup(page);
  const first = page.getByRole('button', { name: 'Ações do cupom TESTE1' });
  const second = page.getByRole('button', { name: 'Ações do cupom TESTE2' });
  await first.click();
  await page.getByRole('menuitem', { name: 'Excluir' }).click();
  const dialog = page.getByRole('dialog', { name: 'Excluir o cupom TESTE1?' });
  await expect(dialog).toBeVisible();
  await dialog.getByRole('button', { name: 'Voltar' }).click();
  await expect(dialog).toHaveCount(0);
  await expect(first).toBeFocused();
  await first.click();
  await expect(page.getByRole('menuitem', { name: 'Desativar' })).toBeFocused();
  await page.keyboard.press('Tab');
  await expect(second).toBeFocused();
  await second.click();
  await expect(page.getByRole('menuitem', { name: 'Desativar' })).toBeFocused();
  await page.keyboard.press('Shift+Tab');
  await expect(first).toBeFocused();
});

test('menu abre sem cobrir o gatilho próximo ao rodapé', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 700 });
  await setup(page);
  const button = page.getByRole('button', { name: 'Ações do cupom TESTE1' });
  await page.evaluate(() => { const spacer = document.createElement('div'); spacer.style.height = '1200px'; document.body.append(spacer); });
  await button.scrollIntoViewIfNeeded();
  await page.evaluate((el) => window.scrollBy(0, el.getBoundingClientRect().bottom - (window.innerHeight - 10)), await button.elementHandle());
  const before = await button.boundingBox();
  expect(before).not.toBeNull();
  await button.click();
  const menu = page.getByRole('menu');
  await expect(menu).toBeVisible();
  const after = await button.boundingBox();
  const popup = await menu.boundingBox();
  expect(after).not.toBeNull(); expect(popup).not.toBeNull();
  expect(popup!.y + popup!.height).toBeLessThanOrEqual(after!.y);
  expect(popup!.y).toBeGreaterThanOrEqual(0);
});


test('o menu do pacote preserva a ativação e o payload', async ({ page }) => {
  const writes = await setup(page);
  const row = page.getByRole('row').filter({ hasText: 'PACOTE' });
  await expect(row.getByRole('cell', { name: 'ativo', exact: true })).toBeVisible();
  await row.getByRole('button', { name: 'Ações do pacote PACOTE' }).click();
  await page.getByRole('menuitem', { name: 'Desativar' }).click();
  await expect.poll(() => writes.length).toBe(1);
  expect(writes[0]).toEqual({ path: '/api/admin/packages/p1', body: { active: false } });
});

for (const width of [390, 1400]) {
  test(`moderação permanece disponível no menu em ${width}px`, async ({ page }) => {
    await page.setViewportSize({ width, height: 900 });
    const writes = await setup(page);
    await page.goto('/admin/avaliacoes');
    const trigger = page.getByRole('button', { name: 'Moderação da avaliação de jogador' });
    await expect(trigger).toBeVisible();
    await trigger.click();
    await page.getByRole('menuitem', { name: 'Ocultar' }).click();
    await expect.poll(() => writes.length).toBe(1);
    expect(writes[0]).toEqual({ path: '/api/admin/feedback/f1', body: { hidden: true } });
  });
}


test('rolar a grade até ocultar a linha fecha seu menu', async ({ page }) => {
  await setup(page);
  const trigger = page.getByRole('button', { name: 'Ações do cupom TESTE1' });
  const grid = page.locator('.scrollable-grid').filter({ has: trigger });
  await trigger.click();
  await expect(page.getByRole('menuitem', { name: 'Excluir' })).toBeVisible();
  await grid.evaluate((node) => { node.scrollTop = node.scrollHeight; });
  await expect(trigger).toHaveAttribute('aria-expanded', 'false');
  await expect(page.getByRole('menu')).toHaveCount(0);
});
