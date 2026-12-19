import { expect, test } from '@playwright/test';
import { installMockApi, makeUserSession } from './fixtures/mockApi';
import { assertNotProduction } from './helpers/env';
for (const status of ['needs_resolution', 'completed'] as const) {
  test(`detalhes preservam recuperação e falha de preparação: ${status}`, async ({ page }) => {
    assertNotProduction('card-405-recuperacao');
    const reservation = { id: 'res-falha', code: 'RES-FALHA', status, mode: 'queue', minutes: 30, starts_at: '2026-12-01T15:00:00Z', ends_at: '2026-12-01T15:30:00Z', total_cents: 1500, game: { title: 'Jogo QA', slug: 'jogo-qa', cover_url: null }, console_name: 'PS5', cancellation_request: null, cancel_reason: null, resolution_notes: null, server_time: '2026-12-01T15:30:00Z' };
    const writes: string[] = [];
    await installMockApi(page, makeUserSession(), async ({ route, path, method }) => {
      if (path === '/api/me/reservations') { await route.fulfill({ json: [reservation] }); return true; }
      if (path === '/api/reservations/res-falha/waiting-room') { await route.fulfill({ json: { ...reservation, preparation: { status: 'failed', message: 'Falha ao preparar o console.' }, recovery: { minutes: 30, refund_cents: 1500 } } }); return true; }
      if (path === '/api/reservations/res-falha/recovery') { const game = { game_id: 'game', console_id: 'console', title: 'Jogo QA', starts_at: '2099-01-01T15:00:00Z', console: 'PS5' }; await route.fulfill({ json: { minutes: 30, refund_cents: 1500, same_game: game, other_games: [], suggestions: [game] } }); return true; }
      if (path === '/api/reservations/res-falha/platform-refund' && method === 'POST') { writes.push(path); await route.fulfill({ json: { status: 'completed', amount_cents: 1500 } }); return true; }
      if (path === '/api/reservations/res-falha/reschedule' && method === 'POST') { writes.push(path); await route.fulfill({ json: { reservation_id: 'nova', code: 'NOVA' } }); return true; }
      return false;
    });
    await page.goto('/sessoes');
    await page.getByRole('button', { name: 'Ações da reserva RES-FALHA' }).click();
    await page.getByRole('menuitem', { name: 'Detalhes', exact: true }).click();
    const dialog = page.getByRole('dialog', { name: 'Detalhes da reserva' });
    await expect(dialog.getByText('Falha ao preparar o console.')).toBeVisible();
    await expect(dialog.getByRole('link', { name: 'Abrir sala de espera' })).toHaveCount(0);
    const pill = dialog.locator('.pill').first();
    const card = dialog.locator('section').filter({ hasText: 'Tipo de reserva' });
    const actions = dialog.getByRole('link', { name: 'Abrir suporte' }).locator('..');
    const pillBox = (await pill.boundingBox())!;
    const cardBox = (await card.boundingBox())!;
    const actionsBox = (await actions.boundingBox())!;
    expect(pillBox.x).toBeCloseTo(cardBox.x, 0);
    expect(actionsBox.x).toBeCloseTo(cardBox.x, 0);
    expect(actionsBox.width).toBeCloseTo(cardBox.width, 0);
    expect(pillBox.width).toBeLessThan(cardBox.width);
    await expect(dialog.getByRole('link', { name: 'Abrir suporte' })).toHaveAttribute('href', '/suporte');
    await expect(dialog.getByRole('button', { name: /Remarcar Jogo QA/ })).toBeVisible();
    await expect(dialog.getByRole('button', { name: /Prefiro o estorno/ })).toBeVisible();
    if (status === 'needs_resolution') {
      await dialog.getByRole('button', { name: /Prefiro o estorno/ }).click();
      await expect(dialog.getByText(/Estorno de/)).toBeVisible();
      expect(writes).toEqual(['/api/reservations/res-falha/platform-refund']);
    } else {
      await dialog.getByRole('button', { name: /Remarcar Jogo QA/ }).click();
      await expect(page).toHaveURL(/\/sessoes\/nova$/, { timeout: 20000 });
      expect(writes).toEqual(['/api/reservations/res-falha/reschedule']);
    }
  });
}

test('detalhes permitem tentar novamente após falha da sala', async ({ page }) => {
  assertNotProduction('card-405-erro');
  const reservation = { id: 'res-erro', code: 'ERRO', status: 'completed', mode: 'queue', minutes: 10,
    starts_at: '2026-12-01T15:00:00Z', ends_at: '2026-12-01T15:10:00Z', total_cents: 500,
    game: { title: 'Jogo QA', slug: 'jogo-qa', cover_url: null }, console_name: 'PS5', cancellation_request: null };
  let available = false;
  await installMockApi(page, makeUserSession(), async ({ route, path }) => {
    if (path === '/api/me/reservations') { await route.fulfill({ json: [reservation] }); return true; }
    if (path === '/api/reservations/res-erro/waiting-room') {
      if (!available) await route.fulfill({ status: 503, json: { detail: 'Indisponível' } });
      else await route.fulfill({ json: reservation });
      return true;
    }
    return false;
  });
  await page.goto('/sessoes');
  await page.getByRole('button', { name: 'Ações da reserva ERRO' }).click();
  await page.getByRole('menuitem', { name: 'Detalhes', exact: true }).click();
  const dialog = page.getByRole('dialog', { name: 'Detalhes da reserva' });
  const retry = dialog.getByRole('button', { name: /tentar novamente/i });
  await expect(retry).toBeVisible();
  await expect(dialog.getByRole('link', { name: 'Abrir suporte' })).toHaveAttribute('href', '/suporte');
  available = true;
  await retry.click();
  await expect(dialog.getByText('Tipo de reserva')).toBeVisible();
});


test('sala de espera permanece um link funcional no menu da reserva', async ({ page }) => {
  assertNotProduction('card-405-link-sala');
  const reservation = { id: 'res-confirmada', code: 'CONFIRMADA', status: 'confirmed', mode: 'scheduled', minutes: 30,
    starts_at: '2026-12-01T15:00:00Z', ends_at: '2026-12-01T15:30:00Z', total_cents: 1500,
    game: { title: 'Jogo QA', slug: 'jogo-qa', cover_url: null }, console_name: 'PS5' };
  await installMockApi(page, makeUserSession(), async ({ route, path }) => {
    if (path === '/api/me/reservations') { await route.fulfill({ json: [reservation] }); return true; }
    return false;
  });
  await page.goto('/sessoes');
  await page.getByRole('button', { name: 'Ações da reserva CONFIRMADA' }).click();
  const link = page.getByRole('menuitem', { name: 'Sala de espera' });
  await expect(link).toHaveAttribute('href', '/sessoes/res-confirmada');
  await link.click();
  await expect(page).toHaveURL(/\/sessoes\/res-confirmada$/);
});
