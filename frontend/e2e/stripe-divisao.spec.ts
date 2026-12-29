import { expect, test } from '@playwright/test';
import { installMockApi } from './fixtures/mockApi';

const empty = { held: [], stuck: [], batch_failures: [], debts: [], reversals: [], divergences: [], excess: [], accounts: [] };
const me = { authenticated: true, user: { id: 'a', username: 'chefe', roles: ['superadmin'], mfa_enabled: true, mfa_verified: true, permission_overrides: {} } };
const sale = { payment_id: 'p1', reservation_code: 'R-TESTE', total_cents: 900, refunded_cents: 0, owner_cents: 300, streamer_cents: 100,
  platform_cents: 500, excess_cents: 0, divergences: [], owner_username: 'dono', streamer_username: 'fulana', hold: null, eligible: true, transfers: [] as unknown[] };

test('mostra a divisão, confirma e transfere uma vez; cabe no celular', async ({ page }) => {
  let posts = 0;
  await installMockApi(page, me, async ({ route, path }) => {
    if (path === '/api/admin/stripe-splits') {
      await route.fulfill({ json: [posts ? { ...sale, transfers: [{ status: 'created', amount_cents: 300, reason: null }, { status: 'created', amount_cents: 100, reason: null }] } : sale] });
      return true;
    }
    if (path === '/api/admin/stripe-splits/p1/transfer') { posts += 1; await route.fulfill({ json: { results: [{ status: 'created' }] } }); return true; }
    if (path === '/api/admin/stripe-batches') { await route.fulfill({ json: [] }); return true; }
    if (path === '/api/admin/stripe-reconciliation') { await route.fulfill({ json: empty }); return true; }
    if (path === '/api/admin/stripe-accounts') { await route.fulfill({ json: { configured: false, items: [] } }); return true; }
    if (path.startsWith('/api/admin/owner-payouts')) { await route.fulfill({ json: [] }); return true; }
    return false;
  });
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto('/admin/repasses');
  await expect(page.getByText('R-TESTE')).toBeVisible();
  await expect(page.getByText('Pronta para transferir')).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
  await page.screenshot({ path: 'test-results/card597-divisao-390.png', fullPage: true });
  await page.getByRole('button', { name: 'Transferir', exact: true }).click();
  expect(posts).toBe(0);                               // pede confirmação e motivo
  const confirm = page.getByRole('dialog').getByRole('button', { name: 'Confirmar transferência' });
  await expect(confirm).toBeDisabled();
  await page.getByRole('dialog').getByRole('textbox').fill('Repasse conferido');
  await confirm.click();
  await expect(page.getByText(/Transferido/).first()).toBeVisible();
  await expect(page.getByRole('button', { name: 'Transferir', exact: true })).toHaveCount(0);
  expect(posts).toBe(1);
});

test('conciliação: pendências, conferência parcial e relatório do lote no celular', async ({ page }) => {
  await installMockApi(page, me, async ({ route, path }) => {
    const json = async (body: unknown) => { await route.fulfill({ json: body }); return true; };
    if (path === '/api/admin/stripe-reconciliation') return json({ ...empty, debts: [{ username: 'fulana', cents: 300 }] });
    if (path === '/api/admin/stripe-reconciliation/stripe') {
      return json({ checked_at: '2026-12-28T13:00:00Z', days: 30, available_cents: 500, pending_cents: 70, payouts: [], account_failures: [], differences: [], waiting: 0, partial: true });
    }
    if (path === '/api/admin/stripe-splits') return json([sale]);
    if (path === '/api/admin/stripe-batches') return json([{ id: 'b1', has_report: true, slot: '2026-12-28T13:00:00Z', finished_at: '2026-12-28T13:05:00Z', sent: 1, held: 0, failed: 0 }]);
    if (path === '/api/admin/stripe-batches/b1/report') {
      return json({ slot: '2026-12-28T13:00:00Z', finished_at: '2026-12-28T13:05:00Z', sales: [{ reservation_code: 'R-LOTE', status: 'sent', reason: null }],
        people: [{ username: 'fulana', sent_cents: 100, sales: 1, offset_cents: 0, held_cents: 0, reasons: [] }],
        totals: { sales_sent: 1, sales_held: 0, sales_failed: 0, sent_cents: 100, offset_cents: 0, held_cents: 0 } });
    }
    if (path === '/api/admin/stripe-accounts') return json({ configured: false, items: [] });
    if (path.startsWith('/api/admin/owner-payouts')) return json([]);
    return false;
  });
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto('/admin/repasses');
  await page.getByText('Dívidas em aberto (1)').click();
  await expect(page.locator('details').getByRole('row').filter({ hasText: 'fulana' }).getByRole('cell', { name: /R\$\s*3,00/ })).toBeVisible();
  await page.getByRole('button', { name: 'Conferir no Stripe' }).click();
  await expect(page.getByText(/Conferência parcial/)).toBeVisible();
  await expect(page.getByText('Nenhuma diferença na parte conferida.')).toBeVisible();
  await page.getByRole('button', { name: /Ver relatório de/ }).click();
  await expect(page.getByRole('dialog').getByText(/R-LOTE: enviada/)).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
});

test('conciliação: divergências e depósitos em grade, com rolagem e páginas', async ({ page }) => {
  const differences = Array.from({ length: 23 }, (_, i) => ({ kind: 'sem_registro', transfer_id: `tr_${i + 1}`, reservation_code: null, system_cents: null, stripe_cents: 300 }));
  await installMockApi(page, me, async ({ route, path }) => {
    const json = async (body: unknown) => { await route.fulfill({ json: body }); return true; };
    if (path === '/api/admin/stripe-reconciliation') return json(empty);
    if (path === '/api/admin/stripe-reconciliation/stripe') {
      return json({ checked_at: '2026-12-28T13:00:00Z', days: 30, available_cents: 500, pending_cents: 70, account_failures: [], differences, waiting: 0, partial: false,
        payouts: [{ amount_cents: 1200, status: 'paid', arrival_date: null, failure: null }] });
    }
    if (path === '/api/admin/stripe-splits' || path === '/api/admin/stripe-batches') return json([]);
    if (path === '/api/admin/stripe-accounts') return json({ configured: false, items: [] });
    if (path.startsWith('/api/admin/owner-payouts')) return json([]);
    return false;
  });
  await page.goto('/admin/repasses');
  const card = page.locator('section.card', { has: page.getByRole('heading', { name: 'Conciliação Stripe (teste)' }) });
  await expect(card.getByText('Nenhuma pendência registrada no sistema.')).toBeVisible();
  await card.getByRole('button', { name: 'Conferir no Stripe' }).click();
  const grid = card.getByRole('table').first();
  await expect(grid.getByRole('columnheader')).toHaveText(['Tipo da divergência', 'Transferência', 'Reserva', 'Valor no Stripe', 'Valor no sistema']);
  await expect(grid.locator('tbody tr')).toHaveCount(20);
  await expect(card.getByRole('listitem')).toHaveCount(0);
  // a altura para na 10ª linha; o resto da página rola dentro da grade
  const box = grid.locator('..');
  await expect.poll(() => box.evaluate((el) => el.scrollHeight > el.clientHeight)).toBe(true);
  await box.evaluate((el) => { el.scrollTop = el.scrollHeight; });
  await expect(card.getByText('Mostrando 1–20 de 23')).toBeVisible();
  await card.getByRole('button', { name: 'Próxima' }).first().click();
  await expect(grid.locator('tbody tr')).toHaveCount(3);
  await expect(grid.getByRole('cell', { name: 'tr_23' })).toBeVisible();
  expect(await box.evaluate((el) => el.scrollTop)).toBe(0);      // página nova começa no topo
  await expect(card.getByRole('table').filter({ hasText: 'Chegada' }).getByRole('cell', { name: /R\$\s*12,00/ })).toBeVisible();
  await page.setViewportSize({ width: 390, height: 844 });
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
});
