import { expect, test, type Locator, type Page, type Route } from '@playwright/test';
import { installMockApi, makeUserSession } from './fixtures/mockApi';
import { assertNotProduction } from './helpers/env';

// Card 506, P1.4: ações de dinheiro mostram o giro no próprio botão. Tudo mockado: nenhum pagamento sai daqui.
test.beforeEach(() => assertNotProduction('card506-dinheiro'));

const at = (minutes: number) => new Date(Date.now() + minutes * 60_000).toISOString();

async function slow(route: Route, posts: string[], json: unknown = { ok: true }) {
  posts.push(new URL(route.request().url()).pathname);
  await new Promise((resolve) => setTimeout(resolve, 2000));
  await route.fulfill({ json });
}

async function spins(button: Locator, label: string) {
  await expect(button).toHaveAttribute('aria-busy', 'true');
  await expect(button.getByText(label)).toBeAttached();
  await expect(button.locator('[data-spinner]')).toBeVisible();
  await expect(button).toBeDisabled();
}

async function recovery(page: Page, posts: string[]) {
  const room = { id: 'sala', code: 'LP-1', status: 'needs_resolution', recovery: true, mode: 'scheduled', minutes: 60, starts_at: at(-90), ends_at: at(-30),
    server_time: at(0), seconds_to_start: 0, can_join: false, console_ready: false, total_cents: 2400, discount_cents: 0,
    game: { title: 'Jogo', slug: 'jogo', cover_url: null }, console_name: 'PS5', console_id: 'c1', allocation_policy: '',
    public_queue: [], session: null, cancellation_request: null };
  const options = { minutes: 60, refund_cents: 2400, same_game: null, other_games: [], suggestions: [
    { game_id: 'g1', title: 'Jogo', starts_at: at(120), console: 'PS5', console_id: 'c1' }] };
  await installMockApi(page, makeUserSession(), async ({ route, path, method }) => {
    if (path === '/api/reservations/sala/waiting-room') { await route.fulfill({ json: room }); return true; }
    if (path === '/api/reservations/sala/recovery') { await route.fulfill({ json: options }); return true; }
    if (method === 'POST' && /\/(platform-refund|reschedule)$/.test(path)) { void slow(route, posts, { status: 'completed', amount_cents: 2400, reservation_id: 'sala', code: 'LP-1' }); return true; }
    return false;
  });
  await page.goto('/sessoes/sala');
}

test('estorno via Pix: só o botão do estorno gira', async ({ page }) => {
  const posts: string[] = [];
  await recovery(page, posts);
  const refund = page.getByRole('button', { name: /estorno de|Solicitando estorno/ });
  await refund.click();
  await spins(refund, 'Solicitando estorno…');
  await expect(page.getByRole('button', { name: /^Remarcar/ })).not.toHaveAttribute('aria-busy', 'true');
  await expect.poll(() => posts).toEqual(['/api/reservations/sala/platform-refund']);
});

test('remarcar: só o horário escolhido gira', async ({ page }) => {
  const posts: string[] = [];
  await recovery(page, posts);
  const move = page.getByRole('button', { name: /^(Remarcar|Remarcando)/ });
  await move.click();
  await spins(move, 'Remarcando…');
  await expect(page.getByRole('button', { name: /estorno de/ })).not.toHaveAttribute('aria-busy', 'true');
  await expect.poll(() => posts).toEqual(['/api/reservations/sala/reschedule']);
});

test('cancelar reserva provisória no checkout: o botão gira', async ({ page }) => {
  const posts: string[] = [];
  const reservation = { id: 'r1', code: 'LP-1', status: 'pending_payment', mode: 'scheduled', minutes: 10, starts_at: at(60), ends_at: at(70),
    server_time: at(0), hold_expires_at: at(5), price_cents: 1000, discount_cents: 0, total_cents: 1000,
    game: { title: 'Jogo', slug: 'jogo', cover_url: null }, console_name: 'PS5', payment: null };
  await installMockApi(page, makeUserSession(), async ({ route, path, method }) => {
    if (method === 'POST' && path === '/api/reservations/r1/cancel') { void slow(route, posts); return true; }
    if (path === '/api/reservations/r1') { await route.fulfill({ json: reservation }); return true; }
    return false;
  });
  await page.goto('/checkout/r1');
  const cancel = page.getByRole('button', { name: /^(Cancelar reserva provisória|Cancelando)/ });
  await cancel.click();
  await page.getByRole('button', { name: 'Cancelar reserva', exact: true }).click();
  await spins(cancel, 'Cancelando…');
  await expect.poll(() => posts).toEqual(['/api/reservations/r1/cancel']);
});

test('decisão de apuração de repasse: o botão de confirmar gira', async ({ page }) => {
  const posts: string[] = [];
  const review = { id: 's1', reservation_code: 'LP-1', owner_username: 'dono', owner_cents: 800, origin: 'coupon', hold_reason: 'Cupom',
    status: 'held', can_release: true, can_reject: true, release_block_reason: null, reject_block_reason: null };
  await installMockApi(page, makeUserSession(['superadmin']), async ({ route, path, method }) => {
    if (method === 'POST' && path.startsWith('/api/admin/owner-payouts/review/')) { void slow(route, posts); return true; }
    if (path === '/api/admin/owner-payouts/review') { await route.fulfill({ json: [review] }); return true; }
    return false;
  });
  await page.goto('/admin/repasses');
  await page.getByRole('button', { name: 'Liberar', exact: true }).click();
  await page.getByLabel('Motivo da decisão').fill('teste automatizado');
  const confirm = page.getByRole('button', { name: /^(Confirmar liberação|Confirmando)/ });
  await confirm.click();
  await spins(confirm, 'Confirmando…');
  await expect.poll(() => posts.length).toBe(1);
});

const streamer = { id: 'st1', name: 'Canal', status: 'active', platforms: [], commission_bps: 1000, available_cents: 500, receivable_cents: 500,
  held_cents: 0, paid_cents: 0, pix_key: 'pix@example.test', coupon_code: null, has_active_coupon: false, email_sent: false, coupons: [], commissions: [], payouts: [], coupons_used: 0, coupons_available: 0 };

async function streamers(page: Page, posts: string[]) {
  const held = { id: 'h1', streamer_name: 'Canal', reservation_code: 'LP-9', game: 'Jogo', amount_cents: 100, hold_reason: 'Teste', version: 1 };
  await installMockApi(page, makeUserSession(['superadmin']), async ({ route, path, method }) => {
    if (method === 'POST' && path.startsWith('/api/admin/streamers/')) { void slow(route, posts); return true; }
    if (path === '/api/admin/streamers/commissions/review') { await route.fulfill({ json: [held] }); return true; }
    if (path === '/api/admin/streamers/owner-accounts') { await route.fulfill({ json: [] }); return true; }
    if (path === '/api/admin/streamers/st1') { await route.fulfill({ json: streamer }); return true; }
    if (path === '/api/admin/streamers') { await route.fulfill({ json: { items: [streamer], total: 1, totals: null } }); return true; }
    return false;
  });
  await page.goto('/admin/streamers');
}

test('repasse do streamer: o botão gira', async ({ page }) => {
  const posts: string[] = [];
  await streamers(page, posts);
  await page.getByRole('button', { name: 'Ações de Canal' }).click();
  await page.getByRole('menuitem', { name: 'Ver' }).click();
  await page.getByRole('button', { name: 'Registrar repasse Pix' }).click();
  const paid = page.getByRole('button', { name: /^(Marcar como pago|Registrando)/ });
  await paid.click();
  await spins(paid, 'Registrando…');
  await expect.poll(() => posts).toEqual(['/api/admin/streamers/st1/payouts']);
});

for (const [item, confirm, action] of [['Liberar', 'Liberar', 'release'], ['Rejeitar', 'Rejeitar', 'reject']] as const) {
  test(`comissão retida (${item}): o menu da linha gira durante o envio`, async ({ page }) => {
    const posts: string[] = [];
    await streamers(page, posts);
    const menu = page.getByRole('button', { name: 'Decidir comissão LP-9' });
    await menu.click();
    await page.getByRole('menuitem', { name: item }).click();
    await page.getByLabel('Motivo').fill('teste automatizado');
    await page.getByRole('dialog').getByRole('button', { name: confirm, exact: true }).click();
    await expect(page.getByRole('status', { name: 'Salvando…' })).toBeVisible();
    await expect(menu).toHaveAttribute('aria-busy', 'true');
    await expect.poll(() => posts).toEqual([`/api/admin/streamers/commissions/h1/${action}`]);
  });
}

test('duas comissões em voo: as duas linhas seguem ocupadas', async ({ page }) => {
  const posts: string[] = [];
  const held = ['h1', 'h2'].map((id, index) => ({ id, streamer_name: 'Canal', reservation_code: `LP-${index + 1}`, game: 'Jogo', amount_cents: 100, hold_reason: 'Teste', version: 1 }));
  await streamers(page, posts);
  await page.route('**/api/admin/streamers/commissions/review', (route) => route.fulfill({ json: held }));
  await page.reload();
  for (const code of ['LP-1', 'LP-2']) {
    await page.getByRole('button', { name: `Decidir comissão ${code}` }).click();
    await page.getByRole('menuitem', { name: 'Liberar' }).click();
    await page.getByLabel('Motivo').fill('teste automatizado');
    await page.getByRole('dialog').getByRole('button', { name: 'Liberar', exact: true }).click();
  }
  for (const code of ['LP-1', 'LP-2']) {
    const menu = page.getByRole('button', { name: `Decidir comissão ${code}` });
    await expect(menu).toHaveAttribute('aria-busy', 'true', { timeout: 500 });
    await expect(menu).toBeDisabled({ timeout: 500 });
  }
  await expect.poll(() => posts.length).toBe(2);
});
