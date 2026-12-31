import { continueOwnerRegistration } from './helpers/ownerActions';
import { expect, test } from '@playwright/test';
import { payoutReady } from './helpers/payout';

test('proprietário cadastra e conecta a conta PSN pelo console sem agente', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  const consoleRow = {
    id: 'console', code: 'PS5-01', name: 'PS5 de teste', platform_code: 'PS5',
    agent_id: null, owner_requested_psn_account_id: null as string | null,
  };
  const account = { id: 'psn', label: 'Conta de teste', status: 'pending', agent_id: null, sony_tested: false };
  const loginUrl = 'https://example.test/login';
  const redirectUrl = `https://remoteplay.dl.playstation.net/remoteplay/redirect?code=${'ficticio'.repeat(32)}`;
  let submittedRedirect: unknown;
  let loginStarts = 0;
  let price = false;

  await page.route('**/api/**', (route) => {
    const request = route.request();
    const path = new URL(request.url()).pathname;
    if (path === '/api/me/session') return route.fulfill({ json: {
      authenticated: true, user: { id: 'owner', username: 'dono', roles: ['owner'], email_verified: true },
    } });
    if (path === '/api/owner/program-terms') return route.fulfill({ json: { accepted_at: '2026-11-01T12:00:00Z', is_owner: true } });
    if (path === '/api/owner/consoles') return route.fulfill({ json: [consoleRow] });
    if (path === '/api/owner/consoles/console/review') return route.fulfill({ json: { status: 'draft',
      setup: { connection: true, psn: account.status === 'linked', games: true, price, availability: false },
      pending: {}, pending_windows: [], missing: [],
      // Cards 386/387: o servidor só libera "Salvar e continuar" com tudo validado (PS5 sem o recurso do App ligado)
      step2: { account_selected: !!consoleRow.owner_requested_psn_account_id, sony_linked: account.status === 'linked', sony_tested: account.sony_tested,
        psapp_linked: account.sony_tested, ps5_queried: account.sony_tested, profile_filled: account.sony_tested,
        can_continue: account.status === 'linked' && account.sony_tested },
    } });
    if (path === '/api/owner/consoles/console/games') return route.fulfill({ json: { games: [], drafts: [], assignments: [] } });
    if (path === '/api/owner/consoles/console/availability') {
      if (request.method() === 'PUT') price = true;
      return route.fulfill({ body: 'null', contentType: 'application/json' });
    }
    if (path === '/api/owner/psn-accounts') {
      if (request.method() === 'POST') {
        consoleRow.owner_requested_psn_account_id = account.id;
        return route.fulfill({ json: account, status: 201 });
      }
      return route.fulfill({ json: consoleRow.owner_requested_psn_account_id ? [account] : [] });
    }
    if (path === '/api/owner/psn-accounts/psn/login/start') {
      loginStarts += 1;
      return route.fulfill({ json: { login_url: loginUrl } });
    }
    if (path === '/api/owner/psn-accounts/psn/login/finish') {
      submittedRedirect = request.postDataJSON();
      if (loginStarts === 1) return route.fulfill({ status: 422, json: { code: 'psn_token_expired', detail: 'A Sony recusou a autorização (invalid_grant).' } });
      account.status = 'linked';
      return route.fulfill({ json: account });
    }
    if (path === '/api/owner/psn-accounts/psn/test') {
      account.sony_tested = true;
      return route.fulfill({ json: { ok: true, message: 'Conta verificada na Sony.' } });
    }
    return route.fulfill({ json: [] });
  });

  await payoutReady(page);
  await page.goto('/proprietario#cadastro');
  await continueOwnerRegistration(page);
  const consoleCard = page.locator('.card').filter({ has: page.getByRole('heading', { name: 'Conta PSN do console' }) });
  await expect(consoleCard.getByText('Cadastre uma conta', { exact: false })).toBeVisible();
  // Card 505: todo "Novo cadastro" abre antes o aviso de conta secundária; Esc não segue para o formulário
  const newButton = page.getByRole('button', { name: 'Novo cadastro' });
  const intro = page.getByRole('dialog', { name: 'Antes de cadastrar a conta PSN' });
  const nameField = page.getByLabel('Nome para identificar a conta');
  await newButton.click();
  await expect(intro).toContainText('A Sony pode limitar ou bloquear contas e consoles.');
  await expect(nameField).toHaveCount(0);
  await page.keyboard.press('Escape');
  await expect(intro).toHaveCount(0);
  await expect(nameField).toHaveCount(0);
  await expect(newButton).toBeFocused();
  await newButton.click();
  for (const width of [1440, 820, 390]) {
    await page.setViewportSize({ width, height: width === 390 ? 844 : 900 });
    expect(await intro.evaluate((el) => el.scrollWidth <= el.clientWidth)).toBe(true);
    if (process.env.CARD505_SHOTS) await page.screenshot({ path: `${process.env.CARD505_SHOTS}/card505-${width}.png` });
  }
  const accept = intro.getByRole('button', { name: 'Entendi' });
  expect((await accept.boundingBox())!.height).toBeGreaterThanOrEqual(44);
  if (process.env.CARD505_SHOTS) {
    await accept.scrollIntoViewIfNeeded();
    await page.screenshot({ path: `${process.env.CARD505_SHOTS}/card505-390-fim.png` });
  }
  await accept.click();
  await nameField.fill(account.label);
  await page.getByRole('button', { name: 'Cadastrar conta PSN' }).click();

  // Cards 386/387: o cadastro abre direto o assistente; o vínculo Sony só vale depois do teste
  const dialog = page.getByRole('dialog', { name: /Vínculo da conta Conta de teste/ });
  await dialog.getByRole('button', { name: 'Iniciar login Sony' }).click();
  await expect(dialog.getByRole('link', { name: 'Abrir login Sony' })).toHaveAttribute('href', loginUrl);
  const redirectInput = dialog.getByLabel('Cole a URL aqui e valide.');
  await redirectInput.fill(redirectUrl);
  await expect(redirectInput).toHaveValue(redirectUrl);
  await dialog.getByRole('button', { name: 'Validar e testar login' }).click();
  await expect(dialog.getByRole('alert')).toContainText('expirou ou já foi usado');
  await dialog.getByRole('button', { name: 'Gerar novo login Sony' }).click();
  await expect(redirectInput).toHaveValue('');
  await redirectInput.fill(redirectUrl);
  await dialog.getByRole('button', { name: 'Validar e testar login' }).click();
  await expect(dialog.getByText('testado com sucesso')).toBeVisible();
  await dialog.getByRole('button', { name: 'Fechar' }).first().click();
  await expect(consoleCard.getByText('Conectada', { exact: true })).toBeVisible();
  expect(submittedRedirect).toEqual({ redirect_url: redirectUrl });
  await page.getByRole('button', { name: 'Salvar e continuar', exact: true }).click();
  await expect(page.getByRole('navigation', { name: 'Progresso do cadastro' }).getByRole('button', { name: 'Jogos vinculados' })).toHaveAttribute('aria-current', 'step');
  await expect(page.getByLabel('Preço (R$)')).toHaveCount(0);
  await page.getByRole('button', { name: 'Salvar e continuar', exact: true }).click();
  const tabs = page.getByRole('navigation', { name: 'Progresso do cadastro' });
  await expect(tabs.getByRole('button', { name: 'Preço' })).toHaveAttribute('aria-current', 'step');
  await expect(tabs.getByRole('button', { name: 'Disponibilidade' })).toBeDisabled();
  await page.getByLabel('Preço (R$)').fill('2,00');
  await page.getByRole('button', { name: 'Salvar preço' }).click();
  await page.getByRole('button', { name: 'Salvar e continuar', exact: true }).click();
  await expect(tabs.getByRole('button', { name: 'Disponibilidade' })).toHaveAttribute('aria-current', 'step');
});

test('admin gerencia contas PSN com respostas simuladas do backend', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  const user = { id: 'user', full_name: 'Pessoa Auditora', username: 'audit', roles: ['admin'],
    mfa_enabled: true, mfa_verified: true };
  const agent = { id: 'agent', name: 'Windows', is_simulated: false };
  const account = { id: 'psn', label: 'Conta de teste', agent_name: agent.name, agent_id: agent.id, status: 'pending', sony_tested: false };
  let exists = false;
  let chiakiImportEnabled = false;
  let tests = 0;
  const payloads: unknown[] = [];
  const errors: string[] = [];
  page.on('pageerror', (error) => errors.push(error.message));
  await page.route('**/api/**', async (route) => {
    const req = route.request();
    const path = new URL(req.url()).pathname;
    const method = req.method();
    const reply = (json: unknown, status = 200) => route.fulfill({ json, status });
    if (path === '/api/me/session') return reply({ authenticated: true, user });
    if (path === '/api/admin/agents') return reply([agent]);
    if (path === '/api/admin/psn-accounts/options') return reply({ chiaki_import_enabled: chiakiImportEnabled });
    if (path === '/api/admin/psn-accounts') {
      if (method === 'GET') return reply(exists ? [account] : []);
      payloads.push(req.postDataJSON());
      exists = true;
      return reply(account, 201);
    }
    if (path.endsWith('/login/start')) return reply({ login_url: 'https://example.test/login' });
    if (path.endsWith('/login/finish')) {
      payloads.push(req.postDataJSON());
      account.status = 'linked';
      return reply(account);
    }
    if (path.endsWith('/devices')) return reply({ ok: true, devices: [] });
    if (path.endsWith('/devices/ps4-lan')) return reply({
      ok: true, devices: [{ host_name: 'PS4 teste', address: '192.0.2.4', state: 'ligado' }],
    });
    if (path.endsWith('/test')) {
      tests += 1;
      if (tests === 1) account.sony_tested = true;
      return reply(tests === 1 ? { ok: true, message: 'Conta verificada na Sony.' } : { ok: false, message: 'Token expirado para teste.' });
    }
    if (method === 'DELETE') {
      exists = false;
      return reply({ ok: true });
    }
    return reply({});
  });

  await page.goto('/admin/contas-psn');
  await expect(page.getByRole('heading', { name: 'Contas PSN', exact: true })).toBeVisible();
  await page.getByRole('button', { name: 'Novo cadastro' }).click();
  await page.getByLabel('Rótulo interno').fill(account.label);
  await page.getByLabel('Agente Windows').selectOption(agent.id);
  await page.getByRole('button', { name: 'Cadastrar conta' }).click();
  await expect(page.getByText(account.label, { exact: true })).toBeVisible();
  const actions = page.getByRole('dialog', { name: `Ações da conta ${account.label}` });
  const openActions = async (platform: 'PS4' | 'PS5') => {
    await page.getByRole('button', { name: 'Ações', exact: true }).click();
    await actions.getByLabel('Console').selectOption(platform);
  };
  const importButton = actions.getByRole('button', { name: 'Importar Chiaki' });
  await expect(actions.getByLabel('Console')).toHaveValue('PS5');   // o cadastro abre direto o assistente do PS5
  await expect(importButton).toHaveCount(0);
  await actions.getByRole('button', { name: 'Iniciar login Sony' }).click();
  const redirect = 'https://example.test/redirect?code=ficticio';
  await actions.getByLabel('Cole a URL aqui e valide.').fill(redirect);
  await actions.getByRole('button', { name: 'Validar e testar login' }).click();
  await expect(actions.getByText('testado com sucesso')).toBeVisible();
  await actions.getByRole('button', { name: 'Consultar PS5', exact: true }).click();
  await expect(actions.getByRole('alert')).toContainText('nenhum PS5');
  await actions.getByLabel('Console').selectOption('PS4');
  await actions.getByRole('button', { name: 'Buscar PS4 na rede local' }).click();
  await expect(actions.getByRole('heading', { name: 'Buscar PS4 na rede local' })).toBeVisible();
  await expect(page.getByText('192.0.2.4')).toBeVisible();
  await actions.getByRole('button', { name: 'Testar autenticação' }).click();
  await expect(actions.getByText('Token expirado para teste.')).toBeVisible();
  chiakiImportEnabled = true;
  await page.reload();
  await openActions('PS4');
  await expect(importButton).toBeVisible();
  await actions.getByRole('button', { name: 'Fechar' }).click();
  await page.getByRole('button', { name: 'Excluir', exact: true }).click();
  await page.getByRole('dialog').getByRole('textbox').fill('Conta criada para teste');
  await page.getByRole('dialog').getByRole('button', { name: 'Excluir', exact: true }).click();
  await expect(page.getByText('Conta excluída do agente e do banco.')).toBeVisible();
  await expect(page.getByText(account.label, { exact: true })).toHaveCount(0);
  expect(payloads).toEqual([{ label: account.label, agent_id: agent.id }, { redirect_url: redirect }]);
  expect(errors).toEqual([]);
});
