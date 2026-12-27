/** Card 579: alvos de toque >= 44 px no celular deitado (844x390), desktop e touch. Servidor simulado. */
import { expect, test, type Locator, type Page } from '@playwright/test';
import { ACCOUNT, CONSOLE, mock, open } from './helpers/card504';
import { assertNotProduction } from './helpers/env';

test.beforeEach(() => assertNotProduction('card579-toque-44px'));

const LANDSCAPE = { width: 844, height: 390 } as const;

async function openConnectionTab(page: Page) {
  await mock(page, { draftStep: 2, setup: { psn: true } });
  await page.route(`**/api/owner/consoles/${CONSOLE}/ps5-options`, (route) =>
    route.fulfill({ json: { options: [{ name: 'PS5-481', platform: 'PS5', remoteplay_enabled: true, option_id: 'o1' }] } }));
  await page.route(`**/api/owner/consoles/${CONSOLE}/ps5-cloud-options`, (route) =>
    route.fulfill({ json: { online_id: 'contapsapp', options: [{ name: 'PS5-481', option_id: 'c1' }] } }));
  await open(page);
  await expect(page.getByRole('button', { name: 'Consultar consoles PS5' })).toBeVisible();
  await page.getByRole('button', { name: 'Consultar consoles PS5' }).click();
  await page.getByRole('combobox', { name: /Console PS5 da conta/ }).selectOption('o1');
  await expect(page.getByRole('button', { name: 'Aumentar minutos' })).toBeEnabled();
}

async function boxOf(locator: Locator) {
  const box = await locator.boundingBox();
  expect(box).not.toBeNull();
  return box!;
}

async function assertLandscapeTargets(page: Page) {
  const back = await boxOf(page.locator('button.owner-wizard-back'));
  const minus = await boxOf(page.locator('.owner-stepper button[aria-label="Diminuir minutos"]'));
  const plus = await boxOf(page.locator('.owner-stepper button[aria-label="Aumentar minutos"]'));
  const query = await boxOf(page.getByRole('button', { name: 'Consultar consoles PS5' }));
  const save = await boxOf(page.getByRole('button', { name: 'Salvar e continuar' }));

  expect.soft(back.height, 'owner-wizard-back height').toBeGreaterThanOrEqual(44);
  expect.soft(back.width, 'owner-wizard-back width').toBeGreaterThanOrEqual(44);
  expect.soft(minus.width, 'stepper minus width').toBeGreaterThanOrEqual(44);
  expect.soft(minus.height, 'stepper minus height').toBeGreaterThanOrEqual(44);
  expect.soft(plus.width, 'stepper plus width').toBeGreaterThanOrEqual(44);
  expect.soft(plus.height, 'stepper plus height').toBeGreaterThanOrEqual(44);
  expect.soft(query.height, 'Consultar consoles PS5 height').toBeGreaterThanOrEqual(44);
  expect.soft(save.height, 'Salvar e continuar height').toBeGreaterThanOrEqual(44);

  const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
  expect(overflow).toBeLessThanOrEqual(0);
}

test('844x390 (desktop): Cadastros e botoes do stepper tem >= 44 px sem rolagem lateral', async ({ page }) => {
  await page.setViewportSize(LANDSCAPE);
  await openConnectionTab(page);
  await assertLandscapeTargets(page);
});

test('844x390 (touch): Cadastros e botoes do stepper tem >= 44 px sem rolagem lateral', async ({ browser }) => {
  const context = await browser.newContext({ viewport: LANDSCAPE, hasTouch: true, isMobile: true });
  const page = await context.newPage();
  try {
    await openConnectionTab(page);
    await assertLandscapeTargets(page);
  } finally {
    await context.close();
  }
});

test('844x390: botao Cadastros tem >= 44 px nas abas 2, 4, 8, 9 e 10 sem rolagem lateral', async ({ page }) => {
  await page.setViewportSize(LANDSCAPE);
  await mock(page, {
    draftStep: 7,
    setup: { connection: true, psn: true, games: true, price: true, availability: true },
    review: {
      status: 'approved',
      approved_at: '2026-12-01T00:00:00Z',
      is_published: false,
      tests_validated: true,
      pending_windows: [],
      network: { download_mbps: 120, upload_mbps: 30, latency_ms: 20, tested_at: '2026-12-20T12:00:00Z', min_download_mbps: 50, min_upload_mbps: 15, passed: true },
      detections: { total: 1, missing: 1, unsent: 0, submitted: 0, approved: 0 },
      publication_games: { offered_count: 0, excluded_games: [], blocker: 'Falta um jogo aprovado.' },
    },
  });
  await page.route('**/api/owner/consoles', (route) => route.fulfill({ json: [{
    id: CONSOLE, code: 'PS5-TESTE', name: 'Console Teste', platform_code: 'PS5', status: 'unconfigured',
    is_published: false, review_status: 'approved', approved_at: '2026-12-01T00:00:00Z', pending: {},
    agent_id: 'ag', agent_state: 'assigned', psn_account_id: ACCOUNT, cloud_binding: { status: 'active', display_name: 'PS5' },
  }] }));
  await page.route('**/api/owner/consoles/*/diagnostics', (route) =>
    route.fulfill({ json: { run: null, validation: { validated_at: '2026-12-02T00:00:00Z' } } }));
  await page.route('**/api/owner/consoles/*/launch-scripts', (route) => route.fulfill({ json: {
    console: { id: CONSOLE, name: 'Console Teste', platform_code: 'PS5' },
    games: [{ game_id: 'g1', title: 'Astro Bot', slug: 'astro', steps: [], images: {}, updated_at: null, title_id: null, title_name: null, settle_seconds: null, evidence_png: null, detected_at: null }],
    agent_ready: true, buttons: [], psn_online_id: 'jogador_teste',
  } }));
  await page.addInitScript((key) => window.localStorage.setItem(key, '1'), `timedefora:console-guide:/owner/consoles/${CONSOLE}`);
  await open(page);

  const nav = page.getByRole('navigation', { name: 'Progresso do cadastro' });
  for (const label of ['Configurações de uso', 'Jogos vinculados', 'Teste de internet', 'Teste de conexão com o console', 'Detectar jogo']) {
    await nav.getByRole('button', { name: label }).click();
    const back = await boxOf(page.locator('button.owner-wizard-back'));
    expect(back.height, `aba ${label}`).toBeGreaterThanOrEqual(44);
    const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
    expect(overflow, `overflow aba ${label}`).toBeLessThanOrEqual(0);
  }
});

for (const [width, height] of [[820, 1180], [1440, 900]] as const) {
  test(`${width}x${height}: desktop e tablet mantem medidas originais sem rolagem lateral`, async ({ page }) => {
    await page.setViewportSize({ width, height });
    await openConnectionTab(page);
    const back = await boxOf(page.locator('button.owner-wizard-back'));
    const minus = await boxOf(page.locator('.owner-stepper button[aria-label="Diminuir minutos"]'));
    expect(back.height).toBeLessThan(44);
    expect(minus.width).toBeCloseTo(40, 0);
    const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
    expect(overflow).toBeLessThanOrEqual(0);
  });
}
