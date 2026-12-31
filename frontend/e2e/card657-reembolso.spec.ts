import { expect, test, type Page } from '@playwright/test';

/** Card 657: cancelamento, comprovante e listas de reembolso, com a API simulada. */
const user = { id: 'user-1', full_name: 'Jogador Teste', username: 'jogador', email: 'jogador@example.com', status: 'active',
  avatar_url: null, email_verified: true, roles: ['customer'], mfa_enabled: false, mfa_verified: false, has_password: true,
  unread_notifications: 0, marketing_opt_in: false, created_at: '2026-12-01T12:00:00Z' };

const room = (extra: Record<string, unknown>) => ({
  id: 'res-1', code: 'RES-0657', status: 'confirmed', mode: 'scheduled', minutes: 60, starts_at: '2026-12-01T18:00:00Z',
  ends_at: '2026-12-01T19:00:00Z', price_cents: 2000, discount_cents: 0, total_cents: 2000, hold_expires_at: null,
  created_at: '2026-12-01T10:00:00Z', cancel_reason: null, resolution_notes: null, server_time: '2026-12-01T17:00:00Z',
  game: { title: 'Jogo de Teste', slug: 'jogo-teste', cover_url: null }, console_name: 'PS5 01', queue: null, session: null,
  payment: null, cancellation_request: null, seconds_to_start: 3600, can_join: false, allocation_policy: '',
  console_ready: false, can_request_cancellation: true, refund_min_minutes: 120, within_withdrawal_window: false, ...extra });

const receipt = { id: 'rf-1', protocol: 'RB-2026-ABCDEF0123', status: 'completed', kind: 'cancellation', rule: 'Regra de teste.',
  amount_cents: 2000, paid_cents: 5000, earlier_cents: 1000, used_cents: 0, retained_cents: 2000, unrefunded_cents: 0,
  minutes_total: null, minutes_used: null, reservation_code: 'RES-0657', game_title: 'Jogo de Teste',
  starts_at: '2026-12-01T18:00:00Z', purchased_at: '2026-11-20T10:00:00Z', requested_at: '2026-12-01T17:00:00Z',
  completed_at: '2026-12-01T17:05:00Z', method: 'pix', provider: 'stripe', provider_environment: 'test',
  provider_refund_id: 're_teste', deadline_on: '2026-12-08', overdue: false };

async function mock(page: Page, routes: Record<string, unknown>) {
  await page.clock.install({ time: new Date('2026-12-01T17:00:00Z') });
  await page.route('https://speed.cloudflare.com/**', (route) => route.abort());
  await page.route('**/api/**', async (route) => {
    const path = new URL(route.request().url()).pathname.replace(/^\/api/, '');
    if (path === '/me/session') return route.fulfill({ json: { authenticated: true, user } });
    if (path === '/features') return route.fulfill({ json: { controls_menu_enabled: false, public_streams_enabled: false, disabled_platforms: [] } });
    if (path in routes) {
      const json = routes[path];
      return json === null ? route.fulfill({ status: 404, json: { detail: 'Not Found' } }) : route.fulfill({ json });
    }
    return route.fulfill({ json: [] });
  });
}

async function openCancel(page: Page) {
  await page.goto('/sessoes/res-1');
  await page.getByRole('button', { name: 'Pular' }).click({ timeout: 5000 }).catch(() => { /* aviso do controle não abriu */ });
  await page.getByText('Cancelar reserva ou pedir arrependimento (CDC)').click();
  await page.getByLabel(/Motivo/).fill('Imprevisto');
  await page.getByRole('button', { name: 'Solicitar cancelamento' }).click();
  return page.getByRole('dialog');
}

for (const width of [390, 1440]) {
  test(`com parte retida, só confirma depois do "Entendi" (${width})`, async ({ page }) => {
    await page.setViewportSize({ width, height: 900 });
    await mock(page, { '/reservations/res-1/waiting-room': room({
      refund_quote: { band: 'late', automatic: true, refund_cents: 1000, retained_cents: 1000, message: 'Metade fica retida.' } }) });
    const dialog = await openCancel(page);
    const values = dialog.getByRole('list', { name: 'Valores do cancelamento' }).getByRole('listitem');
    await expect(values).toHaveText([/Você pagou.*20,00/, /Volta para você.*10,00/, /Fica retido.*10,00/]);
    await expect(dialog.getByText(/mesmo que outra pessoa use o horário/)).toBeVisible();
    const confirm = dialog.getByRole('button', { name: /Cancelar e receber R\$\s*10,00/ });
    await expect(confirm).toBeDisabled();
    await dialog.getByRole('checkbox', { name: /Entendi que recebo/ }).check();
    await expect(confirm).toBeEnabled();
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth)).toBe(true);
  });
}

test('na análise da equipe não há quadro de valores e o prazo aparece', async ({ page }) => {
  await mock(page, { '/reservations/res-1/waiting-room': room({
    refund_quote: { band: 'manual', automatic: false, refund_cents: 0, retained_cents: 0, message: 'Vai para análise.' } }) });
  const dialog = await openCancel(page);
  await expect(dialog.getByText(/até 5 dias úteis.*nenhum valor é devolvido/)).toBeVisible();
  await expect(dialog.getByRole('list', { name: 'Valores do cancelamento' })).toHaveCount(0);
  await expect(page.getByText('Fica retido')).toHaveCount(0);
});

test('sem a rota na API, a lista de reembolsos some e o comprovante explica', async ({ page }) => {
  await mock(page, { '/me/refunds': null, '/me/refunds/rf-1': null });
  await page.goto('/pagamentos');
  await expect(page.getByRole('heading', { level: 1 })).toBeVisible();
  await expect(page.getByRole('region', { name: 'Comprovantes de reembolso' })).toHaveCount(0);
  await page.goto('/comprovantes/rf-1');
  await expect(page.getByRole('heading', { name: 'Comprovante indisponível' })).toBeVisible();
  await expect(page.getByText('Not Found')).toHaveCount(0);
});

test('comprovante com dois estornos fecha e imprime em texto escuro', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 900 });
  await mock(page, { '/me/refunds/rf-1': receipt });
  await page.goto('/comprovantes/rf-1');
  await expect(page.getByRole('listitem').filter({ hasText: 'Volta para você' })).toContainText('20,00');
  await expect(page.getByRole('listitem').filter({ hasText: 'Já devolvido antes' })).toContainText('10,00');
  await expect(page.getByRole('listitem').filter({ hasText: 'Fica retido' }).first()).toContainText('20,00');
  if (process.env.SHOTS) await page.screenshot({ path: `${process.env.SHOTS}/comprovante-390.png`, fullPage: true });
  await page.emulateMedia({ media: 'print' });
  await expect(page.getByRole('heading', { name: 'Comprovante de reembolso' })).toHaveCSS('color', 'rgb(17, 17, 17)');
  await expect(page.locator('body')).toHaveCSS('background-color', 'rgb(255, 255, 255)');
  await expect(page.locator('.test-mode:visible')).toHaveCount(0);
  if (process.env.SHOTS) await page.pdf({ path: `${process.env.SHOTS}/comprovante-impressao.pdf`, format: 'A4' });
});

test('falha da plataforma: cada escolha tem seu botão e os rótulos ficam à esquerda', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 900 });
  await mock(page, {
    '/reservations/res-1/waiting-room': room({ status: 'needs_resolution', can_request_cancellation: false,
      recovery: { minutes: 30, refund_cents: 1000 } }),
    '/reservations/res-1/recovery': { minutes: 30, refund_cents: 1000, same_game: null, other_games: [], suggestions: [
      { game_id: 'g', title: 'Jogo de Teste', starts_at: '2026-12-01T19:00:00Z', console: 'PS5 01', console_id: 'c' }] },
  });
  await page.goto('/sessoes/res-1');
  const blocks = page.locator('.recovery-block');
  await expect(blocks).toHaveCount(2);
  await expect(blocks.nth(0).getByRole('button')).toHaveText(/Receber estorno/);
  await expect(blocks.nth(1).getByRole('button')).toHaveText(/Remarcar/);
  await expect(blocks.nth(0).getByRole('listitem').first()).toHaveCSS('text-align', 'left');
  if (process.env.SHOTS) await page.screenshot({ path: `${process.env.SHOTS}/falha-390.png`, fullPage: true });
});
