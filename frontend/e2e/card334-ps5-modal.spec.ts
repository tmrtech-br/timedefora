import { expect, test, type Page } from '@playwright/test';

const ACCOUNT_ID = 'acc-card334';
const NOTICE = {
  version: 'ps-app-notice-v1',
  hash: 'a'.repeat(64),
  text: 'Autorizar esta integração permite acesso à sua conta PlayStation. Consulte os Termos de Serviço: https://www.playstation.com/pt-br/legal/terms-of-service/',
};

type AccountState = {
  id: string;
  agent_id: string;
  agent_name: string;
  label: string;
  status: string;
  online_id: string | null;
  last_check_at: string | null;
  last_error: string;
  platforms: ('PS4' | 'PS5')[];
  app_link_status: 'incomplete' | 'active' | 'revoked';
  app_link_cleanup_pending: boolean;
};

type MockOptions = {
  psappLinkEnabled?: boolean;
  initial?: Partial<AccountState>;
  failLoginFinish?: boolean;
  failRevokeStart?: { status: number; code: string; detail: string };
  failPatchDisable?: boolean;
  revokeLeavesCleanupPending?: boolean;
};

async function setupAdminMock(page: Page, opts: MockOptions = {}) {
  const state: AccountState = {
    id: ACCOUNT_ID,
    agent_id: 'ag-1',
    agent_name: 'Agente Sala',
    label: 'Conta PS5 Principal',
    status: 'pending',
    online_id: null,
    last_check_at: null,
    last_error: '',
    platforms: ['PS5'],
    app_link_status: 'incomplete',
    app_link_cleanup_pending: false,
    ...opts.initial,
  };
  const calls: { method: string; path: string; body: unknown }[] = [];
  let revision = 3;

  await page.route('**/api/**', async (route) => {
    const req = route.request();
    const path = new URL(req.url()).pathname;
    const method = req.method();
    const body = ['POST', 'PATCH', 'PUT'].includes(method) ? req.postDataJSON() : null;
    if (path.startsWith(`/api/admin/psn-accounts/${ACCOUNT_ID}`)) {
      calls.push({ method, path: path.replace(`/api/admin/psn-accounts/${ACCOUNT_ID}`, ''), body });
    }
    const reply = (json: unknown, status = 200) => route.fulfill({ json, status });

    if (path === '/api/maintenance') return reply({ state: 'off' });
    if (path === '/api/features') {
      return reply({ psapp_link_enabled: opts.psappLinkEnabled ?? true, disabled_platforms: [] });
    }
    if (path === '/api/me/session') {
      return reply({
        authenticated: true,
        user: {
          id: 'admin-1',
          full_name: 'Admin Teste',
          username: 'admin',
          email: 'admin@example.test',
          status: 'active',
          email_verified: true,
          roles: ['superadmin'],
          mfa_enabled: true,
          mfa_verified: true,
          admin_mfa_required: false,
          permission_overrides: {},
        },
      });
    }
    if (path === '/api/admin/agents') return reply([{ id: 'ag-1', name: 'Agente Sala', is_simulated: false }]);
    if (path === '/api/admin/psn-accounts/options') return reply({ chiaki_import_enabled: false });
    if (path === '/api/admin/psn-accounts') return reply([state]);

    if (path === `/api/admin/psn-accounts/${ACCOUNT_ID}` && method === 'PATCH') {
      const next = (body as { status?: string } | null)?.status;
      if (next === 'disabled' && opts.failPatchDisable) {
        return reply({ code: 'agent_unreachable', detail: 'O agente não respondeu ao desativar.' }, 502);
      }
      if (next) state.status = next;
      return reply(state);
    }
    if (path === `/api/admin/psn-accounts/${ACCOUNT_ID}/login/start`) {
      return reply({ login_url: 'https://example.test/sony-login' });
    }
    if (path === `/api/admin/psn-accounts/${ACCOUNT_ID}/login/finish`) {
      if (opts.failLoginFinish) {
        return reply({ code: 'psn_token_expired', detail: 'A autorização expirou. Inicie o login Sony novamente.' }, 422);
      }
      state.status = 'linked';
      state.online_id = 'JogadorPS5';
      return reply(state);
    }
    if (path === `/api/admin/psn-accounts/${ACCOUNT_ID}/test`) {
      return reply({ ok: true, message: 'Token Sony validado.' });
    }
    if (path === `/api/admin/psn-accounts/${ACCOUNT_ID}/devices`) {
      return reply({
        ok: true,
        devices: [{ platform: 'PS5', duid: 'PS5-DUID-01', name: 'PS5 da Sala', remoteplay_enabled: true }],
      });
    }
    if (path === `/api/admin/psn-accounts/${ACCOUNT_ID}/devices/ps4-lan`) {
      return reply({
        ok: true,
        devices: [{ host_name: 'PS4 Sala', address: '192.0.2.10', state: 'ligado' }],
      });
    }
    if (path === `/api/admin/psn-accounts/${ACCOUNT_ID}/app-link/notice`) return reply(NOTICE);
    if (path === `/api/admin/psn-accounts/${ACCOUNT_ID}/app-link/start`) {
      if (opts.failRevokeStart && (body as { action?: string } | null)?.action === 'revoke') {
        return reply({ code: opts.failRevokeStart.code, detail: opts.failRevokeStart.detail }, opts.failRevokeStart.status);
      }
      return reply({ authorization: 'T'.repeat(40), expires_at: '2026-12-15T23:59:59Z', version: 'ps-app-link-security-v1' });
    }
    if (path === `/api/admin/psn-accounts/${ACCOUNT_ID}/app-link/state`) {
      return reply({ state: state.app_link_status, revision, notice: NOTICE });
    }
    if (path === `/api/admin/psn-accounts/${ACCOUNT_ID}/app-link/identify`) {
      return reply({
        account_id: '123456',
        online_id: 'JogadorPS5',
        revision,
        identity_proof: 'b'.repeat(64),
        notice: NOTICE,
      });
    }
    if (path === `/api/admin/psn-accounts/${ACCOUNT_ID}/app-link/confirm`) {
      revision += 1;
      state.app_link_status = 'active';
      state.app_link_cleanup_pending = false;
      return reply({ state: 'active', revision, cleanup_pending: false });
    }
    if (path === `/api/admin/psn-accounts/${ACCOUNT_ID}/app-link/revoke`) {
      revision += 1;
      state.app_link_status = 'revoked';
      state.app_link_cleanup_pending = Boolean(opts.revokeLeavesCleanupPending);
      return reply({ state: 'revoked', revision, cleanup_pending: state.app_link_cleanup_pending });
    }
    return reply([]);
  });

  return { state, calls };
}

async function openActionsModal(page: Page) {
  await page.goto('/admin/contas-psn');
  await page.getByRole('button', { name: 'Ações', exact: true }).click();
  return page.getByRole('dialog', { name: /Ações da conta Conta PS5 Principal/ });
}

test('CT01, CT02, CT03, CT04 e CT07: ciclo completo PS5 com persistência ao reabrir e recarregar', async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 860 });
  await setupAdminMock(page);
  const dialog = await openActionsModal(page);

  // CT01: sem vínculos -> somente Vincular Sony habilitado; sem botão Desvincular separado
  await expect(dialog.getByRole('button', { name: 'Desvincular', exact: true })).toHaveCount(0);
  const sonyBtn = dialog.getByRole('button', { name: 'Vincular Sony', exact: true });
  const testBtn = dialog.getByRole('button', { name: 'Testar autenticação', exact: true });
  const appBtn = dialog.getByRole('button', { name: 'Vincular PlayStation App', exact: true });
  const queryBtn = dialog.getByRole('button', { name: 'Consultar PS5', exact: true });

  await expect(sonyBtn).toBeEnabled();
  await expect(testBtn).toBeDisabled();
  await expect(appBtn).toBeDisabled();
  await expect(queryBtn).toBeDisabled();
  const initialSonyBox = await sonyBtn.boundingBox();

  // CT02: vincular Sony habilita Desvincular Sony (na mesma posição), Testar autenticação e Vincular PlayStation App; Consultar PS5 continua bloqueado
  await sonyBtn.click();
  await dialog.getByLabel('URL completa de retorno da Sony').fill('https://example.test/redirect?code=ok-334');
  await dialog.getByRole('button', { name: 'Concluir vínculo', exact: true }).click();
  await expect(dialog.getByText('Conta vinculada à PSN.')).toBeVisible();

  const unlinkSonyBtn = dialog.getByRole('button', { name: 'Desvincular Sony', exact: true });
  await expect(unlinkSonyBtn).toBeEnabled();
  await expect(dialog.getByRole('button', { name: 'Vincular Sony', exact: true })).toHaveCount(0);
  await expect(testBtn).toBeEnabled();
  await expect(appBtn).toBeEnabled();
  await expect(queryBtn).toBeDisabled();

  // Mesma posição horizontal/vertical do botão Sony alternado
  const afterSonyBox = await unlinkSonyBtn.boundingBox();
  expect(Math.abs((afterSonyBox?.x ?? 0) - (initialSonyBox?.x ?? 0))).toBeLessThanOrEqual(4);

  // CT03: vincular PlayStation App habilita Consultar PS5 e muda botão para Desvincular PlayStation App
  await appBtn.click();
  const wizard = page.getByRole('dialog', { name: /Vincular PlayStation App/ });
  await wizard.getByRole('button', { name: 'Começar agora' }).click();
  await wizard.getByRole('switch', { name: /autorizo o vínculo/ }).check();
  await wizard.getByRole('button', { name: 'Continuar' }).click();
  await wizard.getByLabel('Código de acesso (NPSSO)').fill('npsso-card334-teste');
  await wizard.getByRole('button', { name: 'Continuar' }).click();
  await wizard.getByLabel('Sua senha').fill('Senha-admin-1');
  await wizard.getByRole('button', { name: 'Confirmar e consultar a conta' }).click();
  await wizard.getByRole('button', { name: 'É a minha conta, vincular' }).click();
  await expect(wizard.getByText('PlayStation App vinculado.')).toBeVisible();
  await wizard.getByRole('button', { name: 'Concluir' }).click();

  const unlinkAppBtn = dialog.getByRole('button', { name: 'Desvincular PlayStation App', exact: true });
  await expect(unlinkSonyBtn).toBeEnabled();
  await expect(testBtn).toBeEnabled();
  await expect(unlinkAppBtn).toBeEnabled();
  await expect(queryBtn).toBeEnabled();

  await queryBtn.click();
  await expect(dialog.getByText('PS5 da Sala')).toBeVisible();

  // CT07: fechar/reabrir modal e recarregar página preservam o estado real
  await dialog.getByRole('button', { name: 'Fechar' }).click();
  await page.reload();
  await page.getByRole('button', { name: 'Ações', exact: true }).click();
  const reopened = page.getByRole('dialog', { name: /Ações da conta Conta PS5 Principal/ });
  await expect(reopened.getByRole('button', { name: 'Desvincular Sony', exact: true })).toBeEnabled();
  await expect(reopened.getByRole('button', { name: 'Desvincular PlayStation App', exact: true })).toBeEnabled();
  await expect(reopened.getByRole('button', { name: 'Consultar PS5', exact: true })).toBeEnabled();

  // CT04: desvincular só o PlayStation App mantém Sony e autenticação habilitados e bloqueia Consultar PS5
  await reopened.getByRole('button', { name: 'Desvincular PlayStation App', exact: true }).click();
  const revokeDialog = page.getByRole('dialog', { name: /Desvincular o PlayStation App/ });
  await revokeDialog.getByLabel('Sua senha').fill('Senha-admin-1');
  await revokeDialog.getByRole('button', { name: 'Desvincular', exact: true }).click();
  const revokedDialog = page.getByRole('dialog', { name: /Vínculo removido/ });
  await expect(revokedDialog.getByText('Vínculo removido.')).toBeVisible();
  await revokedDialog.getByRole('button', { name: 'Fechar' }).last().click();

  await expect(reopened.getByRole('button', { name: 'Desvincular Sony', exact: true })).toBeEnabled();
  await expect(reopened.getByRole('button', { name: 'Testar autenticação', exact: true })).toBeEnabled();
  await expect(reopened.getByRole('button', { name: 'Vincular PlayStation App', exact: true })).toBeEnabled();
  await expect(reopened.getByRole('button', { name: 'Consultar PS5', exact: true })).toBeDisabled();
});

test('CT05: desvincular Sony com PlayStation App ativo revoga o App antes do PATCH disabled e volta ao estado inicial', async ({ page }) => {
  const { calls } = await setupAdminMock(page, {
    initial: { status: 'linked', online_id: 'JogadorPS5', app_link_status: 'active' },
  });
  const dialog = await openActionsModal(page);

  await dialog.getByRole('button', { name: 'Desvincular Sony', exact: true }).click();
  const confirmForm = dialog.getByRole('form', { name: 'Confirmação de desvinculação Sony' });
  await expect(confirmForm).toContainText('também desfará o vínculo do PlayStation App');
  const confirmBtn = confirmForm.getByRole('button', { name: 'Confirmar desvinculação' });
  await expect(confirmBtn).toBeDisabled();
  await confirmForm.getByLabel('Sua senha').fill('Senha-admin-1');
  await expect(confirmBtn).toBeEnabled();
  await confirmBtn.click();

  await expect(dialog.getByText('Conta Sony e PlayStation App desvinculados.')).toBeVisible();
  await expect(dialog.getByRole('button', { name: 'Vincular Sony', exact: true })).toBeEnabled();
  await expect(dialog.getByRole('button', { name: 'Testar autenticação', exact: true })).toBeDisabled();
  await expect(dialog.getByRole('button', { name: 'Vincular PlayStation App', exact: true })).toBeDisabled();
  await expect(dialog.getByRole('button', { name: 'Consultar PS5', exact: true })).toBeDisabled();

  expect(calls.map((c) => `${c.method} ${c.path}`)).toEqual([
    'POST /app-link/start',
    'GET /app-link/state',
    'POST /app-link/revoke',
    'PATCH ',
  ]);

  // CT07: após recarregar, ambos permanecem desvinculados
  await page.reload();
  await page.getByRole('button', { name: 'Ações', exact: true }).click();
  const reloaded = page.getByRole('dialog', { name: /Ações da conta Conta PS5 Principal/ });
  await expect(reloaded.getByRole('button', { name: 'Vincular Sony', exact: true })).toBeEnabled();
  await expect(reloaded.getByRole('button', { name: 'Vincular PlayStation App', exact: true })).toBeDisabled();
  await expect(reloaded.getByRole('button', { name: 'Consultar PS5', exact: true })).toBeDisabled();
});

test('CT06: desvincular Sony sem PlayStation App volta ao estado inicial sem exigir senha', async ({ page }) => {
  const { calls } = await setupAdminMock(page, {
    initial: { status: 'linked', online_id: 'JogadorPS5', app_link_status: 'incomplete' },
  });
  const dialog = await openActionsModal(page);

  await dialog.getByRole('button', { name: 'Desvincular Sony', exact: true }).click();
  const confirmForm = dialog.getByRole('form', { name: 'Confirmação de desvinculação Sony' });
  await expect(confirmForm.getByLabel('Sua senha')).toHaveCount(0);
  await confirmForm.getByRole('button', { name: 'Confirmar desvinculação' }).click();

  await expect(dialog.getByText('Conta Sony desvinculada.')).toBeVisible();
  await expect(dialog.getByRole('button', { name: 'Vincular Sony', exact: true })).toBeEnabled();
  await expect(dialog.getByRole('button', { name: 'Testar autenticação', exact: true })).toBeDisabled();
  await expect(dialog.getByRole('button', { name: 'Vincular PlayStation App', exact: true })).toBeDisabled();
  await expect(dialog.getByRole('button', { name: 'Consultar PS5', exact: true })).toBeDisabled();
  expect(calls.map((c) => `${c.method} ${c.path}`)).toEqual(['PATCH ']);
});

test('CT08: falhas não simulam sucesso nem deixam estado inconsistente (revoke com erro bloqueia PATCH)', async ({ page }) => {
  const { calls } = await setupAdminMock(page, {
    initial: { status: 'linked', online_id: 'JogadorPS5', app_link_status: 'active' },
    failRevokeStart: { status: 403, code: 'wrong_password', detail: 'Senha incorreta.' },
  });
  const dialog = await openActionsModal(page);

  await dialog.getByRole('button', { name: 'Desvincular Sony', exact: true }).click();
  const confirmForm = dialog.getByRole('form', { name: 'Confirmação de desvinculação Sony' });
  await confirmForm.getByLabel('Sua senha').fill('senha-errada');
  await confirmForm.getByRole('button', { name: 'Confirmar desvinculação' }).click();

  await expect(dialog.getByRole('alert')).toContainText('Verifique a senha');
  expect(calls.some((c) => c.method === 'PATCH')).toBe(false);
  // Estado permanece consistente (Sony e App ainda vinculados)
  await expect(dialog.getByRole('button', { name: 'Desvincular Sony', exact: true })).toBeEnabled();
  await expect(dialog.getByRole('button', { name: 'Desvincular PlayStation App', exact: true })).toBeEnabled();
  await expect(dialog.getByRole('button', { name: 'Consultar PS5', exact: true })).toBeEnabled();
});

test('CT08b: falha ao concluir login Sony não habilita ações dependentes', async ({ page }) => {
  await setupAdminMock(page, { failLoginFinish: true });
  const dialog = await openActionsModal(page);

  await dialog.getByRole('button', { name: 'Vincular Sony', exact: true }).click();
  await dialog.getByLabel('URL completa de retorno da Sony').fill('https://example.test/redirect?code=expirado');
  await dialog.getByRole('button', { name: 'Concluir vínculo', exact: true }).click();

  await expect(dialog.getByRole('alert')).toContainText('expirou');
  await expect(dialog.getByRole('button', { name: 'Vincular Sony', exact: true })).toBeEnabled();
  await expect(dialog.getByRole('button', { name: 'Testar autenticação', exact: true })).toBeDisabled();
  await expect(dialog.getByRole('button', { name: 'Vincular PlayStation App', exact: true })).toBeDisabled();
  await expect(dialog.getByRole('button', { name: 'Consultar PS5', exact: true })).toBeDisabled();
});

test('CT09: PS4 não exibe ações do PlayStation App e preserva o fluxo atual', async ({ page }) => {
  await setupAdminMock(page, {
    initial: { status: 'linked', online_id: 'JogadorPS4', platforms: ['PS4'], app_link_status: 'incomplete' },
  });
  const dialog = await openActionsModal(page);

  await expect(dialog.getByRole('button', { name: 'Vincular', exact: true })).toBeEnabled();
  await expect(dialog.getByRole('button', { name: 'Testar autenticação', exact: true })).toBeEnabled();
  await expect(dialog.getByRole('button', { name: 'Buscar PS4 na rede local', exact: true })).toBeEnabled();
  await expect(dialog.getByRole('button', { name: 'Diagnosticar PS4 via PSN', exact: true })).toBeEnabled();
  await expect(dialog.getByRole('button', { name: 'Desvincular', exact: true })).toBeEnabled();
  await expect(dialog.getByRole('button', { name: /PlayStation App/ })).toHaveCount(0);
  await expect(dialog.getByRole('button', { name: 'Consultar PS5' })).toHaveCount(0);

  await dialog.getByRole('button', { name: 'Buscar PS4 na rede local', exact: true }).click();
  await expect(dialog.getByText('192.0.2.10')).toBeVisible();
});

test('#333 preservado: limpeza pendente no PS5 mantém botão repetível e exige senha ao desvincular Sony', async ({ page }) => {
  const { calls } = await setupAdminMock(page, {
    initial: { status: 'linked', online_id: 'JogadorPS5', app_link_status: 'revoked', app_link_cleanup_pending: true },
  });
  const dialog = await openActionsModal(page);

  await expect(dialog.getByText('Limpeza pendente', { exact: true })).toBeVisible();
  await expect(dialog.getByRole('button', { name: 'Concluir limpeza do PlayStation App', exact: true })).toBeEnabled();
  await expect(dialog.getByRole('button', { name: 'Consultar PS5', exact: true })).toBeDisabled();

  await dialog.getByRole('button', { name: 'Desvincular Sony', exact: true }).click();
  const confirmForm = dialog.getByRole('form', { name: 'Confirmação de desvinculação Sony' });
  await expect(confirmForm).toContainText('limpeza pendente');
  await confirmForm.getByLabel('Sua senha').fill('Senha-admin-1');
  await confirmForm.getByRole('button', { name: 'Confirmar desvinculação' }).click();

  await expect(dialog.getByRole('button', { name: 'Vincular Sony', exact: true })).toBeEnabled();
  expect(calls.map((c) => `${c.method} ${c.path}`)).toEqual([
    'POST /app-link/start',
    'GET /app-link/state',
    'POST /app-link/revoke',
    'PATCH ',
  ]);
});

test('psapp_link_enabled=false oculta PlayStation App e libera Consultar PS5 apenas com Sony vinculada', async ({ page }) => {
  await setupAdminMock(page, {
    psappLinkEnabled: false,
    initial: { status: 'linked', online_id: 'JogadorPS5', app_link_status: 'incomplete' },
  });
  const dialog = await openActionsModal(page);

  await expect(dialog.getByRole('button', { name: /PlayStation App/ })).toHaveCount(0);
  await expect(dialog.getByRole('button', { name: 'Desvincular Sony', exact: true })).toBeEnabled();
  await expect(dialog.getByRole('button', { name: 'Testar autenticação', exact: true })).toBeEnabled();
  await expect(dialog.getByRole('button', { name: 'Consultar PS5', exact: true })).toBeEnabled();
});

test('ressalva 1: com psapp_link_enabled=false e App ativo, Desvincular Sony revoga o App antes do PATCH disabled', async ({ page }) => {
  const { calls } = await setupAdminMock(page, {
    psappLinkEnabled: false,
    initial: { status: 'linked', online_id: 'JogadorPS5', app_link_status: 'active' },
  });
  const dialog = await openActionsModal(page);

  await expect(dialog.getByRole('button', { name: /PlayStation App/ })).toHaveCount(0);
  await dialog.getByRole('button', { name: 'Desvincular Sony', exact: true }).click();
  const confirmForm = dialog.getByRole('form', { name: 'Confirmação de desvinculação Sony' });
  await expect(confirmForm).toContainText('também desfará o vínculo do PlayStation App');
  await confirmForm.getByLabel('Sua senha').fill('Senha-admin-1');
  await confirmForm.getByRole('button', { name: 'Confirmar desvinculação' }).click();

  await expect(dialog.getByText('Conta Sony e PlayStation App desvinculados.')).toBeVisible();
  await expect(dialog.getByRole('button', { name: 'Vincular Sony', exact: true })).toBeEnabled();
  expect(calls.map((c) => `${c.method} ${c.path}`)).toEqual([
    'POST /app-link/start',
    'GET /app-link/state',
    'POST /app-link/revoke',
    'PATCH ',
  ]);
});

test('ressalva 1b: com psapp_link_enabled=false e App ativo, se o servidor recusar revoke (404), não envia PATCH disabled nem simula sucesso', async ({ page }) => {
  const { calls } = await setupAdminMock(page, {
    psappLinkEnabled: false,
    initial: { status: 'linked', online_id: 'JogadorPS5', app_link_status: 'active' },
    failRevokeStart: { status: 404, code: 'not_found', detail: 'Recurso desabilitado.' },
  });
  const dialog = await openActionsModal(page);

  await dialog.getByRole('button', { name: 'Desvincular Sony', exact: true }).click();
  const confirmForm = dialog.getByRole('form', { name: 'Confirmação de desvinculação Sony' });
  await confirmForm.getByLabel('Sua senha').fill('Senha-admin-1');
  await confirmForm.getByRole('button', { name: 'Confirmar desvinculação' }).click();

  await expect(dialog.getByRole('alert')).toContainText('A conta Sony não foi desvinculada.');
  expect(calls.some((c) => c.method === 'PATCH')).toBe(false);
  await expect(dialog.getByRole('button', { name: 'Desvincular Sony', exact: true })).toBeEnabled();
});

test('ressalva 2: App ativo com Sony expirada permite desvincular o App ou refazer o vínculo Sony sem travar', async ({ page }) => {
  await setupAdminMock(page, {
    initial: { status: 'expired', online_id: 'JogadorPS5', app_link_status: 'active' },
  });
  const dialog = await openActionsModal(page);

  await expect(dialog.getByText('O login Sony expirou.', { exact: false })).toBeVisible();
  await expect(dialog.getByRole('button', { name: 'Vincular Sony', exact: true })).toBeEnabled();
  await expect(dialog.getByRole('button', { name: 'Testar autenticação', exact: true })).toBeDisabled();
  await expect(dialog.getByRole('button', { name: 'Desvincular PlayStation App', exact: true })).toBeEnabled();
  await expect(dialog.getByRole('button', { name: 'Consultar PS5', exact: true })).toBeDisabled();

  // Desvincular o PlayStation App funciona mesmo com a Sony expirada
  await dialog.getByRole('button', { name: 'Desvincular PlayStation App', exact: true }).click();
  const revokeDialog = page.getByRole('dialog', { name: /Desvincular o PlayStation App/ });
  await revokeDialog.getByLabel('Sua senha').fill('Senha-admin-1');
  await revokeDialog.getByRole('button', { name: 'Desvincular', exact: true }).click();
  const revokedDialog = page.getByRole('dialog', { name: /Vínculo removido/ });
  await expect(revokedDialog.getByText('Vínculo removido.')).toBeVisible();
  await revokedDialog.getByRole('button', { name: 'Fechar' }).last().click();

  await expect(dialog.getByRole('button', { name: 'Vincular Sony', exact: true })).toBeEnabled();
  await expect(dialog.getByRole('button', { name: 'Vincular PlayStation App', exact: true })).toBeDisabled();
  await expect(dialog.getByRole('button', { name: 'Consultar PS5', exact: true })).toBeDisabled();

  // Refazer o vínculo Sony reabilita Testar autenticação e Vincular PlayStation App
  await dialog.getByRole('button', { name: 'Vincular Sony', exact: true }).click();
  await dialog.getByLabel('URL completa de retorno da Sony').fill('https://example.test/redirect?code=relink-334');
  await dialog.getByRole('button', { name: 'Concluir vínculo', exact: true }).click();

  await expect(dialog.getByRole('button', { name: 'Desvincular Sony', exact: true })).toBeEnabled();
  await expect(dialog.getByRole('button', { name: 'Testar autenticação', exact: true })).toBeEnabled();
  await expect(dialog.getByRole('button', { name: 'Vincular PlayStation App', exact: true })).toBeEnabled();
  await expect(dialog.getByRole('button', { name: 'Consultar PS5', exact: true })).toBeDisabled();
});

test('CT10: layout alinhado no desktop, acessível, tema escuro e sem overflow no mobile', async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 860 });
  await setupAdminMock(page, {
    initial: { status: 'linked', online_id: 'JogadorPS5', app_link_status: 'active' },
  });
  const dialog = await openActionsModal(page);

  // Fluxo de 3 etapas e identificação do console visíveis
  const flow = dialog.getByRole('list', { name: 'Fluxo de vínculos do PS5' });
  await expect(flow).toContainText('Conta Sony');
  await expect(flow).toContainText('PlayStation App');
  await expect(flow).toContainText('Consultar PS5');
  await expect(dialog.getByText('Agente Sala', { exact: true })).toBeVisible();

  // Quatro botões alinhados horizontalmente na mesma base no desktop
  const buttons = [
    dialog.getByRole('button', { name: 'Desvincular Sony', exact: true }),
    dialog.getByRole('button', { name: 'Testar autenticação', exact: true }),
    dialog.getByRole('button', { name: 'Desvincular PlayStation App', exact: true }),
    dialog.getByRole('button', { name: 'Consultar PS5', exact: true }),
  ];
  const boxes = await Promise.all(buttons.map((b) => b.boundingBox()));
  for (const box of boxes) {
    expect(box).not.toBeNull();
    expect(Math.abs((box?.y ?? 0) - (boxes[0]?.y ?? 0))).toBeLessThanOrEqual(4);
  }

  // Botões de desvinculação têm destaque vermelho e ícones decorativos aria-hidden
  for (const unlinkBtn of [buttons[0], buttons[2]]) {
    await expect(unlinkBtn).toHaveClass(/danger/);
    await expect(unlinkBtn.locator('svg[aria-hidden="true"]')).toHaveCount(1);
  }

  // Mobile 390px sem overflow horizontal
  await page.setViewportSize({ width: 390, height: 844 });
  const noOverflow = await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth);
  expect(noOverflow).toBe(true);
});
