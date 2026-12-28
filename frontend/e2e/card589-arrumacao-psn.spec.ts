import { expect, test, type Locator, type Page } from '@playwright/test';
import { installMockApi, makeUserSession } from './fixtures/mockApi';
import { assertNotProduction } from './helpers/env';

// Card 589: ressalvas baixas dos assistentes PSN/MFA. Toda a API é simulada.
test.beforeEach(() => assertNotProduction('card589-arrumacao-psn'));

const NOTICE = { version: 'v1', hash: 'a'.repeat(64), text: 'Autorizar esta integração permite acesso à sua conta PlayStation. Há risco de restrições pela Sony.' };
const SERVER_ERROR = 'Falha temporária no vínculo PSN. Aguarde um pouco e tente novamente.';
const LOGIN_URL = 'https://example.test/login';

type Options = { tested?: boolean; appStatus?: string; mfaOnStart?: boolean; confirmError?: boolean };

async function mock(page: Page, { tested = true, appStatus = 'incomplete', mfaOnStart = false, confirmError = false }: Options = {}) {
  const state = { verified: false, hold: new Map<string, Promise<void>>(), loginStarts: 0 };
  const account = { id: 'a1', label: 'Conta PS5', status: tested ? 'linked' : 'pending', agent_id: 'agent', agent_name: 'Windows', platforms: ['PS5'],
    last_check_at: null, last_error: '', online_id: tested ? 'dono_psn' : null, sony_tested: tested, app_link_status: appStatus,
    app_link_cleanup_pending: false, ps5_queried: appStatus === 'active' };
  await page.context().route('https://example.test/**', (route) => route.fulfill({ contentType: 'text/html', body: 'ok' }));
  await installMockApi(page, makeUserSession(['superadmin']), async ({ route, path }) => {
    const reply = async (json: unknown, status = 200) => {
      await state.hold.get(path.split('/').slice(-2).join('/'));
      await route.fulfill({ status, json });
      return true;
    };
    if (path === '/api/me/session') return reply({ authenticated: true, user: { id: 'admin', username: 'admin', status: 'active', email_verified: true,
      roles: ['superadmin'], mfa_enabled: true, mfa_verified: state.verified, admin_mfa_required: false, permission_overrides: {} } });
    if (path === '/api/features') return reply({ psapp_link_enabled: true, disabled_platforms: [] });
    if (path === '/api/admin/psn-accounts') return reply([account]);
    if (path === '/api/admin/psn-accounts/options') return reply({ chiaki_import_enabled: false });
    if (path === '/api/admin/agents') return reply([{ id: 'agent', name: 'Windows', is_simulated: false }]);
    if (path.endsWith('/login/start')) { state.loginStarts += 1; return reply({ login_url: `${LOGIN_URL}?n=${state.loginStarts}` }); }
    if (path.endsWith('/app-link/notice')) return reply(NOTICE);
    if (path.endsWith('/app-link/start')) {
      if (mfaOnStart && !state.verified) return reply({ code: 'mfa_required', detail: 'x' }, 403);
      return reply({ authorization: 'T'.repeat(40) });
    }
    if (path.endsWith('/app-link/state')) return reply({ state: 'incomplete', revision: 1, notice: NOTICE });
    if (path.endsWith('/app-link/identify')) return reply({ account_id: '1', online_id: 'JogadorTeste', revision: 1, identity_proof: 'b'.repeat(64), notice: NOTICE });
    if (path.endsWith('/app-link/confirm')) return confirmError ? reply({ code: 'psapp_unavailable', detail: 'x' }, 503) : reply({ state: 'active' });
    if (path === '/api/auth/mfa/verify') { state.verified = true; return reply({ ok: true }); }
    return false;
  });
  await page.goto('/admin/contas-psn');
  await page.getByRole('button', { name: 'Ações', exact: true }).click();
  return state;
}

/** Segura as respostas cujo caminho termina em `tail` até chamar a função devolvida. */
function hold(state: Awaited<ReturnType<typeof mock>>, tail: string) {
  let release = () => {};
  state.hold.set(tail, new Promise<void>((resolve) => { release = resolve; }));
  return () => release();
}

const actions = (page: Page) => page.getByRole('dialog', { name: 'Ações da conta Conta PS5' });
const wizard = (page: Page) => page.getByRole('dialog', { name: /Vincular PlayStation App ·/ });
const mfa = (page: Page) => page.getByRole('dialog', { name: 'Confirmar autenticação em dois fatores' });
const npsso = (page: Page) => page.getByLabel('Código de acesso (NPSSO)');
const click = (scope: Locator, name: string) => scope.getByRole('button', { name, exact: true }).click();

async function toPassword(page: Page) {
  await click(actions(page), 'Vincular PlayStation App');
  await click(wizard(page), 'Começar agora');
  await page.getByRole('switch', { name: /autorizo o vínculo/ }).check();
  await click(wizard(page), 'Continuar');
  await npsso(page).fill('codigo-de-teste');
  await click(wizard(page), 'Continuar');
  await page.getByLabel('Sua senha').fill('Senha-de-teste-1');
}

async function toConfirmError(page: Page) {
  await toPassword(page);
  await click(wizard(page), 'Confirmar e consultar a conta');
  await click(wizard(page), 'É a minha conta, vincular');
  await expect(page.getByText(SERVER_ERROR)).toBeVisible();
}

async function redoLogin(page: Page) {
  await actions(page).getByRole('button', { name: /Etapa 1: Conta Sony/ }).click();
  await click(actions(page), 'Refazer login Sony');
  await expect(actions(page).getByRole('link', { name: 'Abrir login Sony' })).toBeVisible();
}

const tested = (page: Page) => actions(page).getByText('Conta Sony vinculada e testada');
const firstStep = (page: Page) => actions(page).locator('ol').last().locator('li').first();

test('item 1: erro do vincular fica no corpo, junto dos botões, sem cobrir título nem Fechar', async ({ page }) => {
  await page.setViewportSize({ width: 360, height: 640 });
  await mock(page, { confirmError: true });
  await toConfirmError(page);
  const alert = wizard(page).getByRole('alert').filter({ hasText: SERVER_ERROR });
  await expect(alert).toBeInViewport({ ratio: 1 });
  expect(await alert.evaluate((node) => node.parentElement!.textContent)).toContain('É a minha conta, vincular');
  await expect(page.getByRole('alert').filter({ hasText: SERVER_ERROR })).toHaveCount(1);
  await wizard(page).getByRole('button', { name: 'Fechar', exact: true }).click({ trial: true, timeout: 3000 });
});

test('item 1: com o prazo esgotado, o aviso de prazo substitui o erro antigo', async ({ page }) => {
  await page.setViewportSize({ width: 360, height: 640 });
  await page.clock.install();
  await mock(page, { confirmError: true });
  await toConfirmError(page);
  await page.clock.runFor(130_000);
  await expect(page.getByRole('timer')).toHaveText(/0:00/);
  await expect(wizard(page).getByRole('button', { name: 'É a minha conta, vincular' })).toBeDisabled();
  await expect(wizard(page).getByRole('alert').filter({ hasText: 'O tempo para concluir acabou' })).toBeInViewport({ ratio: 1 });
  await expect(page.getByText(SERVER_ERROR)).toHaveCount(0);
});

test('item 1: "Não é a minha conta" não remonta o erro antigo', async ({ page }) => {
  await mock(page, { confirmError: true });
  await toConfirmError(page);
  // Conta cada montagem do texto, mesmo a que dura um quadro só (o leitor de tela repetiria o erro).
  await page.evaluate((text) => {
    const seen = window as unknown as { remounts589: number };
    seen.remounts589 = 0;
    new MutationObserver((records) => {
      for (const record of records) for (const node of record.addedNodes) if (node.textContent?.includes(text)) seen.remounts589 += 1;
    }).observe(document.body, { childList: true, subtree: true });
  }, SERVER_ERROR);
  await click(wizard(page), 'Não é a minha conta');
  await expect(npsso(page)).toBeVisible();
  await expect(page.getByText(SERVER_ERROR)).toHaveCount(0);
  expect(await page.evaluate(() => (window as unknown as { remounts589: number }).remounts589)).toBe(0);
});

test('item 2: Voltar do Android não esconde a janela no meio do pedido', async ({ page }) => {
  // O "Voltar" pede o fechamento sem gerar tecla: o ouvinte de teclado é silenciado (mesma técnica do card 524).
  await page.addInitScript(() => {
    window.addEventListener('keydown', (event) => { if (event.key === 'Escape') event.stopImmediatePropagation(); }, true);
  });
  await page.setViewportSize({ width: 390, height: 844 });
  const state = await mock(page);
  await toPassword(page);
  const release = hold(state, 'app-link/identify');
  await click(wizard(page), 'Confirmar e consultar a conta');
  await expect(page.getByText('Consultando a PlayStation para identificar a conta…')).toBeVisible();
  // A tela de bloqueio é outra janela: os pedidos repetidos de fechamento não podem derrubar nenhuma das de baixo.
  await page.evaluate(() => {
    const closed: string[] = [];
    (window as unknown as { closed589: string[] }).closed589 = closed;
    window.addEventListener('close', (event) => closed.push((event.target as HTMLElement).getAttribute('aria-label') ?? ''), true);
  });
  for (let i = 0; i < 8; i += 1) await page.keyboard.press('Escape');
  await page.waitForTimeout(300);
  await expect(wizard(page)).toBeVisible();
  release();
  await expect(page.getByText('JogadorTeste')).toBeVisible();
  await wizard(page).getByRole('button', { name: 'Não é a minha conta' }).click({ trial: true, timeout: 3000 });
});

test('item 3: confirmado o segundo fator, o foco volta ao título do passo', async ({ page }) => {
  await mock(page, { mfaOnStart: true });
  await toPassword(page);
  await click(wizard(page), 'Confirmar e consultar a conta');
  await mfa(page).getByRole('textbox').first().click();
  await page.keyboard.type('123456', { delay: 100 });
  await click(mfa(page), 'Confirmar');
  await expect(mfa(page)).toHaveCount(0);
  await expect(wizard(page).getByRole('heading', { name: 'Código de acesso da PlayStation' })).toBeFocused();
});

test('item 4: voltar ao começo não desfaz o bloqueio do segundo fator', async ({ page }) => {
  await mock(page, { mfaOnStart: true });
  await toPassword(page);
  await click(wizard(page), 'Confirmar e consultar a conta');
  await expect(mfa(page)).toBeVisible();
  await page.keyboard.press('Escape');
  await expect(npsso(page)).toBeDisabled();
  await click(wizard(page), 'Voltar');
  await click(wizard(page), 'Voltar');
  await click(wizard(page), 'Começar agora');
  await click(wizard(page), 'Continuar');
  await expect(npsso(page)).toBeDisabled();
  await expect(wizard(page).getByRole('button', { name: 'Confirmar MFA' })).toBeVisible();
  await expect(mfa(page)).toHaveCount(0);
});

test('item 5: "Gerar outro" não zera o link nem pisca o painel "testada"', async ({ page }) => {
  const state = await mock(page, { appStatus: 'active' });
  await redoLogin(page);
  const release = hold(state, 'login/start');
  await click(actions(page), 'Gerar outro');
  await expect.poll(() => state.loginStarts).toBe(2);
  await expect(tested(page)).toHaveCount(0);
  // O endereço antigo continua na tela, mas não abre; o botão mostra que está gerando.
  await expect(actions(page).getByRole('button', { name: 'Abrir login Sony' })).toBeDisabled();
  await expect(actions(page).getByRole('link', { name: 'Abrir login Sony' })).toHaveCount(0);
  await expect(actions(page).getByRole('button', { name: 'Gerando login…' })).toBeVisible();
  release();
  await expect(actions(page).getByRole('link', { name: 'Abrir login Sony' })).toHaveAttribute('href', `${LOGIN_URL}?n=2`);
});

test('item 5: "Cancelar" depois de gerar o link volta ao painel anterior', async ({ page }) => {
  await mock(page, { appStatus: 'active' });
  await redoLogin(page);
  await click(actions(page), 'Cancelar');
  await expect(tested(page)).toBeVisible();
  await expect(actions(page).getByRole('link', { name: 'Abrir login Sony' })).toHaveCount(0);
  await expect(actions(page).getByRole('heading', { name: /Conta Sony: entre e teste/ })).toBeFocused();
});

test('item 5: passo 1 só ganha ✓ depois de abrir o link', async ({ page }) => {
  await mock(page, { appStatus: 'active' });
  await redoLogin(page);
  await expect(firstStep(page)).not.toHaveClass(/doneItem/);
  const popup = page.waitForEvent('popup');
  await actions(page).getByRole('link', { name: 'Abrir login Sony' }).click();
  await (await popup).close();
  await expect(firstStep(page)).toHaveClass(/doneItem/);
  // Link novo ainda não foi aberto.
  await click(actions(page), 'Gerar outro');
  await expect(firstStep(page)).not.toHaveClass(/doneItem/);
});

// Capturas antes/depois (só quando CARD589_SHOTS aponta a pasta): não afirmam nada sobre a correção.
const SHOTS = process.env.CARD589_SHOTS;
for (const [width, height] of [[360, 640], [390, 844], [1440, 900]] as const) {
  test(`capturas ${width}x${height}`, async ({ page }) => {
    test.skip(!SHOTS, 'CARD589_SHOTS não definido');
    await page.setViewportSize({ width, height });
    const shot = (name: string) => page.screenshot({ path: `${SHOTS}/${name}-${width}x${height}.png` });
    let state = await mock(page, { confirmError: true });
    await toConfirmError(page);
    await shot('1-erro-vincular');
    await page.unrouteAll({ behavior: 'ignoreErrors' });
    state = await mock(page, { appStatus: 'active' });
    await redoLogin(page);
    await shot('5a-link-gerado');
    const release = hold(state, 'login/start');
    await click(actions(page), 'Gerar outro');
    await expect.poll(() => state.loginStarts).toBe(2);
    await shot('5b-gerando-outro');
    release();
  });
}
