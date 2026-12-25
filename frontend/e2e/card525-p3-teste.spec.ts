import { expect, test, type Page } from '@playwright/test';
import { CONSOLE, mock, open, tab } from './helpers/card504';
import { assertNotProduction } from './helpers/env';

// Card 525, pacote P3: aba "Teste" dividida em "8. Teste de internet" e "9. Teste de conexão com o console". Tudo mockado.
test.beforeEach(() => assertNotProduction('card525-p3-teste'));

const NET = { download_mbps: 120, upload_mbps: 30, latency_ms: 20, tested_at: '2026-12-20T12:00:00Z', min_download_mbps: 50, min_upload_mbps: 15 };
const review = (passed: boolean, validated = false) => ({ status: 'approved', approved_at: '2026-12-01T00:00:00Z', is_published: false,
  tests_validated: validated, pending_windows: [], network: { ...NET, passed } });
const INTERNET = 'Teste de internet';
const CONNECTION = 'Teste de conexão com o console';
const next = (page: Page) => page.getByRole('button', { name: 'Avançar', exact: true });
const card = (page: Page, name: string) => page.getByRole('heading', { name, exact: true, level: 3 });
const noSideScroll = async (page: Page) =>
  expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBeLessThanOrEqual(0);

test('sem internet aprovada: aba 9 e Avançar desabilitados, só o quadro de internet', async ({ page }) => {
  await mock(page, { draftStep: 7, review: review(false) });
  await open(page);
  await expect(page.getByText('Etapa 8 de 10')).toBeVisible();
  await expect(page.getByRole('heading', { name: '8. Teste de internet' })).toBeVisible();
  await expect(tab(page, CONNECTION)).toBeDisabled();
  await expect(tab(page, 'Detectar jogo')).toBeDisabled();
  await expect(card(page, 'Internet do local do console')).toBeVisible();
  await expect(card(page, 'Conexão com o console')).toHaveCount(0);
  await expect(next(page)).toBeDisabled();
});

test('internet aprovada libera a aba 9; o teste de conexão aprovado libera a 10', async ({ page }) => {
  await mock(page, { draftStep: 7, review: review(true) });
  await open(page);
  await expect(tab(page, CONNECTION)).toBeEnabled();
  await next(page).click();
  await expect(page.getByRole('heading', { name: '9. Teste de conexão com o console' })).toBeVisible();
  await expect(card(page, 'Conexão com o console')).toBeVisible();
  await expect(card(page, 'Internet do local do console')).toHaveCount(0);
  await expect(next(page)).toBeDisabled();
  await expect(tab(page, 'Detectar jogo')).toBeDisabled();
  await tab(page, INTERNET).click();
  await expect(page.getByText('Etapa 8 de 10')).toBeVisible();
});

test('teste de conexão aprovado: Avançar abre "10. Detectar jogo" e Voltar retorna à 9', async ({ page }) => {
  await mock(page, { draftStep: 7, review: review(true, true) });
  await open(page);
  await tab(page, CONNECTION).click();
  await next(page).click();
  await expect(page.getByRole('heading', { name: '10. Detectar jogo' })).toBeVisible();
  await page.getByRole('button', { name: 'Voltar', exact: true }).click();
  await expect(page.getByRole('heading', { name: '9. Teste de conexão com o console' })).toBeVisible();
});

test('rascunho antigo parado em Detectar jogo abre na etapa 10', async ({ page }) => {
  await mock(page, { draftStep: 8, review: review(true, true) });
  await open(page);
  await expect(page.getByText('Etapa 10 de 10')).toBeVisible();
});

test('alteração aprovada: as duas mensagens saíram, as diferenças ficam', async ({ page }) => {
  await mock(page, { draftStep: 7, review: review(true) });
  await page.route(`**/api/owner/consoles/${CONSOLE}/connection-settings`, (route) =>
    route.fulfill({ json: { current: { method: 'remote_play_native', fps: 30, resolution: '720p' },
      pending: { method: 'remote_play_native', fps: 60, resolution: '720p' } } }));
  await open(page);
  await tab(page, CONNECTION).click();
  await expect(page.getByText('Pendente:').first()).toBeVisible();
  await expect(page.getByText('ainda não aplicada')).toHaveCount(0);
  await expect(page.getByText('Nenhuma configuração aplicada ainda')).toHaveCount(0);
});

// Achado da revisão do PR 783: sem nada em uso não há o que comparar, e a caixa amarela ficava sem texto.
test('alteração aprovada sem nada em uso: nenhuma caixa de aviso na lista, na conexão nem na aba 9', async ({ page }) => {
  await mock(page, { draftStep: 7, review: review(true) });
  const pending = { method: 'remote_play_native', fps: 60, resolution: '720p' };
  await page.route('**/api/owner/consoles', (route) => route.fulfill({ json: [{ id: CONSOLE, code: 'PS5-TESTE', name: 'Console Teste',
    platform_code: 'PS5', status: 'unconfigured', is_published: false, review_status: 'approved', approved_at: '2026-12-01T00:00:00Z',
    pending: { connection: pending }, agent_id: 'ag', agent_state: 'assigned', psn_account_id: null }] }));
  await page.route(`**/api/owner/consoles/${CONSOLE}/connection-settings`, (route) => route.fulfill({ json: { current: null, pending } }));
  const boxes = page.locator('.alert', { has: page.getByRole('button', { name: /Ir para/ }) });
  await page.goto('/proprietario#cadastro');
  await expect(page.getByRole('heading', { name: 'Meus cadastros' })).toBeVisible();
  await expect(page.locator('.alert', { hasText: 'Console Teste (PS5-TESTE)' })).toHaveCount(0);
  await open(page);
  await tab(page, 'Conexão e transmissão').click();
  await expect(page.getByRole('heading', { name: /Conexão e transmissão/ }).first()).toBeVisible();
  await expect(boxes).toHaveCount(0);
  await tab(page, CONNECTION).click();
  await expect(page.getByRole('button', { name: 'Aplicar configuração e testar' })).toBeVisible();
  await expect(boxes).toHaveCount(0);
});

test('alteração aprovada com diferença: a aba de conexão leva direto aos testes', async ({ page }) => {
  await mock(page, { draftStep: 7, review: review(true) });
  await page.route(`**/api/owner/consoles/${CONSOLE}/connection-settings`, (route) =>
    route.fulfill({ json: { current: { method: 'remote_play_native', fps: 30, resolution: '720p' },
      pending: { method: 'remote_play_native', fps: 60, resolution: '720p' } } }));
  await open(page);
  await tab(page, 'Conexão e transmissão').click();
  await page.getByRole('button', { name: 'Ir para os testes' }).click();
  await expect(page.getByRole('heading', { name: '9. Teste de conexão com o console' })).toBeVisible();
});

// Revisão do PR 783: a lista precisa continuar avisando quando o que roda difere do que foi aprovado.
test('lista de consoles, publicado com diferença: avisa e leva aos testes', async ({ page }) => {
  await mock(page, { review: { ...review(true, true), is_published: true } });
  const pending = { method: 'remote_play_native', fps: 60, resolution: '1080p' };
  await page.route('**/api/owner/consoles', (route) => route.fulfill({ json: [{ id: CONSOLE, code: 'PS5-TESTE', name: 'Console Teste',
    platform_code: 'PS5', status: 'available', is_published: true, review_status: 'approved', approved_at: '2026-12-01T00:00:00Z',
    pending: { connection: pending }, agent_id: 'ag', agent_state: 'assigned', psn_account_id: null }] }));
  await page.route(`**/api/owner/consoles/${CONSOLE}/connection-settings`, (route) =>
    route.fulfill({ json: { current: { method: 'remote_play_native', fps: 30, resolution: '720p' }, pending } }));
  await page.goto('/proprietario#cadastro');
  const box = page.locator('.alert', { hasText: 'Console Teste (PS5-TESTE)' });
  await expect(box).toContainText('Em uso: 30 fps → Pendente: 60 fps');
  await box.getByRole('button', { name: 'Ir para os testes' }).click();
  await expect(page.getByRole('heading', { name: '9. Teste de conexão com o console' })).toBeVisible();
});

test('clique duplo em Testar internet inicia um teste só', async ({ page }) => {
  await mock(page, { draftStep: 7, review: review(false) });
  const hits: string[] = [];
  // Segura a primeira medição: nada sai para a internet de verdade.
  await page.route('https://speed.cloudflare.com/**', (route) => { hits.push(route.request().url()); });
  await open(page);
  await page.getByRole('button', { name: /Testar internet/ }).evaluate((el: HTMLButtonElement) => { el.click(); el.click(); });
  await page.waitForTimeout(800);
  expect(hits).toHaveLength(1);
});

for (const [width, height] of [[390, 844], [844, 390], [820, 1180], [1440, 900]]) {
  test(`abas 8 e 9 em ${width}x${height}: sem rolagem lateral e botão logo abaixo do quadro`, async ({ page }) => {
    await mock(page, { draftStep: 7, review: review(true) });
    await open(page);
    await page.setViewportSize({ width, height });
    for (const heading of ['8. Teste de internet', '9. Teste de conexão com o console']) {
      await expect(page.getByRole('heading', { name: heading })).toBeVisible();
      await noSideScroll(page);
      const content = (await page.locator('#validacao').boundingBox())!;
      const button = (await next(page).boundingBox())!;
      expect(button.y - (content.y + content.height)).toBeLessThan(80);
      if (width <= 700) expect(button.height).toBeGreaterThanOrEqual(44);
      if (heading.startsWith('8')) await next(page).click();
    }
  });
}
