import { expect, test, type Locator, type Page, type Route } from '@playwright/test';
import { installMockApi, makeUserSession } from './fixtures/mockApi';
import { CONSOLE, mock, open, tab } from './helpers/card504';
import { assertNotProduction } from './helpers/env';

// Card 506, pacote F2: aplicar e testar, atualizar e cadastrar jogo instalado e preferências de aviso. Tudo mockado.
test.beforeEach(() => assertNotProduction('card506-owner-teste'));

const WIDTHS = [390, 820, 1440];
const ERROR = { status: 409, json: { code: 'x', detail: 'Não deu certo' } };

/** Segura o pedido por 2,5 s (retorno visível aos 1,2 s) e conta quantos saíram. */
async function hold(page: Page, url: string, method: string, json: unknown, fail = false) {
  const writes: string[] = [];
  await page.route(url, async (route: Route) => {
    if (route.request().method() !== method) return route.fallback();
    writes.push(route.request().postData() ?? '');
    await new Promise((resolve) => setTimeout(resolve, 2500));
    await route.fulfill(fail ? ERROR : { json });
  });
  return writes;
}

async function busy(page: Page, button: Locator) {
  await button.dblclick();
  await page.waitForTimeout(1200);
  await expect(button).toHaveAttribute('aria-busy', 'true');
  await expect(button).toBeDisabled();
  await expect(button.locator('[data-spinner]')).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBeLessThanOrEqual(0);
}

async function openTest(page: Page, fail = false) {
  await mock(page, { draftStep: 7, review: { status: 'approved', approved_at: '2026-12-01T00:00:00Z', tests_validated: false, pending_windows: [], network: { passed: true } } });
  let queued = false;
  const writes: string[] = [];
  await page.route(`**/api/owner/consoles/${CONSOLE}/diagnostics`, async (route) => {
    if (route.request().method() === 'POST') {
      writes.push('POST');
      await new Promise((resolve) => setTimeout(resolve, 2500));
      if (fail) return route.fulfill(ERROR);
      queued = true;
      return route.fulfill({ status: 202, json: { id: 'run', status: 'queued' } });
    }
    return route.fulfill({ json: { validation: null, run: queued ? { id: 'run', status: 'queued', results: [] } : null } });
  });
  await page.addInitScript((id) => window.localStorage.setItem(`timedefora:console-guide:/owner/consoles/${id}`, '1'), CONSOLE);
  await open(page);
  await tab(page, 'Teste de conexão com o console').click();
  return { writes, button: page.getByRole('button', { name: /^(Aplicar configuração e testar|Iniciando)/ }) };
}

for (const width of WIDTHS) {
  test(`aplicar e testar em ${width}px: bloqueia com o estado real e envia uma vez`, async ({ page }) => {
    const { writes, button } = await openTest(page);
    // No celular a barra de etapas é outra: abre a etapa no computador e só então estreita a janela.
    await page.setViewportSize({ width, height: 844 });
    await button.dblclick();
    await page.waitForTimeout(1200);
    const overlay = page.getByRole('dialog', { name: 'Conectando console' });
    await expect(overlay).toBeVisible();
    await expect(overlay.getByText('Aplicando a configuração e iniciando o teste…')).toBeVisible();
    expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBeLessThanOrEqual(0);
    await expect(page.getByRole('dialog', { name: 'Diagnóstico do console' })).toBeVisible();
    await expect(overlay).toBeHidden();
    expect(writes).toHaveLength(1);
  });
}

test('aplicar e testar com erro: libera o botão', async ({ page }) => {
  const { button } = await openTest(page, true);
  await button.click();
  await expect(page.getByText('Não deu certo')).toBeVisible();
  await expect(page.getByRole('dialog', { name: 'Conectando console' })).toBeHidden();
  await expect(button).toBeEnabled();
});

async function openGames(page: Page) {
  await mock(page, { setup: { connection: true, psn: true } });
}

for (const width of WIDTHS) {
  test(`atualizar lista de jogos em ${width}px: gira e envia uma vez`, async ({ page }) => {
    await page.setViewportSize({ width, height: 844 });
    await openGames(page);
    const writes = await hold(page, '**/api/owner/psn-accounts/*/games/refresh*', 'POST', { result: 'success', games: [], pending: [] });
    await open(page);
    const button = page.getByRole('button', { name: /^(Atualizar lista|Atualizando)/ });
    await busy(page, button);
    await expect(button).toBeEnabled({ timeout: 10_000 });
    expect(writes).toHaveLength(1);
  });

  test(`sugerir jogo instalado em ${width}px: gira e envia uma vez`, async ({ page }) => {
    await page.setViewportSize({ width, height: 844 });
    await openGames(page);
    const writes = await hold(page, '**/api/owner/consoles/*/game-drafts', 'POST', { id: 'g2' });
    await open(page);
    await page.getByRole('button', { name: 'Sugerir jogo' }).click();
    const dialog = page.getByRole('dialog', { name: 'Sugerir jogo instalado' });
    await expect(dialog.getByText('Um robozinho no espaço.')).toBeVisible();
    await busy(page, dialog.locator('button[type="submit"]'));
    await expect(dialog).toBeHidden({ timeout: 10_000 });
    expect(writes).toHaveLength(1);
  });
}

test('atualizar lista e sugerir jogo com erro: liberam o botão', async ({ page }) => {
  await openGames(page);
  await hold(page, '**/api/owner/psn-accounts/*/games/refresh*', 'POST', {}, true);
  await hold(page, '**/api/owner/consoles/*/game-drafts', 'POST', {}, true);
  await open(page);
  const refresh = page.getByRole('button', { name: /^(Atualizar lista|Atualizando)/ });
  await refresh.click();
  await expect(page.getByText('Não deu certo')).toBeVisible();
  await expect(refresh).toBeEnabled();
  await page.getByRole('button', { name: 'Sugerir jogo' }).click();
  const dialog = page.getByRole('dialog', { name: 'Sugerir jogo instalado' });
  await expect(dialog.getByText('Um robozinho no espaço.')).toBeVisible();
  await dialog.locator('button[type="submit"]').click();
  await expect(dialog.getByText('Não deu certo')).toBeVisible();
  await expect(dialog.locator('button[type="submit"]')).toBeEnabled();
});

const PREFS = { email_queue_updates: true, email_reminders: true, email_marketing: false, in_app_enabled: true, reminder_minutes: [5] };

async function openPrefs(page: Page, fail = false) {
  await installMockApi(page, makeUserSession(), async ({ route, path, method }) => {
    if (path !== '/api/me/notification-preferences' || method !== 'GET') return false;
    await route.fulfill({ json: PREFS });
    return true;
  });
  const writes = await hold(page, '**/api/me/notification-preferences', 'PUT', { ...PREFS, email_marketing: true }, fail);
  await page.goto('/configuracoes');
  return writes;
}

for (const width of WIDTHS) {
  for (const name of [/^Novidades e promoções/, /^10 min/]) {
    test(`preferência ${name.source} em ${width}px: gira só nela e envia uma vez`, async ({ page }) => {
      await page.setViewportSize({ width, height: 844 });
      const writes = await openPrefs(page);
      const toggle = page.getByRole('switch', { name });
      await toggle.click();
      await page.waitForTimeout(1200);
      await expect(page.locator('[data-spinner]')).toHaveCount(1);
      await expect(page.locator('label', { has: toggle }).locator('[data-spinner]')).toBeVisible();
      await expect(toggle).toBeDisabled();
      await toggle.click({ force: true });
      expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBeLessThanOrEqual(0);
      await expect(page.locator('[data-spinner]')).toHaveCount(0, { timeout: 10_000 });
      await expect(toggle).toBeEnabled();
      expect(writes).toHaveLength(1);
    });
  }
}

test('preferência com erro: libera a chave', async ({ page }) => {
  await openPrefs(page, true);
  const toggle = page.getByRole('switch', { name: /^Novidades e promoções/ });
  await toggle.click();
  await expect(page.getByText('Não deu certo')).toBeVisible();
  await expect(toggle).toBeEnabled();
  await expect(page.locator('[data-spinner]')).toHaveCount(0);
});

// Dois cliques no mesmo frame chegam antes de o React desabilitar o botão: só a trava síncrona segura.
const sameFrame = (button: Locator) => button.evaluate((el: HTMLButtonElement) => { el.click(); el.click(); });

test('atualizar lista: dois cliques no mesmo frame enviam uma vez', async ({ page }) => {
  await openGames(page);
  const writes = await hold(page, '**/api/owner/psn-accounts/*/games/refresh*', 'POST', { result: 'success', games: [], pending: [] });
  await open(page);
  const button = page.getByRole('button', { name: /^(Atualizar lista|Atualizando)/ });
  await sameFrame(button);
  await page.waitForTimeout(1200);
  expect(writes).toHaveLength(1);
});

test('sugerir jogo: dois cliques no mesmo frame enviam uma vez', async ({ page }) => {
  await openGames(page);
  const writes = await hold(page, '**/api/owner/consoles/*/game-drafts', 'POST', { id: 'g2' });
  await open(page);
  await page.getByRole('button', { name: 'Sugerir jogo' }).click();
  const dialog = page.getByRole('dialog', { name: 'Sugerir jogo instalado' });
  await expect(dialog.getByText('Um robozinho no espaço.')).toBeVisible();
  await sameFrame(dialog.locator('button[type="submit"]'));
  await page.waitForTimeout(1200);
  expect(writes).toHaveLength(1);
});

for (const width of [390, 820, 1280, 1440]) {
  test(`lembretes em ${width}px cabem no quadro e no cartão`, async ({ page }) => {
    await page.setViewportSize({ width, height: 844 });
    await openPrefs(page);
    await expect(page.getByRole('switch', { name: /^10 min/ })).toBeVisible();
    const overflow = await page.locator('fieldset', { hasText: 'Quando avisar antes da sua vez' }).evaluate((fieldset) => {
      const box = fieldset.getBoundingClientRect();
      const card = fieldset.closest('section')!.getBoundingClientRect();
      const right = Math.max(...Array.from(fieldset.querySelectorAll(':scope > :not(legend)'), (item) => item.getBoundingClientRect().right));
      return { fieldset: Math.round(right - box.right), card: Math.round(right - card.right) };
    });
    expect(overflow.fieldset).toBeLessThanOrEqual(0);
    expect(overflow.card).toBeLessThanOrEqual(0);
  });
}
