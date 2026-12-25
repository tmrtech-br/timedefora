import { expect, test, type Page, type Route } from '@playwright/test';

const FEATURES = {
  sales_paused: false,
  sales_paused_reason: '',
  signup_enabled: true,
  google_login_enabled: false,
  queue_mode_enabled: true,
  scheduled_mode_enabled: true,
  coupons_enabled: false,
  keyboard_mouse_enabled: false,
  controls_menu_enabled: false,
  public_streams_enabled: false,
  support_tickets_enabled: true,
  share_button_enabled: false,
  disabled_platforms: [],
};

const ADMIN_USER = {
  id: 'admin-1',
  full_name: 'Admin Teste',
  username: 'adminteste',
  email: 'admin@example.com',
  status: 'active',
  avatar_url: null,
  email_verified: true,
  roles: ['admin'],
  mfa_enabled: true,
  mfa_verified: true,
  has_password: true,
  admin_mfa_required: false,
  permission_overrides: {},
  unread_notifications: 0,
  marketing_opt_in: false,
  created_at: '2026-01-01T00:00:00Z',
};

function json(route: Route, body: unknown, status = 200) {
  return route.fulfill({
    status,
    contentType: 'application/json',
    body: JSON.stringify(body),
  });
}

function makeGames() {
  return [
    {
      game_id: 'g-1',
      title: 'Jogo Um',
      slug: 'jogo-um',
      steps: ['cross'],
      images: {},
      updated_at: null,
      title_id: null,
      title_name: null,
      settle_seconds: null,
      evidence_png: null,
      detected_at: null,
    },
    {
      game_id: 'g-2',
      title: 'Jogo Dois',
      slug: 'jogo-dois',
      steps: ['cross', 'wait:2'],
      images: {},
      updated_at: null,
      title_id: 'CUSA05904',
      title_name: 'Jogo Dois',
      settle_seconds: null,
      evidence_png: null,
      detected_at: null,
    },
    {
      game_id: 'g-3',
      title: 'Jogo Tres',
      slug: 'jogo-tres',
      steps: [],
      images: {},
      updated_at: null,
      title_id: null,
      title_name: null,
      settle_seconds: null,
      evidence_png: null,
      detected_at: null,
    },
  ];
}

async function mockAdminApi(
  page: Page,
  handler: (path: string, method: string, route: Route) => Promise<boolean> | boolean,
  games = makeGames(),
) {
  await page.route('**/api/**', async (route) => {
    const req = route.request();
    const path = new URL(req.url()).pathname;
    const method = req.method().toUpperCase();

    if (path === '/api/maintenance') return json(route, { state: 'off' });
    if (path === '/api/health') return json(route, { payment_provider: 'mercadopago', payments_simulated: true });
    if (path === '/api/features') return json(route, FEATURES);
    if (path === '/api/me/session') return json(route, { authenticated: true, user: ADMIN_USER });
    if (path === '/api/admin/owner-reviews') return json(route, []);
    if (path === '/api/admin/consoles') {
      return json(route, [{ id: 'c-ps5', code: 'PS5-01', name: 'PS5 Sala', platform_code: 'PS5', owner_user_id: null }]);
    }
    if (path === '/api/admin/consoles/c-ps5/launch-scripts' && method === 'GET') {
      return json(route, {
        console: { id: 'c-ps5', name: 'PS5 Sala', platform_code: 'PS5' },
        games,
        agent_ready: true,
        buttons: ['cross', 'ps'],
        psn_online_id: 'conta_teste',
      });
    }

    if (await handler(path, method, route)) return;
    return json(route, {});
  });
}

test.describe('MEL-0065: rolagem de cartões e bloqueio de 30 s em LaunchScripts', () => {
  test('limita a 2 cartões visíveis com rolagem vertical por teclado e sem rolagem lateral em 320px', async ({ page }) => {
    await mockAdminApi(page, () => false);

    await page.goto('/admin/roteiros');
    await page.getByLabel('Console', { exact: true }).selectOption('c-ps5');

    const list = page.locator('.launch-games-list');
    await expect(list).toHaveAttribute('data-scrollable', 'true');
    await expect(list).toHaveAttribute('tabindex', '0');

    const cards = list.locator('.launch-opening');
    await expect(cards).toHaveCount(3);

    const metrics = await list.evaluate((el) => ({
      scrollHeight: el.scrollHeight,
      clientHeight: el.clientHeight,
      scrollWidth: el.scrollWidth,
      clientWidth: el.clientWidth,
    }));
    expect(metrics.scrollHeight).toBeGreaterThan(metrics.clientHeight);
    expect(metrics.scrollWidth).toBeLessThanOrEqual(metrics.clientWidth);

    const listBox = await list.boundingBox();
    const card2Box = await cards.nth(1).boundingBox();
    const card3Box = await cards.nth(2).boundingBox();
    expect(listBox).not.toBeNull();
    expect(card2Box).not.toBeNull();
    expect(card3Box).not.toBeNull();
    expect(card2Box!.y + card2Box!.height).toBeLessThanOrEqual(listBox!.y + listBox!.height + 1);
    expect(card3Box!.y).toBeGreaterThanOrEqual(listBox!.y + listBox!.height - 1);

    await list.focus();
    await page.keyboard.press('PageDown');
    await expect.poll(() => list.evaluate((el) => el.scrollTop)).toBeGreaterThan(0);

    await page.setViewportSize({ width: 320, height: 720 });
    const mobileMetrics = await page.evaluate(() => {
      const listEl = document.querySelector('.launch-games-list');
      return {
        docOverflow: document.documentElement.scrollWidth > document.documentElement.clientWidth,
        listOverflow: listEl ? listEl.scrollWidth > listEl.clientWidth : true,
      };
    });
    expect(mobileMetrics.docOverflow).toBe(false);
    expect(mobileMetrics.listOverflow).toBe(false);
  });

  for (const [width, height] of [[320, 720], [360, 640], [390, 844], [820, 1180], [844, 390], [1440, 900]]) {
    test(`lista de roteiros sem rolagem lateral em ${width}x${height}`, async ({ page }) => {
      await page.setViewportSize({ width, height });
      await mockAdminApi(page, () => false);
      await page.goto('/admin/roteiros');
      await page.getByLabel('Console', { exact: true }).selectOption('c-ps5');
      const list = page.locator('.launch-games-list');
      await expect(list.locator('.launch-opening')).toHaveCount(3);
      expect(await list.evaluate((el) => el.scrollWidth - el.clientWidth)).toBeLessThanOrEqual(0);
      expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBeLessThanOrEqual(0);
    });
  }

  test('bloqueia todos os jogos durante execução e por 30 s após término (sucesso e falha)', async ({ page }) => {
    await page.clock.install();
    let testStatus: { ok: boolean; message: string; state: string; data: Record<string, unknown> } = {
      ok: false,
      message: 'Conectando…',
      state: 'connecting',
      data: {},
    };

    const games = makeGames();
    games[1].detected_at = '2026-12-01T12:00:00Z';
    await mockAdminApi(page, async (path, method, route) => {
      if (path === '/api/admin/consoles/c-ps5/launch-scripts/g-1/detect' && method === 'POST') {
        await json(route, { ok: false, message: 'Conectando…', state: 'connecting', data: {} });
        return true;
      }
      if (path === '/api/admin/consoles/c-ps5/launch-test' && method === 'GET') {
        await json(route, testStatus);
        return true;
      }
      if (path === '/api/admin/consoles/c-ps5/launch-scripts/g-2/test' && method === 'POST') {
        await json(route, { ok: false, message: 'Falha ao testar abertura', state: 'error', data: {} });
        return true;
      }
      return false;
    }, games);

    await page.goto('/admin/roteiros');
    await page.getByLabel('Console', { exact: true }).selectOption('c-ps5');

    const cards = page.locator('.launch-opening');
    const card1 = cards.nth(0);
    const card2 = cards.nth(1);
    const card3 = cards.nth(2);

    await card1.getByRole('button', { name: 'Reconhecer jogo' }).click();
    await page.getByRole('dialog').getByRole('button', { name: /Fechar/ }).click();

    await expect(card1.getByRole('button', { name: 'Reconhecendo…' })).toBeDisabled();
    await expect(card1.getByRole('button', { name: 'Testar abertura' })).toBeDisabled();
    await expect(card2.getByRole('button', { name: 'Reconhecer de novo' })).toBeDisabled();
    await expect(card2.getByRole('button', { name: 'Testar abertura' })).toBeDisabled();
    await expect(card3.getByRole('button', { name: 'Reconhecer jogo' })).toBeDisabled();

    testStatus = { ok: true, message: 'Concluído', state: 'done', data: {} };
    await page.clock.runFor(2000);

    const cooldownBanner = page.locator('.launch-cooldown');
    await expect(cooldownBanner).toHaveText('Aguarde 30 s para o próximo reconhecimento');
    await expect(card1.getByRole('button', { name: 'Reconhecer jogo' })).toBeDisabled();
    await expect(card2.getByRole('button', { name: 'Reconhecer de novo' })).toBeDisabled();
    await expect(card2.getByRole('button', { name: 'Testar abertura' })).toBeDisabled();
    await expect(card3.getByRole('button', { name: 'Reconhecer jogo' })).toBeDisabled();

    await page.clock.runFor(10_000);
    await expect(cooldownBanner).toHaveText('Aguarde 20 s para o próximo reconhecimento');

    await page.clock.runFor(20_000);
    await expect(cooldownBanner).toHaveCount(0);
    await expect(card2.getByRole('button', { name: 'Testar abertura' })).toBeEnabled();

    await card2.getByRole('button', { name: 'Testar abertura' }).click();
    await page.getByRole('dialog').getByRole('button', { name: 'Fechar' }).click();

    await expect(cooldownBanner).toHaveText('Aguarde 30 s para o próximo reconhecimento');
    await expect(card1.getByRole('button', { name: 'Reconhecer jogo' })).toBeDisabled();
    await expect(card2.getByRole('button', { name: 'Testar abertura' })).toBeDisabled();
    await expect(card3.getByRole('button', { name: 'Reconhecer jogo' })).toBeDisabled();

    await page.clock.runFor(30_000);
    await expect(cooldownBanner).toHaveCount(0);
    await expect(card1.getByRole('button', { name: 'Reconhecer jogo' })).toBeEnabled();
    await expect(card2.getByRole('button', { name: 'Testar abertura' })).toBeEnabled();
    await expect(card3.getByRole('button', { name: 'Reconhecer jogo' })).toBeEnabled();
  });
});
