import { devices, expect, test, type Page } from '@playwright/test';

// Card 400: Android/Chrome — tela de encerramento sem vazamento, alvos de toque de 44 px e cabeçalho sem rolagem horizontal.
test.use({ ...devices['Pixel 7'] });

const USER = { id: 'u1', full_name: 'Jogadora Com Nome Completo Bem Comprido', username: 'jogadora_nome_comprido_teste', roles: ['user'],
  status: 'active', email_verified: true, mfa_enabled: false, unread_notifications: 3, avatar_url: null };

async function mock(page: Page, endReason: string) {
  await page.route('**/api/**', (route) => {
    const path = new URL(route.request().url()).pathname;
    const now = new Date();
    const json = path === '/api/me/session' ? { authenticated: true, user: USER }
      : path === '/api/maintenance' ? { state: 'off' }
      : path === '/api/features' ? { signup_enabled: true, disabled_platforms: [] }
      : path === '/api/health' ? { status: 'ok', database: true, env: 'test' }
      : path === '/api/me/notifications' ? { items: [], unread: 0 }
      : path.endsWith('/sessions/layout') ? { id: 'layout', status: 'ended', game: 'Jogo de teste com um título comprido', slug: 'jogo', console: 'PS5-01',
          reservation_id: 'res1', remaining_seconds: 0, server_time: now.toISOString(), contract_ends_at: now.toISOString(), input_device: 'gamepad',
          simulated: false, metrics: null, end_reason: endReason, continued_by: null }
      : path.endsWith('/sessions/layout/feedback') ? { can_rate: true, feedback: null }
      : path.endsWith('/recovery') ? { minutes: 25, refund_cents: 1990, same_game: null, other_games: [], suggestions: [] }
      : [];
    return route.fulfill({ json });
  });
}

for (const vp of [{ width: 360, height: 800 }, { width: 393, height: 851 }, { width: 412, height: 915 }, { width: 915, height: 412 }]) {
  test(`card 400: encerramento da sessão cabe e tem toque de 44 px em ${vp.width}x${vp.height}`, async ({ page }) => {
    await page.setViewportSize(vp);
    await mock(page, 'failure');
    await page.goto('/jogar/layout');
    const card = page.locator('.session-over');
    await expect(card.getByRole('heading', { name: 'Sessão encerrada' })).toBeVisible();
    await expect(page.getByText('Como foi a sua partida?')).toBeVisible();

    // sem rolagem horizontal e nada fora do cartão de encerramento nem da tela
    expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBeLessThanOrEqual(0);
    const box = (await card.boundingBox())!;
    for (const el of await card.locator('form, a.btn, button.btn').all()) {
      const b = (await el.boundingBox())!;
      expect(b.x).toBeGreaterThanOrEqual(box.x - 1);
      expect(b.x + b.width).toBeLessThanOrEqual(box.x + box.width + 1);
    }
    const actions = await card.locator('a.btn').all();
    expect(actions.length).toBeGreaterThan(0);
    for (const el of actions) expect((await el.boundingBox())!.height).toBeGreaterThanOrEqual(44);
    const recovery = await page.locator('.recovery-panel button.btn').all();
    expect(recovery.length).toBeGreaterThan(0);
    for (const el of recovery) expect((await el.boundingBox())!.height).toBeGreaterThanOrEqual(44);
    // cada estrela é um alvo de pelo menos 44 px (e existem 5)
    const stars = await card.locator('form fieldset > div > *').all();
    expect(stars).toHaveLength(5);
    for (const el of stars) {
      const b = (await el.boundingBox())!;
      expect(b.width).toBeGreaterThanOrEqual(44);
      expect(b.height).toBeGreaterThanOrEqual(44);
    }
  });
}

test('card 400: cabeçalho logado com nome comprido não passa da tela e tem alvos de 44 px', async ({ page }) => {
  for (const width of [360, 393, 412]) {
    await page.setViewportSize({ width, height: 851 });
    await mock(page, 'time_up');
    await page.goto('/jogos');
    await expect(page.getByRole('button', { name: 'Abrir menu' })).toBeVisible();
    expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBeLessThanOrEqual(0);
    for (const loc of [page.getByRole('button', { name: 'Abrir menu' }), page.getByRole('link', { name: 'Favoritos' }), page.getByRole('link', { name: /^Notificações/ }), page.getByRole('link', { name: /^Perfil de/ })]) {
      const b = (await loc.boundingBox())!;
      expect(b.width).toBeGreaterThanOrEqual(44);
      expect(b.height).toBeGreaterThanOrEqual(44);
      expect(b.x + b.width).toBeLessThanOrEqual(width);
    }
  }
});

// O iOS (WebKit) não recebe os ajustes de Android; só dá para provar no projeto webkit.
test('card 400: iPhone não recebe os ajustes exclusivos de Android', async ({ browser, browserName }) => {
  test.skip(browserName !== 'webkit', 'precisa do WebKit real (-webkit-touch-callout)');
  const ctx = await browser.newContext({ ...devices['iPhone 13'] });
  const page = await ctx.newPage();
  await mock(page, 'time_up');
  await page.goto('/jogos');
  await expect(page.getByRole('button', { name: 'Abrir menu' })).toBeVisible();
  expect((await page.getByRole('button', { name: 'Abrir menu' }).boundingBox())!.width).toBeLessThan(44);
  await expect(page.locator('.user-chip > span:not(.avatar)')).toBeVisible();
  await ctx.close();
});

// A tela da sessão (gamepad) não pode ser engordada pelos ajustes de toque do card 400.
test('card 400: botões do gamepad da sessão ativa continuam com o tamanho original', async ({ page }) => {
  await page.addInitScript(() => { sessionStorage.setItem('lp_input_layout', 'fake'); });
  await page.route('**/api/**', (route) => {
    const path = new URL(route.request().url()).pathname; const now = new Date();
    const json = path === '/api/me/session' ? { authenticated: true, user: USER } : path === '/api/maintenance' ? { state: 'off' }
      : path.endsWith('/sessions/layout') ? { id: 'layout', status: 'active', game: 'Jogo', console: 'PS5-01', remaining_seconds: 3600, server_time: now.toISOString(),
          contract_ends_at: new Date(+now + 3600e3).toISOString(), input_device: 'gamepad', simulated: false, metrics: null, end_reason: null }
      : path.endsWith('/webrtc') ? { answer: { type: 'answer', sdp: 'v=0' } } : [];
    return route.fulfill({ json });
  });
  await page.goto('/jogar/layout');
  const help = page.getByRole('button', { name: 'Ajuda do controle' });
  await expect(help).toBeAttached();
  expect((await help.boundingBox())!.height).toBeLessThan(40);
});
