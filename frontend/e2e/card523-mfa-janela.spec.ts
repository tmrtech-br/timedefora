import { expect, test, type Page } from '@playwright/test';

/** Card 523: o segundo fator abre numa janela por cima do vínculo do PlayStation App. */
async function setup(page: Page, { enabled, confirmDelay = 0 }: { enabled: boolean; confirmDelay?: number }) {
  const state = { enabled, verified: false, posts: [] as string[] };
  await page.route('**/api/**', async (route) => {
    const path = new URL(route.request().url()).pathname;
    const reply = (json: unknown) => route.fulfill({ json });
    if (route.request().method() === 'POST') state.posts.push(path);
    if (path === '/api/maintenance') return reply({ state: 'off' });
    if (path === '/api/features') return reply({ psapp_link_enabled: true, disabled_platforms: [] });
    if (path === '/api/me/session') return reply({ authenticated: true, user: { id: 'admin', username: 'admin', status: 'active', email_verified: true,
      roles: ['superadmin'], mfa_enabled: state.enabled, mfa_verified: state.verified, admin_mfa_required: false, permission_overrides: {} } });
    if (path === '/api/admin/psn-accounts') return reply([{ id: 'acc', agent_id: 'ag', agent_name: 'Agente', label: 'Conta PS5', status: 'linked', online_id: null,
      last_check_at: null, last_error: '', platforms: ['PS5'], app_link_status: 'incomplete', sony_tested: true }]);
    if (path === '/api/admin/psn-accounts/options') return reply({ chiaki_import_enabled: false });
    if (path.endsWith('/app-link/notice')) return reply({ version: 'v1', hash: 'a'.repeat(64), text: 'Aviso.' });
    if (path.endsWith('/app-link/start')) {
      if (!state.verified) return route.fulfill({ status: 403, json: { code: state.enabled ? 'mfa_required' : 'mfa_setup_required', detail: 'x' } });
      return reply({ authorization: 'T'.repeat(40), expires_at: '2030-01-01T00:00:00Z' });
    }
    if (path.endsWith('/app-link/state')) return reply({ state: 'incomplete', revision: 1, notice: {} });
    if (path.endsWith('/app-link/identify')) return reply({ account_id: '1', online_id: 'JogadorTeste', revision: 1, identity_proof: 'b'.repeat(64), notice: { version: 'v1', hash: 'a'.repeat(64), text: 'Aviso.' } });
    if (path === '/api/me/mfa/setup') return reply({ secret: 'ABCDEFGH', otpauth_uri: 'otpauth://totp/x?secret=ABCDEFGH' });
    if (path === '/api/me/mfa/confirm') { await new Promise((done) => setTimeout(done, confirmDelay)); state.enabled = true; state.verified = true; return reply({ recovery_codes: ['CODIGO0001', 'CODIGO0002'] }); }
    if (path === '/api/auth/mfa/verify') { state.verified = true; return reply({ ok: true }); }
    return reply([]);
  });
  await page.goto('/admin/contas-psn');
  await page.getByRole('button', { name: 'Ações', exact: true }).click();
  await page.getByRole('button', { name: 'Vincular PlayStation App' }).click();
  await page.getByRole('button', { name: 'Começar' }).click();
  await page.getByRole('switch', { name: /autorizo o vínculo/ }).check();
  await page.getByRole('button', { name: 'Continuar' }).click();
  await fillAndSend(page);
  return state;
}

async function fillAndSend(page: Page) {
  await page.getByLabel('Código de acesso (NPSSO)').fill('codigo-de-teste');
  await page.getByRole('button', { name: 'Continuar' }).click();
  await page.getByLabel('Sua senha').fill('Senha-de-teste-1');
  await page.getByRole('button', { name: 'Confirmar e consultar a conta' }).click();
}

async function typeCode(dialog: ReturnType<Page['getByRole']>) {
  await dialog.getByRole('textbox').first().click();
  await dialog.page().keyboard.type('123456', { delay: 400 });   // o campo avança de caixa no quadro seguinte, lento na webkit sem tela
}

for (const [name, size] of [['390', { width: 390, height: 844 }], ['820', { width: 820, height: 1180 }], ['1440', { width: 1440, height: 900 }], ['deitado', { width: 844, height: 390 }]] as const) {
  test(`sem MFA, ${name}: ativa na janela e continua o vínculo sem sair da tela`, async ({ page }) => {
    await page.setViewportSize(size);
    const state = await setup(page, { enabled: false });
    await page.getByRole('button', { name: 'Ativar MFA' }).click();
    const dialog = page.getByRole('dialog', { name: 'Ativar autenticação em dois fatores' });
    await dialog.getByRole('button', { name: 'Ativar autenticação em dois fatores' }).click();
    await expect(dialog.getByText('ABCDEFGH')).toBeVisible();
    expect(await dialog.evaluate((node) => node.scrollWidth - node.clientWidth)).toBeLessThanOrEqual(0);
    await page.screenshot({ path: `test-results/card523-mfa-${name}.png` });
    await typeCode(dialog);
    await dialog.getByRole('button', { name: 'Confirmar', exact: true }).click();
    // Os códigos de recuperação só saem pelo botão: fechar os perderia.
    await expect(dialog.getByText('CODIGO0001')).toBeVisible();
    await page.keyboard.press('Escape');
    await expect(dialog).toBeVisible();
    await expect(dialog.getByRole('button', { name: 'Fechar', exact: true })).toHaveCount(0);
    await dialog.getByRole('button', { name: 'Continuar' }).click();
    await expect(dialog).toHaveCount(0);
    await expect(page).toHaveURL(/\/admin\/contas-psn/);
    await expect(page.getByLabel('Código de acesso (NPSSO)')).toHaveValue('');
    await fillAndSend(page);
    await expect(page.getByText('JogadorTeste')).toBeVisible();
    expect(state.posts.filter((path) => path === '/api/me/mfa/confirm')).toHaveLength(1);
  });
}

async function confirmActivation(page: Page) {
  await page.getByRole('button', { name: 'Ativar MFA' }).click();
  const dialog = page.getByRole('dialog', { name: 'Ativar autenticação em dois fatores' });
  await dialog.getByRole('button', { name: 'Ativar autenticação em dois fatores' }).click();
  await expect(dialog.getByText('ABCDEFGH')).toBeVisible();
  await typeCode(dialog);
  await dialog.getByRole('button', { name: 'Confirmar', exact: true }).click();
  return dialog;
}

async function insistOnEscape(page: Page) {
  for (let i = 0; i < 6; i++) await page.keyboard.press('Escape');
}

test('ativação em andamento: não há Fechar e Esc não fecha', async ({ page }) => {
  await setup(page, { enabled: false, confirmDelay: 2000 });
  const dialog = await confirmActivation(page);
  await expect(dialog.getByRole('button', { name: 'Confirmando…' })).toBeVisible();
  await expect(dialog.getByRole('button', { name: 'Fechar', exact: true })).toHaveCount(0, { timeout: 500 });
  await insistOnEscape(page);
  await expect(dialog.getByText('CODIGO0001')).toBeVisible();
});

test('códigos na tela: Esc repetido não fecha', async ({ page }) => {
  await setup(page, { enabled: false });
  const dialog = await confirmActivation(page);
  await expect(dialog.getByText('CODIGO0001')).toBeVisible();
  await insistOnEscape(page);
  await expect(dialog.getByText('CODIGO0001')).toBeVisible();
  await expect(page.getByRole('dialog', { name: /Vincular PlayStation App/ })).toBeVisible();
});

test('com MFA: a janela pede só o código; Esc fecha só ela, sem salvar', async ({ page }) => {
  const state = await setup(page, { enabled: true });
  const openMfa = page.getByRole('button', { name: 'Confirmar MFA' });
  await openMfa.click();
  const dialog = page.getByRole('dialog', { name: 'Confirmar autenticação em dois fatores' });
  await expect(dialog.getByRole('img')).toHaveCount(0);
  await page.keyboard.press('Escape');
  await expect(dialog).toHaveCount(0);
  await expect(page.getByRole('dialog', { name: /Vincular PlayStation App/ })).toBeVisible();
  expect(state.posts).not.toContain('/api/auth/mfa/verify');
  await openMfa.click();
  await typeCode(dialog);
  await dialog.getByRole('button', { name: 'Confirmar', exact: true }).dblclick();   // clique duplo = 1 pedido
  await expect(dialog).toHaveCount(0);
  await expect(openMfa).toHaveCount(0);
  expect(state.posts.filter((path) => path === '/api/auth/mfa/verify')).toHaveLength(1);
  await fillAndSend(page);
  await expect(page.getByText('JogadorTeste')).toBeVisible();
  await expect(page).toHaveURL(/\/admin\/contas-psn/);
});
