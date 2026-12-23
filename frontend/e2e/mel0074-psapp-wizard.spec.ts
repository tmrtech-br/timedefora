import { expect, test, type Page } from '@playwright/test';

const ACCOUNT = 'acc-mel0074';
const NOTICE = { version: 'ps-app-v1', hash: 'a'.repeat(64),
  text: 'Autorizar esta integração permite acesso à sua conta PlayStation. Em caso de dúvidas, consulte os Termos de Serviço da PlayStation: https://www.playstation.com/pt-br/legal/terms-of-service/' };

async function mock(page: Page, opts: { identifyError?: { status: number; code: string }; linked?: boolean } = {}) {
  const calls: { path: string; body: Record<string, unknown> | null; header?: string }[] = [];
  let status = opts.linked ? 'active' : 'incomplete';
  await page.route('**/api/**', async (route) => {
    const request = route.request();
    const path = new URL(request.url()).pathname;
    const body = request.method() === 'POST' ? (request.postDataJSON() as Record<string, unknown>) : null;
    if (path.includes('/app-link/')) calls.push({ path: path.split('/app-link/')[1], body, header: request.headers()['x-psapp-authorization'] });
    if (path === '/api/maintenance') return route.fulfill({ json: { state: 'off' } });
    if (path === '/api/features') return route.fulfill({ json: { psapp_link_enabled: true, disabled_platforms: [] } });
    if (path === '/api/me/session') return route.fulfill({ json: { authenticated: true, user: {
      id: 'admin-test', full_name: 'Admin Teste', username: 'admin', email: 'admin@example.test', status: 'active', email_verified: true,
      roles: ['superadmin'], mfa_enabled: true, mfa_verified: true, admin_mfa_required: false, permission_overrides: {} } } });
    if (path === '/api/admin/psn-accounts') return route.fulfill({ json: [{
      id: ACCOUNT, agent_id: 'ag', agent_name: 'Agente Teste', label: 'Conta PS5', status: 'linked', online_id: null,
      last_check_at: null, last_error: '', platforms: ['PS5'], app_link_status: status, sony_tested: true }] });
    if (path === '/api/admin/psn-accounts/options') return route.fulfill({ json: { chiaki_import_enabled: false } });
    if (path === '/api/admin/agents') return route.fulfill({ json: [{ id: 'ag', name: 'Agente Teste', is_simulated: false }] });
    if (path.endsWith('/app-link/notice')) return route.fulfill({ json: NOTICE });
    if (path.endsWith('/app-link/start')) return route.fulfill({ json: { authorization: 'T'.repeat(40), expires_at: '2026-12-07T12:00:00Z', version: 'ps-app-link-security-v1' } });
    if (path.endsWith('/app-link/state')) return route.fulfill({ json: { state: status, revision: 4, notice: NOTICE } });
    if (path.endsWith('/app-link/identify')) {
      if (opts.identifyError) return route.fulfill({ status: opts.identifyError.status, json: { code: opts.identifyError.code, detail: 'x' } });
      return route.fulfill({ json: { account_id: '123', online_id: 'JogadorTeste', revision: 4, identity_proof: 'b'.repeat(64), notice: NOTICE } });
    }
    if (path.endsWith('/app-link/confirm')) { status = 'active'; return route.fulfill({ json: { state: 'active' } }); }
    if (path.endsWith('/app-link/revoke')) { status = 'revoked'; return route.fulfill({ json: { state: 'revoked' } }); }
    return route.fulfill({ json: [] });
  });
  return calls;
}

async function open(page: Page) {
  await page.goto('/admin/contas-psn');
  await page.getByRole('button', { name: 'Ações', exact: true }).click();
}

test('HTML do gateway não vira alerta de suspensão e permite tentar novamente', async ({ page }) => {
  const calls = await mock(page);
  await open(page);
  await page.getByRole('button', { name: 'Vincular PlayStation App' }).click();
  await page.getByRole('button', { name: 'Começar' }).click();
  await page.getByRole('switch', { name: /autorizo o vínculo/ }).check();
  const next = page.getByRole('button', { name: 'Continuar' });
  await next.click();
  await page.getByLabel('Código de acesso (NPSSO)').fill('codigo-de-teste');
  await next.click();
  await page.getByLabel('Sua senha').fill('Senha-de-teste-1');
  const start = page.getByRole('button', { name: 'Confirmar e consultar a conta' });
  await page.route('**/app-link/start', route => route.fulfill({
    status: 502, contentType: 'text/html', body: '<html>Cloudflare: conta suspensa</html>',
  }), { times: 1 });
  await start.click();
  await expect(page.getByRole('alert').filter({ hasText: 'Falha temporária' })).toBeVisible();
  await expect(page.getByText(/Cloudflare: conta suspensa/)).toHaveCount(0);
  expect(calls.some(call => call.path === 'identify')).toBe(false);
  await expect(start).toBeEnabled();
  await page.route('**/app-link/start', route => route.fulfill({
    status: 403, json: { code: 'wrong_password', detail: 'Senha incorreta.' },
  }), { times: 1 });
  await start.click();
  await expect(page.getByRole('alert').filter({ hasText: 'Verifique a senha da sua conta LocaPlay' })).toBeVisible();
  expect(calls.some(call => call.path === 'identify' || call.path === 'confirm')).toBe(false);
  await start.click();
  await expect(page.getByText('JogadorTeste')).toBeVisible();
});

test('senha preenchida não vira "obrigatória" enquanto a conta é consultada (card 504)', async ({ page }) => {
  await mock(page);
  await open(page);
  await page.getByRole('button', { name: 'Vincular PlayStation App' }).click();
  await page.getByRole('button', { name: 'Começar' }).click();
  await page.getByRole('switch', { name: /autorizo o vínculo/ }).check();
  const next = page.getByRole('button', { name: 'Continuar' });
  await next.click();
  await page.getByLabel('Código de acesso (NPSSO)').fill('codigo-de-teste');
  await next.click();
  await page.getByLabel('Sua senha').fill('Senha-de-teste-1');
  let release: () => void = () => undefined;
  const held = new Promise<void>((resolve) => { release = resolve; });
  await page.route('**/app-link/identify', async (route) => { await held; await route.fallback(); });
  await page.getByRole('button', { name: 'Confirmar e consultar a conta' }).click();
  await expect(page.getByText('Consultando a PlayStation.', { exact: false })).toBeVisible();
  await expect(page.getByText('Preencha este campo.')).toHaveCount(0);
  release();
  await expect(page.getByText('JogadorTeste')).toBeVisible();
});

test('o vínculo respeita Retry-After mesmo se o operador clicar novamente', async ({ page }) => {
  await page.clock.install();
  const calls = await mock(page);
  await open(page);
  await page.getByRole('button', { name: 'Vincular PlayStation App' }).click();
  await page.getByRole('button', { name: 'Começar' }).click();
  await page.getByRole('switch', { name: /autorizo o vínculo/ }).check();
  const next = page.getByRole('button', { name: 'Continuar' });
  await next.click();
  await page.getByLabel('Código de acesso (NPSSO)').fill('codigo-de-teste');
  await next.click();
  await page.getByLabel('Sua senha').fill('Senha-de-teste-1');
  const start = page.getByRole('button', { name: 'Confirmar e consultar a conta' });
  await page.route('**/app-link/start', route => route.fulfill({
    status: 429, headers: { 'Retry-After': '120' }, contentType: 'text/html', body: '<html>Limite</html>',
  }), { times: 1 });
  await start.click();
  const limited = page.getByRole('alert').filter({ hasText: 'Muitas tentativas' });
  await expect(limited).toBeVisible();
  await start.click();
  await expect(limited).toBeVisible();
  expect(calls.some(call => call.path === 'start')).toBe(false);
  await page.clock.fastForward(120_000);
  await start.click();
  await expect(page.getByText('JogadorTeste')).toBeVisible();
  expect(calls.filter(call => call.path === 'start')).toHaveLength(1);
});

for (const viewport of [{ width: 1280, height: 800 }, { width: 360, height: 740 }]) {
  test.describe(`vínculo PlayStation App ${viewport.width}px`, () => {
    test.use({ viewport });

    test('passo a passo completo: aviso, código, senha, nome online e confirmação, sem guardar nada no navegador', async ({ page }) => {
      const calls = await mock(page);
      await open(page);
      await page.getByRole('button', { name: 'Vincular PlayStation App' }).click();
      await expect(page.getByRole('heading', { name: 'Entenda o vínculo' })).toBeVisible();
      await page.getByRole('button', { name: 'Começar' }).click();
      const next = page.getByRole('button', { name: 'Continuar' });
      await expect(page.getByText('Termos de Serviço da PlayStation').first()).toBeVisible();
      await expect(page.getByRole('link', { name: /playstation\.com\/pt-br\/legal/ })).toHaveAttribute('rel', /noopener/);
      await expect(next).toBeDisabled();                                   // consentimento começa desmarcado
      await page.getByRole('switch', { name: /autorizo o vínculo/ }).check();
      await next.click();
      const code = page.getByLabel('Código de acesso (NPSSO)');
      await expect(code).toHaveAttribute('type', 'password');
      await code.fill('npsso-secreto-de-teste');
      await next.click();
      await page.getByLabel('Sua senha').fill('Senha-de-teste-1');
      await page.getByRole('button', { name: 'Confirmar e consultar a conta' }).click();
      await expect(page.getByText('JogadorTeste')).toBeVisible();
      await page.getByRole('button', { name: 'É a minha conta, vincular' }).click();
      await expect(page.locator('b', { hasText: 'PlayStation App vinculado.' })).toBeVisible();

      const by = (name: string) => calls.find((c) => c.path === name)!;
      expect(by('start').body).toMatchObject({ action: 'link', version: 'ps-app-link-security-v1' });
      expect(by('start').body).not.toHaveProperty('npsso');
      expect(by('state').header).toBe('T'.repeat(40));
      expect(by('identify').body).toMatchObject({ npsso: 'npsso-secreto-de-teste', revision: 4 });
      expect(by('confirm').body).toMatchObject({ accepted: true, identity_confirmed: true, online_id: 'JogadorTeste',
        notice_version: NOTICE.version, notice_hash: NOTICE.hash, identity_proof: 'b'.repeat(64) });
      expect(by('confirm').body).not.toHaveProperty('npsso');
      const stored = await page.evaluate(() => JSON.stringify([{ ...localStorage }, { ...sessionStorage }, document.cookie]));
      expect(stored).not.toContain('npsso-secreto-de-teste');
      expect(stored).not.toContain('Senha-de-teste-1');
      expect(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth)).toBe(true);
    });

    test('conta errada descarta o código e volta ao passo do código', async ({ page }) => {
      const calls = await mock(page);
      await open(page);
      await page.getByRole('button', { name: 'Vincular PlayStation App' }).click();
      await page.getByRole('button', { name: 'Começar' }).click();
      await page.getByRole('switch', { name: /autorizo o vínculo/ }).check();
      await page.getByRole('button', { name: 'Continuar' }).click();
      await page.getByLabel('Código de acesso (NPSSO)').fill('codigo-de-teste');
      await page.getByRole('button', { name: 'Continuar' }).click();
      await page.getByLabel('Sua senha').fill('Senha-de-teste-1');
      await page.getByRole('button', { name: 'Confirmar e consultar a conta' }).click();
      await page.getByRole('button', { name: 'Não é a minha conta' }).click();
      await expect(page.getByLabel('Código de acesso (NPSSO)')).toHaveValue('');
      expect(calls.some((c) => c.path === 'confirm')).toBe(false);
    });

    test('erros da API aparecem em linguagem simples e sem vazar o código', async ({ page }) => {
      await mock(page, { identifyError: { status: 409, code: 'psapp_identity' } });
      await open(page);
      await page.getByRole('button', { name: 'Vincular PlayStation App' }).click();
      await page.getByRole('button', { name: 'Começar' }).click();
      await page.getByRole('switch', { name: /autorizo o vínculo/ }).check();
      await page.getByRole('button', { name: 'Continuar' }).click();
      await page.getByLabel('Código de acesso (NPSSO)').fill('codigo-de-teste');
      await page.getByRole('button', { name: 'Continuar' }).click();
      await page.getByLabel('Sua senha').fill('Senha-de-teste-1');
      await page.getByRole('button', { name: 'Confirmar e consultar a conta' }).click();
      await expect(page.getByRole('alert').filter({ hasText: 'não é a conta cadastrada aqui' })).toBeVisible();
      await expect(page.getByLabel('Código de acesso (NPSSO)')).toHaveValue('');   // volta para colar um código novo
    });

    test('conta vinculada oferece desvincular com senha', async ({ page }) => {
      const calls = await mock(page, { linked: true });
      await open(page);
      await page.getByRole('button', { name: /^Etapa \d: PlayStation App/ }).first().click();
      await expect(page.getByRole('button', { name: 'Vincular PlayStation App', exact: true })).toHaveCount(0);
      await page.getByRole('button', { name: 'Desvincular PlayStation App' }).click();
      await page.getByLabel('Sua senha').fill('Senha-de-teste-1');
      await page.getByRole('dialog', { name: /Desvincular o PlayStation App/ }).getByRole('button', { name: 'Desvincular', exact: true }).click();
      await expect(page.getByText('Vínculo removido.')).toBeVisible();
      expect(calls.find((c) => c.path === 'start')!.body).toMatchObject({ action: 'revoke' });
      expect(calls.find((c) => c.path === 'revoke')!.body).toMatchObject({ revision: 4 });
    });
  });
}

test('card 506: identificar a conta bloqueia a tela com o estado real e não encolhe a janela do assistente', async ({ page }) => {
  await mock(page);
  await open(page);
  await page.getByRole('button', { name: 'Vincular PlayStation App' }).click();
  await page.getByRole('button', { name: 'Começar' }).click();
  await page.getByRole('switch', { name: /autorizo o vínculo/ }).check();
  const next = page.getByRole('button', { name: 'Continuar' });
  await next.click();
  await page.getByLabel('Código de acesso (NPSSO)').fill('codigo-de-teste');
  await next.click();
  await page.getByLabel('Sua senha').fill('Senha-de-teste-1');
  await page.route('**/app-link/identify', async (route) => {
    await new Promise((resolve) => setTimeout(resolve, 3000));
    await route.fallback();
  });
  const wizard = page.getByRole('dialog', { name: /Vincular PlayStation App ·/ });
  const before = Math.round((await wizard.boundingBox())!.width);
  await page.getByRole('button', { name: 'Confirmar e consultar a conta' }).click();
  const busy = page.getByRole('dialog', { name: 'PlayStation App', exact: true });
  await expect(busy).toContainText('Consultando a PlayStation para identificar a conta…');
  expect(Math.round((await wizard.boundingBox())!.width)).toBe(before);
  await expect(busy).toBeHidden({ timeout: 15_000 });
  await expect(page.getByText('JogadorTeste')).toBeVisible();
});
