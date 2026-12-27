/** Card 576 (Passo 2): A17 residual, A28 em 844x390, R1-R4 e Excluir danger em Jogos. API mockada. */
import { expect, test, type Locator, type Page } from '@playwright/test';
import { installMockApi, makeUserSession } from './fixtures/mockApi';

const NOW = new Date('2026-12-27T15:00:00-03:00');
const OVERVIEW = {
  period: '2026-12',
  view: 'test',
  kpis: {
    revenue_today: 1200,
    revenue_month: 5400,
    minutes_sold_month: 180,
    consoles_total: 2,
    consoles_available: 2,
    consoles_busy: 1,
    consoles_maintenance: 0,
    consoles_offline: 0,
    sessions_active: 1,
    queue_waiting: 0,
    users_total: 10,
    users_online: 2,
    payments_pending: 2,
    incidents_open: 1,
    deliveries_failed: 1,
    reservations_needing_resolution: 1,
    cancellation_requests_open: 1,
  },
  utilization_month: [{ name: 'Sala 1', minutes: 120 }],
  top_games_month: [{ title: 'Halo Infinite', reservations: 3, revenue_cents: 5400 }],
  alerts: [],
  daily: [{ day: '2026-12-27', revenue_cents: 5400, reservations: 3, minutes: 180 }],
  previous_revenue_month: 4000,
};

async function openAdmin(page: Page, url: string, data: Record<string, unknown>, roles = ['superadmin']) {
  await installMockApi(page, makeUserSession(roles), ({ route, path, method }) => {
    if (method !== 'GET') return false;
    if (path === '/api/health') {
      route.fulfill({ json: { status: 'ok', payments_simulated: true } });
      return true;
    }
    if (!path.startsWith('/api/admin/')) return false;
    const key = Object.keys(data).find((k) => path === k || path.endsWith(k));
    route.fulfill({ json: key ? data[key] : [] });
    return true;
  });
  await page.goto(url);
}

async function boxOf(locator: Locator) {
  const box = await locator.boundingBox();
  expect(box).not.toBeNull();
  return box!;
}

test('A17: Consoles, Jogos, Preços, Sessões e Parâmetros sem códigos internos crus', async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  const xboxConsole = {
    id: 'c1', code: 'XBX-01', name: 'Xbox Sala', platform_code: 'XBOX_SERIES', status: 'online', is_published: true,
    model: 'Series X', serial_number: null, location: 'Sala', description: '',
    connection: { method: 'hdmi_capture', method_label: 'Placa de captura HDMI', connection_status: 'online', agent_id: 'a1', validated_at: null },
    tests: [], last_health: null, current_assignment: null, current_assignments: [], active_session: null, pairing: null,
  };
  await openAdmin(page, '/admin/consoles', {
    '/api/admin/consoles': [xboxConsole],
    '/api/admin/consoles/c1': xboxConsole,
    '/api/admin/connection-methods': [],
    '/api/admin/agents': [],
    '/api/admin/psn-accounts': [],
    '/api/admin/capture-devices': [],
    '/api/admin/control-adapters': [],
    '/api/admin/assignments': [],
  });
  await page.getByRole('button', { name: 'Novo cadastro' }).click();
  const platformSelect = page.getByLabel(/^Tipo de console/);
  await expect(platformSelect.locator('option[value="XBOX_SERIES"]')).toHaveText('Xbox Series');
  await expect(platformSelect.locator('option[value="XBOX_ONE"]')).toHaveText('Xbox One');
  await expect(platformSelect.locator('option[value="SWITCH"]')).toHaveText('Nintendo Switch');
  await page.getByRole('button', { name: 'Fechar' }).click();

  await page.getByRole('button', { name: 'Ações de Xbox Sala' }).click();
  await page.getByRole('menuitem', { name: 'Editar' }).click();
  await expect(page.getByText('XBX-01 · Xbox Series')).toBeVisible();
  await expect(page.getByText(/XBOX_SERIES/)).toHaveCount(0);

  const game = {
    id: 'g1', slug: 'halo', title: 'Halo Infinite', status: 'published', commercial_license_status: 'authorized',
    platform_codes: ['XBOX_SERIES', 'SWITCH'], genres: ['Ação'], console_names: ['Xbox Sala'], owner_names: [],
    is_demo: false, is_coming_soon: false, min_minutes: 10, max_minutes: 120,
  };
  await openAdmin(page, '/admin/jogos', { '/api/admin/games': [game], '/api/admin/games/title-catalog/status': { last_sync_at: null, complete: null } });
  await expect(page.getByRole('cell', { name: 'Xbox Series, Nintendo Switch' })).toBeVisible();
  await expect(page.getByText(/XBOX_SERIES|SWITCH/)).toHaveCount(0);
  await page.getByRole('button', { name: 'Novo cadastro' }).click();
  const newGameDialog = page.getByRole('dialog', { name: 'Novo jogo' });
  await newGameDialog.getByRole('button', { name: 'Plataformas' }).click();
  await expect(newGameDialog.getByRole('option', { name: 'Xbox Series' })).toBeVisible();
  await expect(newGameDialog.getByRole('option', { name: 'Nintendo Switch' })).toBeVisible();
  await newGameDialog.getByRole('button', { name: 'Fechar' }).click();

  await openAdmin(page, '/admin/precos', {
    '/api/admin/packages/owner-rates': { per_minute_cents: 0, rates: [] },
    '/api/admin/packages': [{ id: 'p1', name: 'Hora Xbox', minutes: 60, price_cents: 1500, platform_code: 'XBOX_SERIES', active: true }],
    '/api/admin/games': [game],
    '/api/admin/coupons': [],
  });
  await expect(page.getByRole('cell', { name: 'Xbox Series' })).toBeVisible();
  await page.getByRole('button', { name: 'Novo cadastro' }).first().click();
  const pkgPlatform = page.getByLabel('Plataforma (opcional)');
  await expect(pkgPlatform.locator('option[value="XBOX_SERIES"]')).toHaveText('Xbox Series');
  await expect(pkgPlatform.locator('option[value="SWITCH"]')).toHaveText('Nintendo Switch');

  await openAdmin(page, '/admin/sessoes', {
    '/api/admin/sessions': [{
      id: 's1', reservation_id: 'r1', code: 'LP-100', username: 'joao', title: 'Astro Bot', console_name: 'PS5 1',
      contract_ends_at: '2026-12-27T19:00:00Z', input_device: 'gamepad', adapter_method: 'remote_play_native',
    }],
    '/api/admin/incidents/ai-status': { enabled: false },
  });
  await expect(page.getByRole('cell', { name: 'Remote Play nativo' })).toBeVisible();
  await expect(page.getByText('remote_play_native')).toHaveCount(0);

  await openAdmin(page, '/admin/parametros', {
    '/api/admin/settings': {
      values: { checkout_connection_policy_version: 'MEL-0015-v2' },
      defaults: { checkout_connection_policy_version: 'MEL-0015-v1-minuta' },
      critical: [],
    },
    '/api/admin/settings/payment-account': {
      account: null, provider: 'mercadopago', environment: 'test', token_configured: false,
      webhook_secret_configured: false, webhook_url: 'https://api.exemplo.com/webhooks/mercadopago',
      last_webhook: null, payments_live: false,
    },
  });
  await page.getByRole('button', { name: 'Expandir tudo' }).click();
  await expect(page.getByText('Versão ativa dos requisitos de conexão no checkout')).toBeVisible();
  await expect(page.getByText(/policy_documents/)).toHaveCount(0);
});

test('R1: Contas PSN mostra selo vermelho e motivo do erro dentro da linha da conta', async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await openAdmin(page, '/admin/contas-psn', {
    '/api/admin/psn-accounts': [{
      id: 'psn1', agent_id: 'a1', agent_name: 'PC-1', label: 'Conta Principal', status: 'error',
      online_id: 'player_psn', last_check_at: '2026-12-27T14:00:00Z', last_error: 'Login expirado na Sony',
      platforms: ['PS5'],
    }],
    '/api/admin/psn-accounts/options': { chiaki_import_enabled: false },
    '/api/admin/agents': [],
  });
  const row = page.locator('tbody tr', { hasText: 'Conta Principal' });
  await expect(row.locator('.pill.red', { hasText: 'Erro' })).toBeVisible();
  await expect(row).toContainText('Login expirado na Sony');
  await expect(page.getByText('Conta Principal: Login expirado na Sony')).toHaveCount(0);
});

test('R2: setas de dia do calendário permanecem na mesma linha em 390px sem overflow', async ({ page }) => {
  await page.clock.setFixedTime(NOW);
  await page.setViewportSize({ width: 390, height: 844 });
  await openAdmin(page, '/admin/agenda', {
    '/api/admin/calendar': { consoles: [{ id: 'c1', code: 'PS5-1', name: 'Sala 1', status: 'online', is_published: true }], events: [] },
    '/api/admin/games': [],
    '/api/admin/consoles': [],
    '/api/admin/assignments': [],
    '/api/admin/blackouts': [],
  });
  const prev = await boxOf(page.getByRole('button', { name: 'Dia anterior' }));
  const input = await boxOf(page.locator('.agenda-day-picker .date-input'));
  const next = await boxOf(page.getByRole('button', { name: 'Próximo dia' }));
  expect(Math.abs(prev.y - next.y)).toBeLessThanOrEqual(4);
  expect(Math.abs(prev.y - input.y)).toBeLessThanOrEqual(4);
  expect(prev.x).toBeLessThan(input.x);
  expect(input.x).toBeLessThan(next.x);
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390);
});

test('R3 e Excluir danger: busca de Jogos sem contador 0/50 e Excluir separado no fim do menu', async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await openAdmin(page, '/admin/jogos', {
    '/api/admin/games': [{
      id: 'g1', slug: 'astro', title: 'Astro Bot', status: 'draft', commercial_license_status: 'authorized',
      platform_codes: ['PS5'], genres: ['Plataforma'], console_names: [], owner_names: [],
      is_demo: false, is_coming_soon: false, min_minutes: 10, max_minutes: 120,
    }],
    '/api/admin/games/title-catalog/status': { last_sync_at: null, complete: null },
  });
  await expect(page.locator('.games-filters .counter')).toBeHidden();
  await page.getByRole('button', { name: 'Ações de Astro Bot' }).click();
  const last = page.getByRole('menuitem').last();
  await expect(last).toHaveText('Excluir');
  await expect(last).toHaveClass(/menu-danger/);
  expect(await last.evaluate((el) => getComputedStyle(el).borderTopStyle)).toBe('solid');
});

test('R4: Repasses em 960px (faixa tabletCards 900-1100px) não força nowrap nem estoura largura', async ({ page }) => {
  const longReview = {
    id: 's1', reservation_id: 'r1', reservation_code: 'LP-ABCDEF123456',
    owner_username: 'proprietario_com_identificador_muito_longo_para_quebrar_linha_no_cartao',
    game: 'Jogo', owner_cents: 1234, base_cents: 2000, status: 'held', version: 1, cause: 'x',
    hold_reason: 'Em conferência pela equipe', origin: 'test', payout_status: null,
    can_release: true, release_block_reason: null, can_reject: true, reject_block_reason: null,
    session_ended_at: null, updated_at: '2026-12-20T12:00:00Z',
  };
  await page.setViewportSize({ width: 960, height: 900 });
  await openAdmin(page, '/admin/repasses', {
    '/api/admin/owner-payouts': [],
    '/api/admin/owner-payouts/review': [longReview],
    '/api/admin/owner-payouts/review/decisions': [],
  });
  const ownerCell = page.locator('td[data-label="Proprietário"]').first();
  await expect(ownerCell).toBeVisible();
  expect(await ownerCell.evaluate((el) => getComputedStyle(el).whiteSpace)).not.toBe('nowrap');
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(960);
});

for (const mode of ['desktop', 'touch'] as const) {
  test(`A28 em 844x390 (${mode}): alvos >= 44 px no painel admin sem overflow`, async ({ browser }) => {
    const context = await browser.newContext({
      viewport: { width: 844, height: 390 },
      hasTouch: mode === 'touch',
      isMobile: mode === 'touch',
    });
    const page = await context.newPage();
    try {
      await page.clock.setFixedTime(NOW);
      await openAdmin(page, '/admin', { '/api/admin/overview': OVERVIEW, '/api/admin/turn-budget': { measurement: 'off', measured_bytes: null, measured_at: null } });
      await expect(page.getByRole('heading', { name: 'Evolução diária' })).toBeVisible();

      const segBtn = await boxOf(page.getByRole('group', { name: 'Métrica do gráfico' }).getByRole('button', { name: 'Receita' }));
      expect(segBtn.height).toBeGreaterThanOrEqual(44);

      const barLink = await boxOf(page.getByRole('link', { name: /Pagamentos pendentes/ }));
      expect(barLink.height).toBeGreaterThanOrEqual(44);

      await page.getByRole('button', { name: /^Menu:/ }).click();
      const navLink = await boxOf(page.getByRole('navigation', { name: 'Seções do painel' }).getByRole('link', { name: 'Visão geral' }));
      expect(navLink.height).toBeGreaterThanOrEqual(44);
      expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(844);

      await openAdmin(page, '/admin/reservas', { '/api/admin/reservations': { items: [], total: 0 }, '/api/admin/cancellation-requests': [] });
      const statusFilter = await boxOf(page.getByLabel('Status', { exact: true }));
      expect(statusFilter.height).toBeGreaterThanOrEqual(44);
      expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(844);
    } finally {
      await context.close();
    }
  });
}

test('Perfis e viewports 390/820/1440: operador sem dinheiro e sem Parâmetros; sem overflow', async ({ page }) => {
  await page.clock.setFixedTime(NOW);
  await page.setViewportSize({ width: 820, height: 1180 });
  await openAdmin(page, '/admin', { '/api/admin/overview': OVERVIEW }, ['operator']);
  await expect(page.getByRole('heading', { name: 'Visão geral' })).toBeVisible();
  await expect(page.getByText('Receita no mês')).toHaveCount(0);
  await expect(page.getByRole('button', { name: 'Exportar PDF' })).toHaveCount(0);
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(820);

  await openAdmin(page, '/admin/parametros', {}, ['operator']);
  await expect(page.getByText('Você não tem acesso a esta seção.')).toBeVisible();

  for (const [width, height] of [[390, 844], [820, 1180], [1440, 900]] as const) {
    await page.setViewportSize({ width, height });
    await openAdmin(page, '/admin/parametros', {
      '/api/admin/settings': { values: { checkout_connection_policy_version: 'MEL-0015-v2' }, defaults: {}, critical: [] },
      '/api/admin/settings/payment-account': {
        account: null, provider: 'mercadopago', environment: 'test', token_configured: false,
        webhook_secret_configured: false, webhook_url: 'https://api.exemplo.com/webhooks/mercadopago',
        last_webhook: null, payments_live: false,
      },
    }, ['admin']);
    await expect(page.getByRole('heading', { name: 'Parâmetros do sistema' })).toBeVisible();
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width);
  }
});
