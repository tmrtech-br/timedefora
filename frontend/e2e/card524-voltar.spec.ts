// Card 524: o "Voltar" do Android não fecha as janelas de MFA e de Pix no meio do pedido. API sempre mockada.
// O "Voltar" pede o fechamento do <dialog> sem gerar tecla. No Chromium de mesa o mesmo pedido sai do Esc,
// então o ouvinte de teclado da tela é silenciado: sobra só o pedido de fechamento, como no aparelho.
import { expect, type Locator, type Page, test } from '@playwright/test';
import { mock, open } from './helpers/card504';

test.beforeEach(async ({ page }) => {
  await page.addInitScript(() => {
    window.addEventListener('keydown', (event) => { if (event.key === 'Escape') event.stopImmediatePropagation(); }, true);
  });
});

async function back(page: Page, times = 8) {
  for (let i = 0; i < times; i += 1) await page.keyboard.press('Escape');
  await page.waitForTimeout(150); // o evento `close` é assíncrono
}

/** A janela está aberta e é a de cima: recebe o clique no próprio centro. */
async function onTop(dialog: Locator) {
  await expect(dialog).toBeVisible();
  await expect.poll(() => dialog.evaluate((node) => {
    const box = node.getBoundingClientRect();
    return node.contains(document.elementFromPoint(box.left + box.width / 2, box.top + box.height / 2));
  })).toBe(true);
}

const SIZES = [['390', { width: 390, height: 844 }], ['820', { width: 820, height: 1180 }], ['1440', { width: 1440, height: 900 }], ['deitado', { width: 844, height: 390 }]] as const;

async function mfaSetup(page: Page, { enabled = false, fail = false } = {}) {
  let release = () => {};
  const hold = new Promise<void>((resolve) => { release = resolve; });
  const state = { enabled, verified: false };
  await page.route('**/api/**', async (route) => {
    const path = new URL(route.request().url()).pathname;
    const reply = (json: unknown) => route.fulfill({ json });
    const refuse = () => route.fulfill({ status: 400, json: { code: 'invalid_code', detail: 'Código recusado.' } });
    if (path === '/api/maintenance') return reply({ state: 'off' });
    if (path === '/api/features') return reply({ psapp_link_enabled: true, disabled_platforms: [] });
    if (path === '/api/me/session') return reply({ authenticated: true, user: { id: 'admin', username: 'admin', status: 'active', email_verified: true,
      roles: ['superadmin'], mfa_enabled: state.enabled, mfa_verified: state.verified, admin_mfa_required: false, permission_overrides: {} } });
    if (path === '/api/admin/psn-accounts') return reply([{ id: 'acc', agent_id: 'ag', agent_name: 'Agente', label: 'Conta PS5', status: 'linked', online_id: null,
      last_check_at: null, last_error: '', platforms: ['PS5'], app_link_status: 'incomplete', sony_tested: true }]);
    if (path === '/api/admin/psn-accounts/options') return reply({ chiaki_import_enabled: false });
    if (path.endsWith('/app-link/notice')) return reply({ version: 'v1', hash: 'a'.repeat(64), text: 'Aviso.' });
    if (path.endsWith('/app-link/start')) return route.fulfill({ status: 403, json: { code: state.enabled ? 'mfa_required' : 'mfa_setup_required', detail: 'x' } });
    if (path.endsWith('/app-link/state')) return reply({ state: 'incomplete', revision: 1, notice: {} });
    if (path === '/api/me/mfa/setup') return reply({ secret: 'ABCDEFGH', otpauth_uri: 'otpauth://totp/x?secret=ABCDEFGH' });
    if (path === '/api/me/mfa/confirm') { await hold; if (fail) return refuse(); state.enabled = state.verified = true; return reply({ recovery_codes: ['CODIGO0001', 'CODIGO0002'] }); }
    if (path === '/api/auth/mfa/verify') { await hold; return refuse(); }
    return reply([]);
  });
  await page.goto('/admin/contas-psn');
  await page.getByRole('button', { name: 'Ações', exact: true }).click();
  await page.getByRole('button', { name: 'Vincular PlayStation App' }).click();
  await page.getByRole('button', { name: 'Começar' }).click();
  await page.getByRole('switch', { name: /autorizo o vínculo/ }).check();
  await page.getByRole('button', { name: 'Continuar' }).click();
  await page.getByLabel('Código de acesso (NPSSO)').fill('codigo-de-teste');
  await page.getByRole('button', { name: 'Continuar' }).click();
  await page.getByLabel('Sua senha').fill('Senha-de-teste-1');
  await page.getByRole('button', { name: 'Confirmar e consultar a conta' }).click();
  await page.getByRole('button', { name: enabled ? 'Confirmar MFA' : 'Ativar MFA' }).click();
  const dialog = page.getByRole('dialog', { name: enabled ? 'Confirmar autenticação em dois fatores' : 'Ativar autenticação em dois fatores' });
  if (!enabled) await dialog.getByRole('button', { name: 'Ativar autenticação em dois fatores' }).click();
  await dialog.getByRole('textbox').first().click();
  await page.keyboard.type('123456', { delay: 100 });
  await dialog.getByRole('button', { name: 'Confirmar', exact: true }).click();
  await expect(dialog.getByRole('button', { name: 'Confirmando…' })).toBeVisible();
  return { dialog, release, wizard: page.getByRole('dialog', { name: /Vincular PlayStation App/ }) };
}

for (const [name, size] of SIZES) {
  test(`MFA, ${name}: Voltar durante a ativação e com os códigos na tela não fecha`, async ({ page }) => {
    await page.setViewportSize(size);
    const { dialog, release, wizard } = await mfaSetup(page);
    await back(page);
    await onTop(dialog);
    await expect(wizard).toBeVisible();
    release();
    await expect(dialog.getByText('CODIGO0001')).toBeVisible();
    await back(page);
    await onTop(dialog);
    await expect(dialog.getByText('CODIGO0001')).toBeVisible();
    await expect(wizard).toBeVisible();
    await dialog.getByRole('button', { name: 'Continuar' }).click();
    await expect(dialog).toHaveCount(0);
    await expect(wizard).toBeVisible();
  });
}

test('MFA: se o navegador fechar as janelas, elas reabrem com os códigos', async ({ page }) => {
  const { dialog, release, wizard } = await mfaSetup(page);
  release();
  await expect(dialog.getByText('CODIGO0001')).toBeVisible();
  await page.evaluate(() => [...document.querySelectorAll('dialog[open]')].reverse().forEach((node) => (node as HTMLDialogElement).close()));
  await onTop(dialog);
  await expect(dialog.getByText('CODIGO0001')).toBeVisible();
  await expect(wizard).toBeVisible();
});

for (const enabled of [false, true]) {
  test(`MFA: Voltar durante ${enabled ? 'a confirmação do código' : 'a ativação'} com recusa mostra o erro e libera a janela`, async ({ page }) => {
    const { dialog, release, wizard } = await mfaSetup(page, { enabled, fail: true });
    await back(page);
    await onTop(dialog);
    release();
    await expect(dialog.getByText('Código recusado.')).toBeVisible();
    await expect(wizard).toBeVisible();
    // Sem pedido em andamento, o Voltar volta a fechar só a janela do MFA.
    await back(page, 1);
    await expect(dialog).toHaveCount(0);
    await expect(wizard).toBeVisible();
  });
}

async function pixSetup(page: Page, { fail = false } = {}) {
  let release = () => {};
  const hold = new Promise<void>((resolve) => { release = resolve; });
  const state = { pix: false };
  await mock(page, { draftStep: 8, review: { status: 'approved', approved_at: '2026-12-01T00:00:00Z', is_published: false, tests_validated: true,
    pending_windows: [], network: { passed: true }, detections: { total: 1, approved: 1, missing: 0, submitted: 0, unsent: 0 },
    publication_games: { offered_count: 1, excluded_games: [] } } });
  await page.route('**/api/owner/consoles/*/diagnostics', (route) => route.fulfill({ json: { run: null, validation: { validated_at: new Date().toISOString() } } }));
  await page.route('**/api/owner/payout-destination', async (route) => {
    if (route.request().method() !== 'PUT') return route.fulfill({ json: state.pix ? { kind: 'pix', masked: '***', updated_at: new Date().toISOString() } : null });
    await hold;
    if (fail) return route.fulfill({ status: 400, json: { code: 'invalid_password', detail: 'x' } });
    state.pix = true;
    return route.fulfill({ json: { ok: true } });
  });
  await open(page);
  await expect(page.getByText('Etapa 10 de 10')).toBeVisible();
  const dialog = page.getByRole('dialog', { name: 'Cadastrar chave Pix' });
  const opener = page.getByRole('button', { name: 'Cadastrar Pix' }).first();
  await opener.click();
  await dialog.getByRole('textbox', { name: /^Chave Pix/ }).fill('123.456.789-09');
  await dialog.getByLabel(/^Senha atual/).fill('Senha-de-teste-1');
  return { dialog, release, opener };
}

/** `true` quando o navegador mostraria o aviso "alterações não salvas" ao sair da página. */
const warnsOnLeave = (page: Page) => page.evaluate(() => !window.dispatchEvent(new Event('beforeunload', { cancelable: true })));

for (const [name, size] of SIZES) {
  test(`Pix, ${name}: Voltar durante o salvamento não fecha e a recusa aparece`, async ({ page }) => {
    await page.setViewportSize(size);
    const { dialog, release, opener } = await pixSetup(page, { fail: true });
    await dialog.getByRole('button', { name: /Salvar chave Pix/ }).click();
    await expect(dialog.locator('button[aria-busy="true"]')).toBeVisible();
    await back(page);
    await onTop(dialog);
    release();
    await expect(page.getByText('Confirme sua senha atual para alterar').first()).toBeVisible();
    await expect(dialog.getByRole('textbox', { name: /^Chave Pix/ })).toHaveValue('123.456.789-09');
    await back(page, 1);
    await expect(dialog).toHaveCount(0);
    await opener.click();
    await expect(dialog).toBeVisible();
  });
}

test('Pix: se o navegador fechar a janela no meio do salvamento, ela reabre com o que foi digitado', async ({ page }) => {
  const { dialog, release } = await pixSetup(page);
  await dialog.getByRole('button', { name: /Salvar chave Pix/ }).click();
  await expect(dialog.locator('button[aria-busy="true"]')).toBeVisible();
  await page.locator('dialog[open]').evaluate((node) => (node as HTMLDialogElement).close());
  await onTop(dialog);
  await expect(dialog.getByRole('textbox', { name: /^Chave Pix/ })).toHaveValue('123.456.789-09');
  release();
  await expect(dialog).toHaveCount(0);
});

test('Pix: digitar e salvar na janela não deixa o aviso de alterações não salvas', async ({ page }) => {
  const { dialog, release } = await pixSetup(page);
  expect(await warnsOnLeave(page)).toBe(false);
  release();
  await dialog.getByRole('button', { name: /Salvar chave Pix/ }).click();
  await expect(dialog).toHaveCount(0);
  expect(await warnsOnLeave(page)).toBe(false);
});
