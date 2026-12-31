import { continueOwnerRegistration } from './helpers/ownerActions';
import { expect, test, type Page } from '@playwright/test';
import { payoutReady } from './helpers/payout';

/** Cards 386/387: assistente de vínculo PSN (Conta Sony > PlayStation App > Consultar PS5), com o servidor simulado. */
const ID = 'acc-386';
const REDIRECT = `https://remoteplay.dl.playstation.net/remoteplay/redirect?code=${'x'.repeat(40)}`;
const VIEWPORTS = [
  { name: 'desktop', width: 1280, height: 860 },
  { name: 'iphone', width: 390, height: 844 },
  { name: 'android', width: 412, height: 915 },
];

type Acc = { status: string; sony_tested: boolean; app: string; queried: boolean; online_id: string | null };

async function mock(page: Page, opts: { finishFailures?: ({ code: string; detail: string })[]; testFails?: number; noPs5?: boolean } = {}) {
  const acc: Acc = { status: 'pending', sony_tested: false, app: 'incomplete', queried: false, online_id: null };
  const failures = [...(opts.finishFailures ?? [])];
  let testFails = opts.testFails ?? 0;
  const calls: string[] = [];
  await page.route('**/api/**', async (route) => {
    const req = route.request();
    const path = new URL(req.url()).pathname;
    const reply = (json: unknown, status = 200) => route.fulfill({ json, status });
    if (path === '/api/maintenance') return reply({ state: 'off' });
    if (path === '/api/features') return reply({ psapp_link_enabled: true, disabled_platforms: [] });
    if (path === '/api/me/session') return reply({ authenticated: true, user: { id: 'a', full_name: 'Admin', username: 'admin', email: 'a@e.test', status: 'active', email_verified: true, roles: ['superadmin'], mfa_enabled: true, mfa_verified: true, admin_mfa_required: false, permission_overrides: {} } });
    if (path === '/api/admin/agents') return reply([{ id: 'ag', name: 'Agente Sala', is_simulated: false }]);
    if (path === '/api/admin/psn-accounts/options') return reply({ chiaki_import_enabled: false });
    if (path === '/api/admin/psn-accounts') return reply([{ id: ID, agent_id: 'ag', agent_name: 'Agente Sala', label: 'Conta PS5', status: acc.status, online_id: acc.online_id,
      last_check_at: null, last_error: '', platforms: ['PS5'], app_link_status: acc.app, app_link_cleanup_pending: false, sony_tested: acc.sony_tested, ps5_queried: acc.queried }]);
    const sub = path.replace(`/api/admin/psn-accounts/${ID}`, '');
    if (sub !== path) calls.push(`${req.method()} ${sub}`);
    if (sub === '/login/start') return reply({ login_url: 'https://ca.account.sony.com/authorize?x=1' });
    if (sub === '/login/finish') {
      const failure = failures.shift();
      if (failure) return reply(failure, 422);
      acc.status = 'linked'; acc.online_id = 'JogadorPS5'; acc.sony_tested = false;
      return reply({ id: ID, status: 'linked' });
    }
    if (sub === '/test') {
      if (testFails > 0) { testFails -= 1; return reply({ ok: false, message: 'A Sony não confirmou o login.' }); }
      acc.sony_tested = true; return reply({ ok: true, message: 'Conta verificada na Sony.' });
    }
    if (sub === '/devices') {
      if (!acc.sony_tested || acc.app !== 'active') return reply({ code: 'psapp_not_linked', detail: 'Vincule o PlayStation App à conta antes de consultar o PS5.' }, 409);
      if (opts.noPs5) return reply({ ok: true, devices: [] });
      acc.queried = true;
      return reply({ ok: true, devices: [{ platform: 'PS5', duid: 'D'.repeat(64), name: 'PS5 da Sala', remoteplay_enabled: true }] });
    }
    return reply([]);
  });
  return { acc, calls };
}

async function open(page: Page) {
  await page.goto('/admin/contas-psn');
  await page.getByRole('button', { name: 'Ações', exact: true }).click();
  const dialog = page.getByRole('dialog', { name: /Ações da conta Conta PS5/ });
  return dialog;
}

test('bloqueia etapa seguinte até o sucesso da anterior; URL inválida e expirada são recuperáveis; vínculo completo só após consultar o PS5', async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 860 });
  const { acc, calls } = await mock(page, {
    finishFailures: [{ code: 'psn_login_failed', detail: 'URL inválida: copie o endereço completo da página de retorno da Sony.' },
      { code: 'login_expired', detail: 'Clique em "Fazer login Sony" de novo (prazo: 10 minutos).' }],
    testFails: 1,
  });
  const dialog = await open(page);

  // etapas seguintes bloqueadas
  await expect(dialog.getByRole('button', { name: /^Etapa 2/ })).toBeDisabled();
  await expect(dialog.getByRole('button', { name: /^Etapa 3/ })).toBeDisabled();
  await expect(dialog.getByRole('button', { name: 'Validar e testar login' })).toBeDisabled();

  await dialog.getByRole('button', { name: 'Iniciar login Sony' }).click();
  await expect(dialog.getByRole('link', { name: 'Abrir login Sony' })).toHaveAttribute('href', /ca\.account\.sony\.com/);
  const url = dialog.getByLabel('Cole a URL aqui e valide.');

  // 1) URL inválida: erro claro e o texto colado permanece
  await url.fill('https://errado.exemplo/');
  await dialog.getByRole('button', { name: 'Validar e testar login' }).click();
  await expect(dialog.getByRole('alert')).toContainText('URL inválida');
  await expect(url).toHaveValue('https://errado.exemplo/');

  // 2) URL expirada: pede novo login e limpa o campo
  await url.fill(REDIRECT);
  await dialog.getByRole('button', { name: 'Validar e testar login' }).click();
  await expect(dialog.getByRole('alert')).toContainText('expirou');
  await dialog.getByRole('button', { name: 'Gerar novo login Sony' }).click();
  await expect(dialog.getByRole('link', { name: 'Abrir login Sony' })).toBeVisible();

  // 3) login feito, mas o teste falha: o vínculo Sony NÃO é aceito e o App continua bloqueado
  await dialog.getByLabel('Cole a URL aqui e valide.').fill(REDIRECT);
  await dialog.getByRole('button', { name: 'Validar e testar login' }).click();
  await expect(dialog.getByRole('alert')).toContainText('A Sony não confirmou o login');
  await expect(dialog.getByRole('button', { name: /^Etapa 2/ })).toBeDisabled();
  expect(acc.sony_tested).toBe(false);

  // 4) reteste ok: libera o PlayStation App
  await dialog.getByRole('button', { name: 'Testar novamente' }).click();
  await expect(dialog.getByRole('status').filter({ hasText: 'testado com sucesso' })).toBeVisible();
  await expect(dialog.getByRole('button', { name: /^Etapa 2/ }).first()).toBeEnabled();
  await expect(dialog.getByRole('button', { name: /^Etapa 3/ })).toBeDisabled();
  expect(calls.filter((c) => c === 'POST /login/finish')).toHaveLength(3);

  // 5) PlayStation App vinculado (fluxo próprio, simulado no servidor) libera Consultar PS5
  acc.app = 'active';
  await page.reload();
  await page.getByRole('button', { name: 'Ações', exact: true }).click();
  const again = page.getByRole('dialog', { name: /Ações da conta Conta PS5/ });
  await again.getByRole('button', { name: 'Consultar PS5', exact: true }).click();
  await expect(again.getByRole('list', { name: 'PS5 encontrados' })).toContainText('PS5 da Sala');
  await expect(again.getByText('Vínculo PSN completo')).toBeVisible();
});

test('consulta sem PS5 não conclui o vínculo e permite tentar de novo', async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 860 });
  const { acc } = await mock(page, { noPs5: true });
  acc.status = 'linked'; acc.sony_tested = true; acc.app = 'active'; acc.online_id = 'JogadorPS5';
  const dialog = await open(page);
  await dialog.getByRole('button', { name: 'Consultar PS5', exact: true }).click();
  await expect(dialog.getByRole('alert')).toContainText('nenhum PS5');
  await expect(dialog.getByText('Vínculo PSN completo')).toHaveCount(0);
  await expect(dialog.getByRole('button', { name: 'Tentar novamente' })).toBeVisible();
});

for (const viewport of VIEWPORTS) {
  test(`layout do assistente em ${viewport.name} sem rolagem horizontal`, async ({ page }) => {
    await page.setViewportSize({ width: viewport.width, height: viewport.height });
    const { acc } = await mock(page);
    const dialog = await open(page);
    await dialog.getByRole('button', { name: 'Iniciar login Sony' }).click();
    await dialog.getByLabel('Cole a URL aqui e valide.').fill(REDIRECT);
    await page.screenshot({ path: `test-results/card386/${viewport.name}-login.png` });
    acc.status = 'linked'; acc.sony_tested = true; acc.online_id = 'JogadorPS5';
    await page.reload();
    await page.getByRole('button', { name: 'Ações', exact: true }).click();
    await dialog.getByRole('button', { name: /^Etapa 2/ }).first().click();
    await expect(dialog.getByRole('heading', { name: /PlayStation App: autorize/ })).toBeVisible();
    const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
    expect(overflow).toBeLessThanOrEqual(1);
    const dialogOverflow = await dialog.evaluate((el) => el.scrollWidth - el.clientWidth);
    expect(dialogOverflow).toBeLessThanOrEqual(1);
    await page.screenshot({ path: `test-results/card386/${viewport.name}-app.png`, fullPage: false });
    await dialog.getByRole('button', { name: /^Etapa 1/ }).click();
    await page.screenshot({ path: `test-results/card386/${viewport.name}-sony.png`, fullPage: false });
  });
}

/** Card 387: portal do proprietário, etapa 2 (Configurações de uso). */
async function ownerMock(page: Page, state: { tested: boolean; app: boolean; profile: boolean }) {
  const consoleRow = { id: 'console', code: 'PS5-01', name: 'PS5 de teste', platform_code: 'PS5', agent_id: 'ag', agent_state: 'assigned',
    owner_requested_psn_account_id: 'psn', psn_account_id: null, review_status: 'draft' };
  let profileCalls = 0;
  await page.route('**/api/**', (route) => {
    const request = route.request();
    const path = new URL(request.url()).pathname;
    const reply = (json: unknown, status = 200) => route.fulfill({ json, status });
    if (path === '/api/maintenance') return reply({ state: 'off' });
    if (path === '/api/features') return reply({ psapp_link_enabled: true, disabled_platforms: [] });
    if (path === '/api/me/session') return reply({ authenticated: true, user: { id: 'owner', username: 'dono', roles: ['owner'], email_verified: true } });
    if (path === '/api/owner/program-terms') return reply({ accepted_at: '2026-11-01T12:00:00Z', is_owner: true });
    if (path === '/api/owner/consoles') return reply([consoleRow]);
    if (path === '/api/owner/consoles/console/review') return reply({ status: 'draft', agent_state: 'assigned', pending: {}, pending_windows: [], missing: [],
      setup: { connection: true, psn: true, games: false, price: false, availability: false },
      step2: { account_selected: true, sony_linked: true, sony_tested: state.tested, psapp_linked: state.tested && state.app, ps5_queried: state.tested && state.app,
        profile_filled: state.profile, can_continue: state.tested && state.app && state.profile } });
    if (path === '/api/owner/psn-accounts') return reply([{ id: 'psn', label: 'Conta do dono', online_id: 'DonoPS5', status: 'linked', agent_id: 'ag',
      sony_tested: state.tested, app_link_status: state.app ? 'active' : 'incomplete', app_link_cleanup_pending: false, ps5_queried: state.tested && state.app }]);
    if (path === '/api/owner/consoles/console/games') return reply({ games: [], drafts: [], assignments: [] });
    if (path === '/api/owner/consoles/console/availability') return route.fulfill({ body: 'null', contentType: 'application/json' });
    if (path === '/api/owner/consoles/console/profile') { profileCalls += 1; return reply({ profile: null, version: 0, requirement_enabled: true }); }
    return reply([]);
  });
  return { profileCalls: () => profileCalls };
}

for (const [name, state, blocked] of [
  ['sem teste Sony', { tested: false, app: false, profile: false }, true],
  ['sem PlayStation App', { tested: true, app: false, profile: false }, true],
  ['vínculo completo', { tested: true, app: true, profile: false }, false],
] as const) {
  test(`proprietário: perfil do console ${name}`, async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 844 });
    await ownerMock(page, state);
    await payoutReady(page);
    await page.goto('/proprietario#cadastro');
    await continueOwnerRegistration(page);
    await page.getByRole('button', { name: /Configurações de uso/ }).first().click();
    const profile = page.getByRole('region', { name: 'Perfil do console' });
    await expect(profile).toBeVisible();
    const open = profile.getByRole('button', { name: 'Cadastrar perfil' });
    if (blocked) { await expect(open).toBeDisabled(); await expect(profile.getByRole('status').filter({ hasText: /Vincule/ })).toBeVisible(); }
    else { await expect(open).toBeEnabled(); await open.click(); await expect(profile.getByLabel('Nome na PSN (Online ID)')).toHaveValue('DonoPS5'); }
    // "Salvar e continuar" fica abaixo do card do perfil e só libera com tudo validado
    const save = page.getByRole('button', { name: 'Salvar e continuar', exact: true });
    await expect(save).toBeDisabled();
    const profileBox = await profile.boundingBox();
    const saveBox = await save.boundingBox();
    expect((saveBox?.y ?? 0)).toBeGreaterThan((profileBox?.y ?? 0));
    const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
    expect(overflow).toBeLessThanOrEqual(1);
    await profile.scrollIntoViewIfNeeded();
    await page.screenshot({ path: `test-results/card386/owner-perfil-${state.tested ? (state.app ? 'completo' : 'sem-app') : 'sem-sony'}.png` });
  });
}

test('card 506: validar a conta Sony bloqueia a tela até a resposta, sem fechar no Esc', async ({ page }) => {
  await mock(page);
  await page.route('**/login/finish', async (route) => {
    await new Promise((resolve) => setTimeout(resolve, 3000));
    await route.fallback();
  });
  const dialog = await open(page);
  await dialog.getByRole('button', { name: 'Iniciar login Sony' }).click();
  await dialog.getByLabel('Cole a URL aqui e valide.').fill(REDIRECT);
  await dialog.getByRole('button', { name: 'Validar e testar login' }).click();
  const busy = page.getByRole('dialog', { name: 'Validando conta Sony' });
  await expect(busy).toBeVisible();
  for (let i = 0; i < 3; i += 1) await page.keyboard.press('Escape');
  await expect(busy).toBeVisible();
  await expect(busy).toBeHidden({ timeout: 15_000 });
  await expect(dialog).toBeVisible();
});

test('card 506: "Testar novamente" bloqueia a tela e a janela de baixo mantém a largura', async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 860 });
  const { acc } = await mock(page);
  acc.status = 'linked'; acc.sony_tested = true; acc.online_id = 'JogadorPS5';
  await page.route('**/test', async (route) => {
    await new Promise((resolve) => setTimeout(resolve, 3000));
    await route.fallback();
  });
  const dialog = await open(page);
  await dialog.getByRole('button', { name: /^Etapa 1/ }).click();
  const retest = dialog.getByRole('button', { name: 'Testar novamente' });
  await expect(retest).toBeVisible();
  const width = async () => Math.round((await page.locator('dialog[open]').first().boundingBox())!.width);
  const before = await width();
  await retest.click();
  const busy = page.getByRole('dialog', { name: 'Validando conta Sony' });
  await expect(busy).toBeVisible();
  expect(await width()).toBe(before);
  await expect(busy).toBeHidden({ timeout: 15_000 });
});
