import { expect, test, type Page } from '@playwright/test';

/** Card 521: moldura do assistente "Vincular PlayStation App". Toda a API é simulada. */
const NOTICE = { version: 'ps-app-v1', hash: 'a'.repeat(64),
  text: 'Autorizar esta integração permite acesso à sua conta PlayStation por credenciais derivadas do NPSSO. Há risco de acesso indevido e de restrições ou suspensão pela Sony. Consulte os Termos de Serviço da PlayStation: https://www.playstation.com/pt-br/legal/terms-of-service/' };
const CODE = 'npsso-secreto-de-teste';
const PASSWORD = 'Senha-de-teste-1';
const EXPIRED = 'O tempo para concluir acabou (são 2 minutos depois da senha). Refaça a partir do código de acesso.';

async function mock(page: Page) {
  const calls: string[] = [];
  await page.route('**/api/**', async (route) => {
    const path = new URL(route.request().url()).pathname;
    if (path.includes('/app-link/')) calls.push(path.split('/app-link/')[1]);
    if (path === '/api/maintenance') return route.fulfill({ json: { state: 'off' } });
    if (path === '/api/features') return route.fulfill({ json: { psapp_link_enabled: true, disabled_platforms: [] } });
    if (path === '/api/me/session') return route.fulfill({ json: { authenticated: true, user: {
      id: 'admin-test', full_name: 'Admin Teste', username: 'admin', email: 'admin@example.test', status: 'active', email_verified: true,
      roles: ['superadmin'], mfa_enabled: true, mfa_verified: true, admin_mfa_required: false, permission_overrides: {} } } });
    if (path === '/api/admin/psn-accounts') return route.fulfill({ json: [{
      id: 'acc-521', agent_id: 'ag', agent_name: 'Agente Teste', label: 'Conta PS5', status: 'linked', online_id: null,
      last_check_at: null, last_error: '', platforms: ['PS5'], app_link_status: 'incomplete', sony_tested: true }] });
    if (path === '/api/admin/psn-accounts/options') return route.fulfill({ json: { chiaki_import_enabled: false } });
    if (path === '/api/admin/agents') return route.fulfill({ json: [{ id: 'ag', name: 'Agente Teste', is_simulated: false }] });
    if (path.endsWith('/app-link/notice')) return route.fulfill({ json: NOTICE });
    if (path.endsWith('/app-link/start')) return route.fulfill({ json: { authorization: 'T'.repeat(40) } });
    if (path.endsWith('/app-link/state')) return route.fulfill({ json: { state: 'incomplete', revision: 4, notice: NOTICE } });
    if (path.endsWith('/app-link/identify')) return route.fulfill({ json: {
      account_id: '123', online_id: 'JogadorTeste', revision: 4, identity_proof: 'b'.repeat(64), notice: NOTICE } });
    if (path.endsWith('/app-link/confirm')) return route.fulfill({ json: { state: 'active' } });
    return route.fulfill({ json: [] });
  });
  return calls;
}

/** Segura a próxima resposta do caminho até chamar a função devolvida. */
async function hold(page: Page, path: string) {
  let release: () => void = () => undefined;
  const held = new Promise<void>((resolve) => { release = resolve; });
  await page.route(`**/app-link/${path}`, async (route) => { await held; await route.fallback(); });
  return () => release();
}

const wizard = (page: Page) => page.getByRole('dialog', { name: /Vincular PlayStation App ·/ });
const button = (page: Page, name: string) => wizard(page).getByRole('button', { name, exact: true });

async function open(page: Page) {
  await page.goto('/admin/contas-psn');
  await page.getByRole('button', { name: 'Ações', exact: true }).click();
  await page.getByRole('button', { name: 'Vincular PlayStation App' }).click();
  await expect(wizard(page)).toBeVisible();
}
async function toNotice(page: Page) {
  await button(page, 'Começar agora').click();
  await expect(page.locator('blockquote')).toBeVisible();
}
async function toCode(page: Page) {
  await toNotice(page);
  await page.getByRole('switch', { name: /autorizo o vínculo/ }).check();
  await button(page, 'Continuar').click();
}
async function toPassword(page: Page) {
  await toCode(page);
  await page.getByLabel('Código de acesso (NPSSO)').fill(CODE);
  await button(page, 'Continuar').click();
}
async function toName(page: Page) {
  await toPassword(page);
  await page.getByLabel('Sua senha').fill(PASSWORD);
  await button(page, 'Confirmar e consultar a conta').click();
  await expect(page.getByText('JogadorTeste')).toBeVisible();
}

/** Botão inteiro na tela e logo abaixo do conteúdo (sem vão no meio). */
async function actionsFollowContent(page: Page, name: string) {
  const primary = button(page, name);
  await expect(primary).toBeInViewport({ ratio: 1 });
  const gap = await primary.evaluate((element) => {
    const actions = element.parentElement!;
    return actions.getBoundingClientRect().top - actions.previousElementSibling!.getBoundingClientRect().bottom;
  });
  expect(gap, `vão acima de "${name}"`).toBeLessThanOrEqual(24);
  // Sem rolagem lateral em nenhuma área da janela.
  expect(await page.evaluate(() => [...document.querySelectorAll<HTMLElement>('dialog[open], dialog[open] *')]
    .filter((node) => ['auto', 'scroll'].includes(getComputedStyle(node).overflowX) && node.scrollWidth > node.clientWidth + 1)
    .map((node) => `${node.tagName}.${node.className} ${node.scrollWidth}>${node.clientWidth}`))).toEqual([]);
}

for (const viewport of [{ width: 390, height: 844 }, { width: 844, height: 390 }, { width: 820, height: 1180 }, { width: 1440, height: 900 }]) {
  test(`card 521 ${viewport.width}x${viewport.height}: botões visíveis e junto do conteúdo nos 6 passos`, async ({ page }) => {
    await page.setViewportSize(viewport);
    await mock(page);
    await open(page);
    await expect(button(page, 'Começar agora')).toBeInViewport({ ratio: 1 });
    await expect(button(page, 'Agora não')).toBeInViewport({ ratio: 1 });
    await expect(wizard(page).getByRole('button', { name: 'Fechar', exact: true })).toBeInViewport({ ratio: 1 });
    await toNotice(page);
    await actionsFollowContent(page, 'Continuar');
    await page.getByRole('switch', { name: /autorizo o vínculo/ }).check();
    await button(page, 'Continuar').click();
    await expect(button(page, 'Continuar')).toBeInViewport({ ratio: 1 });
    await expect(button(page, 'Voltar')).toBeInViewport({ ratio: 1 });
    await page.getByLabel('Código de acesso (NPSSO)').fill(CODE);
    await button(page, 'Continuar').click();
    await actionsFollowContent(page, 'Confirmar e consultar a conta');
    await page.getByLabel('Sua senha').fill(PASSWORD);
    await button(page, 'Confirmar e consultar a conta').click();
    await expect(page.getByText('JogadorTeste')).toBeVisible();
    await actionsFollowContent(page, 'É a minha conta, vincular');
    await button(page, 'É a minha conta, vincular').click();
    await expect(page.locator('b', { hasText: 'PlayStation App vinculado.' })).toBeVisible();
    await actionsFollowContent(page, 'Concluir');
    // A janela acompanha o conteúdo: não ocupa a tela toda num passo curto.
    if (viewport.height >= 800) expect((await wizard(page).boundingBox())!.height).toBeLessThan(viewport.height - 60);
  });
}

test('card 521: clique duplo faz um pedido só e senha e código não ficam guardados', async ({ page }) => {
  const calls = await mock(page);
  const logs: string[] = [];
  page.on('console', (message) => logs.push(message.text()));
  await open(page);
  await button(page, 'Começar agora').dblclick();
  await page.getByRole('switch', { name: /autorizo o vínculo/ }).check();
  await button(page, 'Continuar').click();
  await page.getByLabel('Código de acesso (NPSSO)').fill(CODE);
  await button(page, 'Continuar').click();
  await page.getByLabel('Sua senha').fill(PASSWORD);
  await button(page, 'Confirmar e consultar a conta').dblclick();
  await expect(page.getByText('JogadorTeste')).toBeVisible();
  await button(page, 'É a minha conta, vincular').dblclick();
  await expect(page.locator('b', { hasText: 'PlayStation App vinculado.' })).toBeVisible();
  for (const path of ['notice', 'start', 'identify', 'confirm']) expect(calls.filter((c) => c === path), path).toHaveLength(1);
  const kept = await page.evaluate(() => JSON.stringify([{ ...localStorage }, { ...sessionStorage }, document.cookie, location.href]));
  for (const secret of [CODE, PASSWORD]) {
    expect(kept).not.toContain(secret);
    expect(logs.join('\n')).not.toContain(secret);
  }
});

test('card 521: fechar limpa o código e a senha', async ({ page }) => {
  await mock(page);
  await open(page);
  await toPassword(page);
  await page.getByLabel('Sua senha').fill(PASSWORD);
  await wizard(page).getByRole('button', { name: 'Fechar', exact: true }).click();
  await expect(wizard(page)).toHaveCount(0);
  await page.getByRole('button', { name: 'Vincular PlayStation App' }).click();
  await toCode(page);
  await expect(page.getByLabel('Código de acesso (NPSSO)')).toHaveValue('');
});

test('card 521: erro libera os botões para tentar de novo', async ({ page }) => {
  const calls = await mock(page);
  await open(page);
  await page.route('**/app-link/notice', (route) => route.fulfill({ status: 500, json: {} }), { times: 1 });
  await button(page, 'Começar agora').click();
  await expect(page.getByRole('alert').first()).toBeVisible();
  await expect(button(page, 'Começar agora')).toBeEnabled();
  await toPassword(page);
  await page.getByLabel('Sua senha').fill(PASSWORD);
  await page.route('**/app-link/start', (route) => route.fulfill({ status: 403, json: { code: 'wrong_password' } }), { times: 1 });
  await button(page, 'Confirmar e consultar a conta').click();
  await expect(page.getByRole('alert').filter({ hasText: 'Verifique a senha' })).toBeVisible();
  expect(calls).not.toContain('identify');
});

test('card 521: ao acabar os 2 minutos a tela explica por que o botão desativou', async ({ page }) => {
  await page.clock.install();
  const calls = await mock(page);
  await open(page);
  await toName(page);
  await expect(page.getByText(EXPIRED)).toHaveCount(0);
  await page.clock.fastForward(121_000);
  await expect(page.getByText(EXPIRED)).toBeVisible();
  await expect(button(page, 'É a minha conta, vincular')).toBeDisabled();
  expect(calls).not.toContain('confirm');
  await button(page, 'Não é a minha conta').click();
  await expect(page.getByText(EXPIRED)).toHaveCount(0);
});

test('card 521: Esc não fecha a janela com pedido em andamento, nem repetido', async ({ page }) => {
  await mock(page);
  await open(page);
  const releaseNotice = await hold(page, 'notice');
  await button(page, 'Começar agora').click();
  for (let i = 0; i < 3; i += 1) await page.keyboard.press('Escape');
  await expect(wizard(page)).toBeVisible();
  releaseNotice();
  await page.getByRole('switch', { name: /autorizo o vínculo/ }).check();
  await button(page, 'Continuar').click();
  await page.getByLabel('Código de acesso (NPSSO)').fill(CODE);
  await button(page, 'Continuar').click();
  await page.getByLabel('Sua senha').fill(PASSWORD);
  const releaseIdentify = await hold(page, 'identify');
  await button(page, 'Confirmar e consultar a conta').click();
  await expect(page.getByRole('dialog', { name: 'PlayStation App', exact: true })).toBeVisible();
  for (let i = 0; i < 3; i += 1) await page.keyboard.press('Escape');
  await expect(wizard(page)).toBeVisible();
  releaseIdentify();
  await expect(page.getByText('JogadorTeste')).toBeVisible();
  await expect(page.getByRole('dialog', { name: 'PlayStation App', exact: true })).toBeHidden();
  await page.keyboard.press('Escape');
  await expect(wizard(page)).toHaveCount(0);
});

for (const viewport of [{ width: 360, height: 640 }, { width: 390, height: 844 }, { width: 844, height: 390 }, { width: 820, height: 1180 }, { width: 1440, height: 900 }]) {
  test(`card 521 ${viewport.width}x${viewport.height}: o aviso dos 2 minutos não cobre o título nem o "Fechar"`, async ({ page }) => {
    await page.setViewportSize(viewport);
    await page.clock.install();
    await mock(page);
    await open(page);
    await toName(page);
    await page.clock.fastForward(121_000);
    await expect(page.getByText(EXPIRED)).toBeVisible();
    // Quem está por cima no meio de cada um precisa ser o próprio elemento.
    for (const target of [wizard(page).getByRole('button', { name: 'Fechar', exact: true }), wizard(page).getByRole('heading', { level: 2 })]) {
      await expect.poll(() => target.evaluate((node) => {
        const box = node.getBoundingClientRect();
        return node.contains(document.elementFromPoint(box.left + box.width / 2, box.top + box.height / 2));
      })).toBe(true);
    }
    await expect(wizard(page).getByText(EXPIRED)).toBeInViewport({ ratio: 1 });
    await expect(button(page, 'Não é a minha conta')).toBeInViewport({ ratio: 1 });
  });
}
