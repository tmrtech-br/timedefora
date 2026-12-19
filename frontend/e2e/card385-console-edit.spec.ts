import { expect, test, type Page } from '@playwright/test';
import path from 'node:path';

// Card 385: editor de console (admin). Tudo mockado: sem backend, sem produção.
const OUT = path.resolve(__dirname, '../../output');
const shot = (name: string) => path.join(OUT, `card385-${name}.png`);

const consoleRecord = {
  id: 'c-1', code: 'PS5-0001', name: 'PS5 0001', platform_code: 'PS5', status: 'online', is_published: false, model: '', serial_number: null,
  location: 'Livres', description: '', review_status: 'draft', pending: {},
  connection: { method: 'remote_play_direct', method_label: 'Remote Play direto', connection_status: 'online', agent_id: null, validated_at: '2026-01-01T00:00:00Z',
    video_validated_at: null, audio_validated_at: null, control_validated_at: null, heartbeat_validated_at: null, version: 1 },
  tests: [
    { id: 't1', test_type: 'video_audio', result: 'failed', duration_ms: 1250, network_route: 'lan', simulated: false, message: 'Sem quadros recebidos do console no prazo informado pelo agente', run_at: '2026-12-01T12:00:00Z' },
    { id: 't2', test_type: 'latency', result: 'passed', duration_ms: 800, simulated: false, message: 'ok', run_at: '2026-12-01T12:01:00Z' },
  ],
  last_health: null, current_assignment: null, current_assignments: [], active_session: null, pairing: null, hours: [],
  publication_games: { offered_count: 1, excluded_games: [] },
};
const METHODS = [
  { method: 'remote_play_native', label: 'Remote Play nativo', applicable: true, operational: true, guide: '' },
  { method: 'remote_play_direct', label: 'Remote Play direto', applicable: true, operational: true, guide: '' },
  { method: 'remote_play_chiaki', label: 'Remote Play — Chiaki', applicable: true, operational: true, guide: '' },
  { method: 'hdmi_capture', label: 'Placa de captura HDMI', applicable: true, operational: true, guide: '' },
  { method: 'simulated', label: 'Simulador', applicable: true, operational: true, guide: '' },
];

async function mock(page: Page, opts: { publishFails?: boolean; role?: string; approved?: boolean; oldApi?: boolean; initial?: string } = {}) {
  const state = { status: opts.initial ?? 'draft', publishCalls: 0, gameGets: 0 };
  await page.route('**/api/**', async (route) => {
    const req = route.request();
    const p = new URL(req.url()).pathname.replace(/^\/api/, '');
    const json = (body: unknown, status = 200) => route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(body) });
    if (p === '/maintenance') return json({ state: 'off' });
    if (p === '/me/session') return json({ authenticated: true, user: { id: 'u', email: 't@example.test', username: 'teste', full_name: 'Teste', email_verified: true,
      roles: [opts.role ?? 'superadmin'], admin_mfa_required: false, mfa_enabled: true, mfa_verified: true, permission_overrides: {} } });
    if (p === '/admin/consoles') return json([consoleRecord]);
    if (p === '/admin/consoles/c-1') return json(consoleRecord);
    if (p === '/admin/connection-methods') return json(METHODS);
    if (p === '/admin/consoles/c-1/launch-scripts') return json({ console: { id: 'c-1', name: 'PS5 0001', platform_code: 'PS5' }, agent_ready: true, buttons: [], psn_online_id: null,
      games: [{ game_id: 'g-1', title: 'Astro Bot', slug: 'astro-bot', ...(opts.oldApi ? {} : { game_status: state.status }), steps: [], images: {}, updated_at: null, title_id: 'PPSA01234',
        title_name: 'Astro Bot', settle_seconds: null, evidence_png: null, detected_at: '2026-12-01T12:00:00Z', detection_approved_at: opts.approved === false ? null : '2026-12-01T12:05:00Z' }] });
    if (p === '/admin/games/g-1' && req.method() === 'GET') { state.gameGets += 1; return json({ id: 'g-1', status: state.status }); }
    if (false) return json({ id: 'g-1', status: state.status });
    if (p === '/admin/consoles/c-1/launch-scripts/g-1/detect') return json({ ok: true, state: 'streaming', message: 'ok', data: { title_id: 'PPSA09999', title_name: 'Astro Bot' } });
    if (p === '/admin/consoles/c-1/launch-test') return json({ ok: true, state: 'streaming', message: 'ok', data: { title_id: 'PPSA09999', title_name: 'Astro Bot' } });
    if (p === '/admin/consoles/c-1/launch-scripts/g-1/title') return json({ ok: true });
    if (p === '/admin/games/g-1' && req.method() === 'PATCH') {
      state.publishCalls += 1;
      if (opts.publishFails) return json({ detail: 'Informe ao menos uma plataforma antes de publicar.', code: 'validation_error' }, 422);
      state.status = 'published';
      return json({ id: 'g-1', status: 'published' });
    }
    return json([]);
  });
  return state;
}

async function open(page: Page, tab: RegExp) {
  await page.goto('/admin/consoles');
  await page.getByRole('button', { name: /^Ações de/ }).first().click(); await page.getByRole('menuitem', { name: 'Editar', exact: true }).click();
  await expect(page.getByRole('heading', { name: /Dados do console/ })).toBeVisible();
  await page.locator('nav.ce-menu:visible').getByRole('button', { name: tab }).first().click();
}
const noOverflow = (page: Page) => page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth);

const VIEWPORTS = [
  { name: 'desktop', width: 1440, height: 900 },
  { name: 'iphone', width: 390, height: 844 },
  { name: 'android', width: 412, height: 915 },
];

for (const vp of VIEWPORTS) {
  test.describe(vp.name, () => {
    test.use({ viewport: { width: vp.width, height: vp.height } });

    test('método: seletor só com Remote Play nativo (e o salvo)', async ({ page }) => {
      await mock(page);
      await open(page, /Método de conexão/);
      const select = page.getByLabel(/Método \(obrigatório\)/);
      const labels = await select.locator('option').allTextContents();
      expect(labels.some((l) => l.includes('Remote Play nativo'))).toBe(true);
      expect(labels.some((l) => /Chiaki|HDMI|Simulador/.test(l))).toBe(false);
      expect(await noOverflow(page)).toBe(true);
    });

    test('histórico de testes: detalhes organizados', async ({ page }) => {
      await mock(page);
      await open(page, /Testes e diagnóstico/);
      await page.locator('summary', { hasText: 'Testar imagem e áudio' }).first().click();
      const list = page.locator('.test-detail-list').first();
      await expect(list).toBeVisible();
      await expect(list.locator('dt').first()).toHaveText('Objetivo');
      expect(await noOverflow(page)).toBe(true);
      await page.screenshot({ path: shot(`historico-${vp.name}`), fullPage: true });
    });

    test('detectar jogo: Publicar publica e atualiza o estado', async ({ page }) => {
      const state = await mock(page);
      await open(page, /Detectar jogo/);
      const publish = page.getByRole('button', { name: 'Publicar', exact: true });
      await expect(publish).toBeVisible();
      expect(state.publishCalls).toBe(0);
      await page.screenshot({ path: shot(`detectar-${vp.name}`), fullPage: true });
      await publish.click();
      await expect(page.getByText('Jogo publicado').first()).toBeVisible();
      const done = page.getByRole('button', { name: 'Publicar', exact: true });
      await expect(page.getByRole('button', { name: 'Já publicado' })).toHaveCount(0);
      await expect(done).toBeVisible();
      await expect(done).toBeDisabled();
      expect(state.publishCalls).toBe(1);
      expect(await noOverflow(page)).toBe(true);
    });

    test('detectar jogo: falha de publicação mostra erro e mantém botão', async ({ page }) => {
      await mock(page, { publishFails: true });
      await open(page, /Detectar jogo/);
      await page.getByRole('button', { name: 'Publicar', exact: true }).click();
      await expect(page.getByText(/ao menos uma plataforma/)).toBeVisible();
      await expect(page.getByRole('button', { name: 'Publicar', exact: true })).toBeVisible();
    });
  });
}

for (const vp of VIEWPORTS) {
  test(`toast de jogo não publicado após detecção (${vp.name})`, async ({ page }) => {
    await page.setViewportSize({ width: vp.width, height: vp.height });
    const state = await mock(page);
    await open(page, /Detectar jogo/);
    await page.getByRole('button', { name: /Reconhecer de novo/ }).click();
    await page.getByRole('button', { name: 'Sim, salvar' }).click();
    await expect(page.getByText(/ainda não foi publicado/).first()).toBeVisible();
    expect(state.publishCalls).toBe(0);
    await page.screenshot({ path: shot(`toast-${vp.name}`) });
  });
}

async function saveDados(page: Page, times = 1) {
  await page.getByLabel(/^Nome/).first().fill('PS5 0001 editado');
  for (let i = 0; i < times; i++) {
    await page.getByRole('button', { name: /Salvar/ }).first().click();
    await page.waitForTimeout(300);
    await page.getByLabel(/^Nome/).first().fill(`PS5 0001 editado ${i}`);
  }
}

test('toast ao salvar dados com jogo detectado não publicado, sem empilhar (dedupe)', async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await mock(page);
  await open(page, /Dados do console/);
  await saveDados(page, 3);
  await expect(page.getByText(/ainda não foi publicado/).first()).toBeVisible();
  await expect(page.getByText(/ainda não foi publicado/)).toHaveCount(1);
  await expect(page.getByText(/Use o botão Publicar/)).toHaveCount(1);
});

test('sem permissão de admin: aviso manda pedir a um administrador', async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await mock(page, { role: 'operator' });
  await open(page, /Dados do console/);
  await saveDados(page);
  await expect(page.getByText(/Peça a um administrador para publicar/)).toBeVisible();
  await expect(page.getByText(/Use o botão Publicar/)).toHaveCount(0);
});

test('reconhecimento não aprovado: aviso manda aprovar antes de publicar (sem citar o botão oculto)', async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await mock(page, { approved: false });
  await open(page, /Dados do console/);
  await saveDados(page);
  await expect(page.getByText(/Aprove o reconhecimento/)).toBeVisible();
  await expect(page.getByText(/Use o botão Publicar/)).toHaveCount(0);
});

test('abas mobile: alvo de toque >= 44px', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await mock(page);
  await page.goto('/admin/consoles');
  await page.getByRole('button', { name: /^Ações de/ }).first().click(); await page.getByRole('menuitem', { name: 'Editar', exact: true }).click();
  const box = await page.locator('nav.ce-menu-tabs .ce-item').first().boundingBox();
  expect(box!.height).toBeGreaterThanOrEqual(44);
});

test('jogo já publicado: botão desabilitado "Publicar" (API nova e API antiga sem game_status)', async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await mock(page, { initial: 'published' });
  await open(page, /Detectar jogo/);
  await expect(page.getByRole('button', { name: 'Publicar', exact: true })).toBeDisabled();
  await page.unroute('**/api/**');
  await mock(page, { initial: 'published', oldApi: true });
  await page.reload();
  await page.getByRole('button', { name: /^Ações de/ }).first().click(); await page.getByRole('menuitem', { name: 'Editar', exact: true }).click();
  await page.locator('nav.ce-menu:visible').getByRole('button', { name: /Detectar jogo/ }).first().click();
  await expect(page.getByRole('button', { name: 'Publicar', exact: true })).toBeDisabled();
});

test('API antiga: após Publicar com sucesso o botão "Publicar" fica desabilitado sem recarregar', async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  const state = await mock(page, { oldApi: true });
  await open(page, /Detectar jogo/);
  await page.getByRole('button', { name: 'Publicar', exact: true }).click();
  await expect(page.getByRole('button', { name: 'Publicar', exact: true })).toBeDisabled();
  expect(state.publishCalls).toBe(1);
});

test('API antiga: fallback faz no máximo 1 GET do jogo e só quando detectado e aprovado', async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  const state = await mock(page, { oldApi: true });
  await open(page, /Detectar jogo/);
  await expect(page.getByRole('button', { name: 'Publicar', exact: true })).toBeVisible();
  await page.locator('nav.ce-menu:visible').getByRole('button', { name: /Testes/ }).first().click();
  await page.locator('nav.ce-menu:visible').getByRole('button', { name: /Detectar jogo/ }).first().click();
  await expect(page.getByRole('button', { name: 'Publicar', exact: true })).toBeVisible();
  expect(state.gameGets).toBe(1);
});

test('API antiga e reconhecimento não aprovado: nenhum GET de jogo', async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  const state = await mock(page, { oldApi: true, approved: false });
  await open(page, /Detectar jogo/);
  await expect(page.getByText(/Aprove o reconhecimento/).first()).toBeVisible();
  expect(state.gameGets).toBe(0);
});

test('API antiga sem game_status: salvar não gera aviso falso de não publicado', async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await mock(page, { oldApi: true });
  await open(page, /Dados do console/);
  await saveDados(page);
  await page.waitForTimeout(800);
  await expect(page.getByText(/ainda não foi publicado/)).toHaveCount(0);
});

test('menu: títulos de grupo reduzidos (desktop)', async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await mock(page);
  await open(page, /Dados do console/);
  const size = await page.getByRole('navigation', { name: 'Etapas do cadastro' }).getByText('Configuração', { exact: true }).evaluate((el) => parseFloat(getComputedStyle(el).fontSize));
  expect(size).toBeLessThanOrEqual(11);
  const rail = await page.locator('nav.ce-menu-rail').boundingBox();
  expect(rail!.width).toBeLessThanOrEqual(206);
  const item = await page.locator('nav.ce-menu-rail .ce-item').first().evaluate((el) => parseFloat(getComputedStyle(el).fontSize));
  expect(item).toBeLessThanOrEqual(13);
  await page.screenshot({ path: shot('menu-desktop') });
});
