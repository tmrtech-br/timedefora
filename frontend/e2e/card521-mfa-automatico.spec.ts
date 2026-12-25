import { expect, test, type Page } from '@playwright/test';

/** Card 521: quando o servidor exige o segundo fator, a janela de MFA abre sozinha. API sempre mockada. */
async function setup(page: Page, { enabled = true, refuse = 'start', mode = 'link' } = {}) {
  const state = { enabled, verified: false, posts: [] as string[] };
  await page.route('**/api/**', async (route) => {
    const path = new URL(route.request().url()).pathname;
    const reply = (json: unknown) => route.fulfill({ json });
    const deny = () => route.fulfill({ status: 403, json: { code: state.enabled ? 'mfa_required' : 'mfa_setup_required', detail: 'x' } });
    if (route.request().method() === 'POST') state.posts.push(path);
    if (path === '/api/maintenance') return reply({ state: 'off' });
    if (path === '/api/features') return reply({ psapp_link_enabled: true, disabled_platforms: [] });
    if (path === '/api/me/session') return reply({ authenticated: true, user: { id: 'admin', username: 'admin', status: 'active', email_verified: true,
      roles: ['superadmin'], mfa_enabled: state.enabled, mfa_verified: state.verified, admin_mfa_required: false, permission_overrides: {} } });
    if (path === '/api/admin/psn-accounts') return reply([{ id: 'acc', agent_id: 'ag', agent_name: 'Agente', label: 'Conta PS5', status: 'linked', online_id: null,
      last_check_at: null, last_error: '', platforms: ['PS5'], app_link_status: mode === 'revoke' ? 'active' : 'incomplete', sony_tested: true }]);
    if (path === '/api/admin/psn-accounts/options') return reply({ chiaki_import_enabled: false });
    if (path.endsWith('/app-link/notice')) return reply({ version: 'v1', hash: 'a'.repeat(64), text: 'Aviso.' });
    if (path.endsWith('/app-link/start')) {
      if (refuse === 'start' && !state.verified) return deny();
      return reply({ authorization: 'T'.repeat(40), expires_at: '2030-01-01T00:00:00Z' });
    }
    if (path.endsWith('/app-link/state')) return reply({ state: 'incomplete', revision: 1, notice: {} });
    if (path.endsWith('/app-link/identify')) return reply({ account_id: '1', online_id: 'JogadorTeste', revision: 1, identity_proof: 'b'.repeat(64), notice: { version: 'v1', hash: 'a'.repeat(64), text: 'Aviso.' } });
    if (path.endsWith('/app-link/confirm') && refuse === 'confirm' && !state.verified) return deny();
    if (path === '/api/auth/mfa/verify') { state.verified = true; return reply({ ok: true }); }
    return reply([]);
  });
  await page.goto('/admin/contas-psn');
  await page.getByRole('button', { name: 'Ações', exact: true }).click();
  if (mode === 'revoke') await page.getByRole('button', { name: /^Etapa 2/ }).click();
  await page.getByRole('button', { name: mode === 'revoke' ? 'Desvincular PlayStation App' : 'Vincular PlayStation App', exact: true }).click();
  return state;
}

const wizard = (page: Page) => page.getByRole('dialog', { name: /PlayStation App · / });
const mfa = (page: Page) => page.getByRole('dialog', { name: 'Confirmar autenticação em dois fatores' });
const npsso = (page: Page) => page.getByLabel('Código de acesso (NPSSO)');

async function toPassword(page: Page) {
  await page.getByRole('button', { name: 'Começar' }).click();
  await page.getByRole('switch', { name: /autorizo o vínculo/ }).check();
  await page.getByRole('button', { name: 'Continuar' }).click();
  await fillCode(page);
}

async function fillCode(page: Page) {
  await npsso(page).fill('codigo-de-teste');
  await page.getByRole('button', { name: 'Continuar' }).click();
  await page.getByLabel('Sua senha').fill('Senha-de-teste-1');
}

async function verify(page: Page) {
  await mfa(page).getByRole('textbox').first().click();
  await page.keyboard.type('123456', { delay: 100 });
  await mfa(page).getByRole('button', { name: 'Confirmar', exact: true }).click();
  await expect(mfa(page)).toHaveCount(0);
}

const focusInside = (page: Page) => mfa(page).evaluate((node) => node.contains(document.activeElement));

/** Senha e código não vão para o armazenamento, a URL nem o console. */
async function nothingLeaked(page: Page, logs: string[]) {
  const seen = await page.evaluate(() => JSON.stringify([{ ...localStorage }, { ...sessionStorage }, location.href, document.cookie]));
  for (const secret of ['codigo-de-teste', 'Senha-de-teste-1']) expect(seen + logs.join()).not.toContain(secret);
}

for (const [name, size] of [['390', { width: 390, height: 844 }], ['820', { width: 820, height: 1180 }], ['1440', { width: 1440, height: 900 }], ['deitado', { width: 844, height: 390 }]] as const) {
  test(`${name}: a janela de MFA abre sozinha, com foco, e o fluxo termina`, async ({ page }) => {
    const logs: string[] = [];
    page.on('console', (message) => logs.push(message.text()));
    await page.setViewportSize(size);
    const state = await setup(page);
    await toPassword(page);
    await page.getByRole('button', { name: 'Confirmar e consultar a conta' }).dblclick();
    await expect(mfa(page)).toBeVisible();
    await expect.poll(() => focusInside(page)).toBe(true);
    expect(state.posts.filter((path) => path.endsWith('/app-link/start'))).toHaveLength(1);
    await page.screenshot({ path: `test-results/card521-mfa-auto-${name}.png` });
    await verify(page);
    await expect(page.getByRole('status').filter({ hasText: 'MFA confirmado: cole o código de novo e digite a senha.' })).toBeVisible();
    await expect(npsso(page)).toBeEnabled();
    await expect(npsso(page)).toHaveValue('');
    await nothingLeaked(page, logs);
    await page.screenshot({ path: `test-results/card521-mfa-confirmado-${name}.png` });
    await fillCode(page);
    await expect(page.getByLabel('Sua senha')).toHaveValue('Senha-de-teste-1');
    await page.getByRole('button', { name: 'Confirmar e consultar a conta' }).click();
    await expect(page.getByText('JogadorTeste')).toBeVisible();
    await expect(page.getByText(/MFA confirmado/)).toHaveCount(0);
  });

  test(`${name}: fechando a janela de MFA, os campos ficam bloqueados com o recado`, async ({ page }) => {
    await page.setViewportSize(size);
    await setup(page);
    await toPassword(page);
    await page.getByRole('button', { name: 'Confirmar e consultar a conta' }).click();
    await expect(mfa(page)).toBeVisible();
    await page.keyboard.press('Escape');
    await expect(mfa(page)).toHaveCount(0);
    await expect(wizard(page)).toBeVisible();
    await expect(npsso(page)).toBeDisabled();
    await expect(page.getByRole('button', { name: 'Continuar' })).toBeDisabled();
    await expect(page.getByRole('alert').filter({ hasText: 'Confirme o autenticador' })).toBeVisible();
    await expect(page.getByText('Para continuar, clique em Confirmar MFA.')).toBeVisible();
    await page.screenshot({ path: `test-results/card521-mfa-bloqueado-${name}.png` });
    // Voltar e avançar não perdem o bloqueio nem reabrem a janela sozinha.
    await page.getByRole('button', { name: 'Voltar' }).click();
    await page.getByRole('button', { name: 'Continuar' }).click();
    await expect(npsso(page)).toBeDisabled();
    await expect(mfa(page)).toHaveCount(0);
    await page.getByRole('button', { name: 'Confirmar MFA' }).click();
    await verify(page);
    await expect(npsso(page)).toBeEnabled();
  });
}

test('MFA exigido ao vincular (passo 5): volta ao código, porque a autorização anterior não vale mais', async ({ page }) => {
  await setup(page, { refuse: 'confirm' });
  await toPassword(page);
  await page.getByRole('button', { name: 'Confirmar e consultar a conta' }).click();
  await page.getByRole('button', { name: 'É a minha conta, vincular' }).click();
  await expect(mfa(page)).toBeVisible();
  await verify(page);
  await expect(npsso(page)).toHaveValue('');
  await expect(page.getByText('MFA confirmado: cole o código de novo e digite a senha.')).toBeVisible();
});

test('desvincular: a janela de MFA abre sozinha e pede só a senha de novo', async ({ page }) => {
  await setup(page, { mode: 'revoke' });
  await page.getByLabel('Sua senha').fill('Senha-de-teste-1');
  await page.getByRole('button', { name: 'Desvincular', exact: true }).click();
  await expect(mfa(page)).toBeVisible();
  await page.keyboard.press('Escape');
  await expect(page.getByLabel('Sua senha')).toBeDisabled();
  await expect(page.getByLabel('Sua senha')).toHaveValue('');
  await page.getByRole('button', { name: 'Confirmar MFA' }).click();
  await verify(page);
  await expect(page.getByText('MFA confirmado: digite de novo a senha.')).toBeVisible();
  await expect(page.getByLabel('Sua senha')).toBeEnabled();
});
