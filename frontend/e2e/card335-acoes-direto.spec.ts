import { expect, test, type Page } from '@playwright/test';

const FEATURES = { psapp_link_enabled: false, native_remote_play_enabled: false };

function makeConsole(overrides: Record<string, unknown> = {}) {
  return {
    id: 'con-1',
    code: 'PS5-01',
    name: 'PS5 Sala 01',
    platform_code: 'PS5',
    model: 'Slim',
    serial_number: 'SN-001',
    location: 'Sala 01',
    description: 'Console principal',
    status: 'online',
    is_published: true,
    active_session: false,
    owner_user_id: null,
    owner_onboarding_agent_id: null,
    owner_requested_psn_account_id: null,
    operating_starts_at: null,
    operating_ends_at: null,
    hours: [],
    current_assignments: [],
    current_assignment: null,
    pairing: { status: 'paired', updated_at: '2026-12-01T12:00:00Z' },
    connection: {
      method: 'remote_play_direct',
      method_label: 'Remote Play direto',
      network_route: 'lan',
      discovery_mode: 'manual',
      internal_host: '192.168.1.50',
      public_host: null,
      public_port: null,
      console_identifier: 'PS5-01',
      agent_id: 'agent-1',
      agent_name: 'Agente Sala 01',
      psn_account_id: null,
      psn_device_uid: null,
      resolution: '1080p',
      fps: 60,
      codec: 'h264',
      bitrate_kbps: 8000,
      audio_enabled: true,
      low_latency: true,
      capture_device_id: null,
      control_adapter_id: null,
      video_encoder: null,
      capture_color_space: null,
      connection_status: 'online',
      validated_at: '2026-12-01T12:00:00Z',
      video_validated_at: '2026-12-01T12:00:00Z',
      audio_validated_at: '2026-12-01T12:00:00Z',
      control_validated_at: '2026-12-01T12:00:00Z',
      heartbeat_validated_at: '2026-12-01T12:00:00Z',
      version: 1,
    },
    tests: [],
    method_history: [],
    last_health: null,
    ...overrides,
  };
}

async function assertNoHorizontalOverflow(page: Page) {
  const { scrollWidth, clientWidth } = await page.evaluate(() => ({
    scrollWidth: document.documentElement.scrollWidth,
    clientWidth: document.documentElement.clientWidth,
  }));
  expect(scrollWidth).toBeLessThanOrEqual(clientWidth);
}

test.describe('Card #335: Ações diretas em Consoles e Diagnóstico', () => {
  for (const viewport of [
    { width: 1400, height: 900 },
    { width: 390, height: 844 },
    { width: 360, height: 800 },
  ]) {
    test(`CT01-CT10 consoles (${viewport.width}x${viewport.height}): sem Executar, ação imediata, modais destrutivos, loading/erro/duplicata e teclado`, async ({
      page,
    }) => {
      await page.setViewportSize(viewport);
      const consoleRow = makeConsole();
      let detailCalls = 0;
      let deleteCalls = 0;
      let releaseCalls = 0;
      let diagCalls = 0;
      let failDetailOnce = false;
      let holdDetail: (() => void) | null = null;
      let holdDiag: (() => void) | null = null;

      await page.route('**/api/**', async (route) => {
        const req = route.request();
        const url = new URL(req.url());
        const path = url.pathname.replace(/^\/api/, '');

        if (path === '/me/session') {
          return route.fulfill({
            json: {
              authenticated: true,
              user: {
                id: 'super-1',
                username: 'superadmin',
                roles: ['superadmin'],
                admin_mfa_required: false,
                mfa_enabled: true,
                mfa_verified: true,
                permission_overrides: {},
              },
            },
          });
        }
        if (path === '/features') return route.fulfill({ json: FEATURES });
        if (path === '/admin/consoles' && req.method() === 'GET') return route.fulfill({ json: [consoleRow] });
        if (path === '/admin/consoles/con-1' && req.method() === 'GET') {
          detailCalls += 1;
          if (holdDetail) {
            await new Promise<void>((resolve) => {
              const prev = holdDetail;
              holdDetail = () => {
                prev?.();
                resolve();
              };
            });
          }
          if (failDetailOnce) {
            failDetailOnce = false;
            return route.fulfill({ status: 500, json: { detail: 'Falha temporária ao carregar console.' } });
          }
          return route.fulfill({ json: consoleRow });
        }
        if (path === '/admin/consoles/con-1' && req.method() === 'DELETE') {
          deleteCalls += 1;
          return route.fulfill({ json: { ok: true } });
        }
        if (path === '/admin/consoles/con-1/release' && req.method() === 'POST') {
          releaseCalls += 1;
          return route.fulfill({ json: { ok: true } });
        }
        if (path === '/admin/consoles/con-1/cloud-suspension') {
          return route.fulfill({ json: { active: false, blocked_until: null } });
        }
        if (path === '/admin/consoles/con-1/diagnostic-runs' && req.method() === 'POST') {
          diagCalls += 1;
          if (holdDiag) {
            await new Promise<void>((resolve) => {
              const prev = holdDiag;
              holdDiag = () => {
                prev?.();
                resolve();
              };
            });
          }
          return route.fulfill({ status: 202, json: { id: 'run-335', status: 'queued' } });
        }
        if (path === '/admin/consoles/con-1/diagnostic-runs/run-335') {
          return route.fulfill({
            json: {
              id: 'run-335',
              status: 'completed',
              results: [{ test_type: 'connection', result: 'passed', message: 'Conexão validada.' }],
            },
          });
        }
        if (path === '/admin/connection-methods') {
          return route.fulfill({
            json: [{ method: 'remote_play_direct', label: 'Remote Play direto', applicable: true, operational: true, guide: '' }],
          });
        }
        return route.fulfill({ json: [] });
      });

      await page.goto('/admin/consoles');
      const select = page.getByRole('button', { name: 'Ações de PS5 Sala 01' });
      await expect(select).toBeVisible();
      // CT01: sem botão Executar na página
      await expect(page.getByRole('button', { name: 'Executar', exact: true })).toHaveCount(0);
      await expect(select).toHaveAttribute('aria-expanded', 'false');
      await expect(select).toHaveAttribute('aria-expanded', 'false');
      await assertNoHorizontalOverflow(page);

      // CT03: selecionar opção padrão não dispara nada
      await select.click();
      await page.keyboard.press('Escape');
      expect(detailCalls).toBe(0);
      await expect(page.getByRole('dialog')).toHaveCount(0);

      // CT06: requisição lenta mostra feedback de carregamento e impede disparo duplicado
      holdDetail = () => {};
      const releaseDetail = () => {
        const fn = holdDetail;
        holdDetail = null;
        fn?.();
      };
      await select.click(); await page.getByRole('menuitem', { name: 'Ver', exact: true }).click();
      await expect(select).toBeDisabled();
      await expect(select).toHaveAttribute('aria-busy', 'true');
      await expect(page.locator('.dropdown-actions-indicator[role="status"]')).toBeVisible();
      // Tentativa de disparo repetido durante carregamento não gera segunda requisição
      await select.evaluate((el) => {
        (el as HTMLButtonElement).click();
      });
      expect(detailCalls).toBe(1);
      releaseDetail();

      // CT02: modal Ver abre imediatamente ao concluir
      const viewModal = page.getByRole('dialog', { name: 'PS5 Sala 01' });
      await expect(viewModal).toBeVisible();
      await expect(select).toBeEnabled();
      await expect(select).toHaveAttribute('aria-expanded', 'false');
      // Fecha por teclado (Escape)
      await page.keyboard.press('Escape');
      await expect(viewModal).toHaveCount(0);

      // CT07 & CT08: erro exibe feedback e restaura seleção para permitir selecionar a mesma ação novamente
      failDetailOnce = true;
      await select.click(); await page.getByRole('menuitem', { name: 'Ver', exact: true }).click();
      await expect(page.getByText('Falha temporária ao carregar console.')).toBeVisible();
      await expect(select).toHaveAttribute('aria-expanded', 'false');
      await expect(select).toBeEnabled();
      // Repete a mesma ação 'Ver' com sucesso
      await select.click(); await page.getByRole('menuitem', { name: 'Ver', exact: true }).click();
      await expect(page.getByRole('dialog', { name: 'PS5 Sala 01' })).toBeVisible();
      await page.keyboard.press('Escape');

      // CT04 & CT05: Excluir abre confirmação sem deletar; cancelar não altera dados e permite selecionar de novo
      await select.click(); await page.getByRole('menuitem', { name: 'Excluir', exact: true }).click();
      const deleteModal = page.getByRole('dialog', { name: 'Excluir console' });
      await expect(deleteModal).toBeVisible();
      expect(deleteCalls).toBe(0);
      await deleteModal.getByRole('button', { name: 'Cancelar', exact: true }).click();
      await expect(deleteModal).toHaveCount(0);
      expect(deleteCalls).toBe(0);
      await expect(select).toHaveAttribute('aria-expanded', 'false');
      // CT08: selecionar Excluir novamente abre de novo
      await select.click(); await page.getByRole('menuitem', { name: 'Excluir', exact: true }).click();
      await expect(page.getByRole('dialog', { name: 'Excluir console' })).toBeVisible();
      await page.getByRole('dialog', { name: 'Excluir console' }).getByRole('button', { name: 'Cancelar', exact: true }).click();

      // CT04 & CT05: Liberar console preserva confirmação com motivo; confirmar envia POST e exibe feedback
      await select.click(); await page.getByRole('menuitem', { name: 'Liberar console', exact: true }).click();
      const releaseModal = page.getByRole('dialog', { name: 'Liberar console' });
      await expect(releaseModal).toBeVisible();
      expect(releaseCalls).toBe(0);
      await releaseModal.getByLabel(/Motivo da liberação/).fill('Liberação operacional após encerramento manual.');
      await releaseModal.getByRole('button', { name: 'Confirmar liberação' }).click();
      await expect.poll(() => releaseCalls).toBe(1);
      await expect(page.getByText('Console PS5 Sala 01 liberado.')).toBeVisible();
      await expect(select).toHaveAttribute('aria-expanded', 'false');

      // CT10: foco por teclado no seletor e acesso direto a Editar + Diagnóstico
      await select.focus();
      await expect(select).toBeFocused();
      await select.click(); await page.getByRole('menuitem', { name: 'Editar', exact: true }).click();
      const editModal = page.getByRole('dialog', { name: 'Editar PS5 Sala 01' });
      await expect(editModal).toBeVisible();

      // Tela 2: Testes e diagnóstico (DropdownActions 'Selecionar teste')
      await editModal.getByRole('button', { name: /Testes e diagnóstico/ }).first().click();
      const testSelect = editModal.getByRole('button', { name: 'Selecionar teste' });
      await expect(testSelect).toBeVisible();
      await expect(editModal.getByRole('button', { name: 'Executar', exact: true })).toHaveCount(0);
      // CT09: Parear desabilitado quando console já está pareado
      await testSelect.click();
      await expect(page.getByRole('menuitem', { name: 'Parear', exact: true })).toBeDisabled();
      await page.keyboard.press('Escape');

      // CT02 + CT06: selecionar teste dispara direto com loading e sem duplicata
      holdDiag = () => {};
      const releaseDiag = () => {
        const fn = holdDiag;
        holdDiag = null;
        fn?.();
      };
      await testSelect.click(); await page.getByRole('menuitem', { name: 'Testar conexão', exact: true }).click();
      await expect(testSelect).toBeDisabled();
      await expect(testSelect).toHaveAttribute('aria-busy', 'true');
      expect(diagCalls).toBe(1);
      releaseDiag();
      await expect(editModal.getByText('Resultado do diagnóstico')).toBeVisible({ timeout: 5000 });
      await expect(testSelect).toHaveAttribute('aria-expanded', 'false');
      await expect(testSelect).toBeEnabled();
      await assertNoHorizontalOverflow(page);
    });
  }

  test('CT09 consoles: admin sem papel superadmin não vê opção Liberar console', async ({ page }) => {
    await page.route('**/api/**', async (route) => {
      const path = new URL(route.request().url()).pathname.replace(/^\/api/, '');
      if (path === '/me/session') {
        return route.fulfill({
          json: {
            authenticated: true,
            user: { id: 'admin-1', username: 'admin', roles: ['admin'], admin_mfa_required: false, mfa_enabled: true, mfa_verified: true, permission_overrides: {} },
          },
        });
      }
      if (path === '/features') return route.fulfill({ json: FEATURES });
      if (path === '/admin/consoles') return route.fulfill({ json: [makeConsole()] });
      return route.fulfill({ json: [] });
    });

    await page.goto('/admin/consoles');
    const select = page.getByRole('button', { name: 'Ações de PS5 Sala 01' });
    await expect(select).toBeVisible();
    await select.click();
    await expect(page.getByRole('menuitem', { name: 'Liberar console', exact: true })).toHaveCount(0);
    await expect(page.getByRole('menuitem', { name: 'Ver', exact: true })).toHaveCount(1);
    await expect(page.getByRole('menuitem', { name: 'Editar', exact: true })).toHaveCount(1);
    await expect(page.getByRole('menuitem', { name: 'Excluir', exact: true })).toHaveCount(1);
  });
});

test.describe('Card #335: Ações diretas em Usuários e permissões', () => {
  for (const viewport of [
    { width: 1400, height: 900 },
    { width: 390, height: 844 },
    { width: 360, height: 800 },
  ]) {
    test(`CT01-CT10 usuários (${viewport.width}x${viewport.height}): sem Executar, confirmações, loading, erro, permissões e papéis`, async ({
      page,
    }) => {
      await page.setViewportSize(viewport);
      let users = [
        {
          id: 'u-self',
          username: 'superadmin',
          full_name: 'Super Admin',
          email: 'super@example.com',
          roles: ['superadmin'],
          status: 'active',
          booking_blocked_at: null,
          last_login_at: '2026-12-10T10:00:00Z',
        },
        {
          id: 'u-target',
          username: 'jogador1',
          full_name: 'Jogador Um',
          email: 'jogador1@example.com',
          roles: ['player'],
          status: 'active',
          booking_blocked_at: null,
          last_login_at: '2026-12-10T11:00:00Z',
        },
      ];

      let suspendCalls = 0;
      let deleteCalls = 0;
      let roleCalls = 0;
      let permCalls = 0;
      let failPermOnce = true;
      let holdSuspend: (() => void) | null = null;

      await page.route('**/api/**', async (route) => {
        const req = route.request();
        const url = new URL(req.url());
        const path = url.pathname.replace(/^\/api/, '');

        if (path === '/me/session') {
          return route.fulfill({
            json: {
              authenticated: true,
              user: {
                id: 'u-self',
                username: 'superadmin',
                roles: ['superadmin'],
                admin_mfa_required: false,
                mfa_enabled: true,
                mfa_verified: true,
                permission_overrides: {},
              },
            },
          });
        }
        if (path === '/features') return route.fulfill({ json: FEATURES });
        if (path === '/admin/users' && req.method() === 'GET') return route.fulfill({ json: users });
        if (path === '/admin/users/u-target/suspension' && req.method() === 'POST') {
          suspendCalls += 1;
          if (holdSuspend) {
            await new Promise<void>((resolve) => {
              const prev = holdSuspend;
              holdSuspend = () => {
                prev?.();
                resolve();
              };
            });
          }
          const body = req.postDataJSON();
          users = users.map((u) => (u.id === 'u-target' ? { ...u, status: body.suspend ? 'suspended' : 'active' } : u));
          return route.fulfill({ json: { ok: true } });
        }
        if (path === '/admin/users/u-target/permissions' && req.method() === 'GET') {
          permCalls += 1;
          if (failPermOnce) {
            failPermOnce = false;
            return route.fulfill({ status: 500, json: { detail: 'Erro ao carregar permissões.' } });
          }
          return route.fulfill({
            json: { version: 1, overrides: {}, profile_id: null, profiles: [], catalog: [] },
          });
        }
        if (path === '/admin/users/u-target' && req.method() === 'DELETE') {
          deleteCalls += 1;
          users = users.filter((u) => u.id !== 'u-target');
          return route.fulfill({ json: { ok: true } });
        }
        if (path === '/admin/users/u-target/roles' && req.method() === 'POST') {
          roleCalls += 1;
          const body = req.postDataJSON();
          users = users.map((u) =>
            u.id === 'u-target'
              ? { ...u, roles: body.grant ? [...u.roles, body.role] : u.roles.filter((x) => x !== body.role) }
              : u,
          );
          return route.fulfill({ json: { ok: true } });
        }
        if (path === '/admin/permission-profiles') return route.fulfill({ json: { profiles: [], catalog: [] } });
        return route.fulfill({ json: [] });
      });

      await page.goto('/admin/usuarios');
      const targetSelect = page.getByRole('button', { name: 'Ações de jogador1' });
      const selfSelect = page.getByRole('button', { name: 'Ações de superadmin' });
      await expect(targetSelect).toBeVisible();
      // CT01: sem botão Executar
      await expect(page.getByRole('button', { name: 'Executar', exact: true })).toHaveCount(0);
      await expect(targetSelect).toHaveAttribute('aria-expanded', 'false');
      await assertNoHorizontalOverflow(page);

      // CT09: próprio usuário não tem Permissões nem Excluir; outro usuário tem
      await selfSelect.click();
      await expect(page.getByRole('menuitem', { name: 'Permissões', exact: true })).toHaveCount(0);
      await expect(page.getByRole('menuitem', { name: 'Excluir', exact: true })).toHaveCount(0);
      await page.keyboard.press('Escape');
      await targetSelect.click();
      await expect(page.getByRole('menuitem', { name: 'Permissões', exact: true })).toHaveCount(1);
      await expect(page.getByRole('menuitem', { name: 'Excluir', exact: true })).toHaveCount(1);
      await page.keyboard.press('Escape');

      // CT03: opção padrão não executa nada
      await targetSelect.click();
      await page.keyboard.press('Escape');
      expect(suspendCalls + permCalls + deleteCalls).toBe(0);

      // CT04 & CT05 & CT08: Suspender abre modal de confirmação; cancelar não altera nada e permite escolher de novo
      await targetSelect.click(); await page.getByRole('menuitem', { name: 'Suspender', exact: true }).click();
      const suspModal = page.getByRole('dialog', { name: 'Suspender jogador1?' });
      await expect(suspModal).toBeVisible();
      expect(suspendCalls).toBe(0);
      await suspModal.getByRole('button', { name: 'Voltar', exact: true }).click();
      await expect(suspModal).toHaveCount(0);
      expect(suspendCalls).toBe(0);
      await expect(targetSelect).toHaveAttribute('aria-expanded', 'false');

      // Seleciona Suspender novamente, confirma com motivo e verifica loading + atualização de dados (CT06/CT07/CT08)
      holdSuspend = () => {};
      const releaseSuspend = () => {
        const fn = holdSuspend;
        holdSuspend = null;
        fn?.();
      };
      await targetSelect.click(); await page.getByRole('menuitem', { name: 'Suspender', exact: true }).click();
      const suspModal2 = page.getByRole('dialog', { name: 'Suspender jogador1?' });
      await suspModal2.getByLabel('Motivo da suspensão').fill('Violação de conduta.');
      await suspModal2.getByRole('button', { name: 'Suspender', exact: true }).click();
      await expect(targetSelect).toBeDisabled();
      await expect(targetSelect).toHaveAttribute('aria-busy', 'true');
      expect(suspendCalls).toBe(1);
      releaseSuspend();

      await expect(page.getByText('Atualizado.')).toBeVisible();
      await expect(page.getByRole('table').getByText('Suspenso', { exact: true })).toBeVisible();
      await expect(targetSelect).toBeEnabled();
      await expect(targetSelect).toHaveAttribute('aria-expanded', 'false');

      // CT07 & CT08: Permissões com erro 500 -> alerta + restaura -> nova seleção abre modal
      await targetSelect.click(); await page.getByRole('menuitem', { name: 'Permissões', exact: true }).click();
      await expect(page.getByText('Erro ao carregar permissões.')).toBeVisible();
      await expect(targetSelect).toHaveAttribute('aria-expanded', 'false');
      await targetSelect.click(); await page.getByRole('menuitem', { name: 'Permissões', exact: true }).click();
      const permModal = page.getByRole('dialog', { name: 'Permissões de jogador1' });
      await expect(permModal).toBeVisible();
      await permModal.getByRole('button', { name: 'Fechar', exact: true }).click();

      // CT05: alteração de papéis exige confirmação explícita; cancelar nunca chama a API nem altera dados
      const rolesSelect = targetSelect;
      await rolesSelect.click(); await page.getByRole('menuitem', { name: 'Conceder Superadministrador', exact: true }).click();
      const superModal = page.getByRole('dialog', { name: 'Conceder papel Superadministrador?' });
      await expect(superModal).toBeVisible();
      await expect(superModal.getByText(/acesso administrativo total/i)).toBeVisible();
      expect(roleCalls).toBe(0);
      await superModal.getByRole('button', { name: 'Voltar', exact: true }).click();
      await expect(superModal).toHaveCount(0);
      expect(roleCalls).toBe(0);
      await expect(rolesSelect).toHaveAttribute('aria-expanded', 'false');

      await rolesSelect.click(); await page.getByRole('menuitem', { name: 'Conceder Operador', exact: true }).click();
      const roleGrantModal = page.getByRole('dialog', { name: 'Conceder papel Operador?' });
      await expect(roleGrantModal).toBeVisible();
      expect(roleCalls).toBe(0);
      await roleGrantModal.getByRole('button', { name: 'Voltar', exact: true }).click();
      await expect(roleGrantModal).toHaveCount(0);
      expect(roleCalls).toBe(0);

      // Seleciona novamente e confirma a concessão
      await rolesSelect.click(); await page.getByRole('menuitem', { name: 'Conceder Operador', exact: true }).click();
      const roleGrantModal2 = page.getByRole('dialog', { name: 'Conceder papel Operador?' });
      await roleGrantModal2.getByRole('button', { name: 'Confirmar concessão', exact: true }).click();
      await expect.poll(() => roleCalls).toBe(1);
      await expect(page.getByText('Papéis atualizados.')).toBeVisible();
      await expect(page.locator('td[data-label="Papéis"]', { hasText: 'Operador' })).toBeVisible();
      await expect(rolesSelect).toHaveAttribute('aria-expanded', 'false');

      // Remoção de papel também exige confirmação e cancelar não remove
      await rolesSelect.click(); await page.getByRole('menuitem', { name: 'Remover Operador', exact: true }).click();
      const roleRemoveModal = page.getByRole('dialog', { name: 'Remover papel Operador?' });
      await expect(roleRemoveModal).toBeVisible();
      expect(roleCalls).toBe(1);
      await roleRemoveModal.getByRole('button', { name: 'Voltar', exact: true }).click();
      expect(roleCalls).toBe(1);
      await rolesSelect.click(); await page.getByRole('menuitem', { name: 'Remover Operador', exact: true }).click();
      await page.getByRole('dialog', { name: 'Remover papel Operador?' }).getByRole('button', { name: 'Confirmar remoção', exact: true }).click();
      await expect.poll(() => roleCalls).toBe(2);
      await expect(rolesSelect).toHaveAttribute('aria-expanded', 'false');

      // CT04 & CT05: Excluir preserva confirmação e cancelar não remove; confirmar remove da lista
      await targetSelect.click(); await page.getByRole('menuitem', { name: 'Excluir', exact: true }).click();
      const delModal = page.getByRole('dialog', { name: 'Excluir jogador1?' });
      await expect(delModal).toBeVisible();
      expect(deleteCalls).toBe(0);
      await delModal.getByRole('button', { name: 'Voltar', exact: true }).click();
      expect(deleteCalls).toBe(0);

      await targetSelect.click(); await page.getByRole('menuitem', { name: 'Excluir', exact: true }).click();
      const delModal2 = page.getByRole('dialog', { name: 'Excluir jogador1?' });
      await delModal2.getByLabel('Motivo da exclusão').fill('Conta duplicada solicitada.');
      await delModal2.getByRole('button', { name: 'Excluir', exact: true }).click();
      await expect.poll(() => deleteCalls).toBe(1);
      await expect(page.getByText('Usuário excluído.')).toBeVisible();
      await expect(page.getByRole('button', { name: 'Ações de jogador1' })).toHaveCount(0);
      await assertNoHorizontalOverflow(page);
    });
  }

  test('CT09 usuários: operador vê apenas ações permitidas para seu papel', async ({ page }) => {
    await page.route('**/api/**', async (route) => {
      const path = new URL(route.request().url()).pathname.replace(/^\/api/, '');
      if (path === '/me/session') {
        return route.fulfill({
          json: {
            authenticated: true,
            user: { id: 'op-1', username: 'operador', roles: ['operator'], admin_mfa_required: false, mfa_enabled: true, mfa_verified: true, permission_overrides: {} },
          },
        });
      }
      if (path === '/features') return route.fulfill({ json: FEATURES });
      if (path === '/admin/users') {
        return route.fulfill({
          json: [
            { id: 'u-2', username: 'jogador2', full_name: 'Jogador Dois', email: 'j2@example.com', roles: ['player'], status: 'active', booking_blocked_at: null, last_login_at: null },
          ],
        });
      }
      return route.fulfill({ json: [] });
    });

    await page.goto('/admin/usuarios');
    const select = page.getByRole('button', { name: 'Ações de jogador2' });
    await expect(select).toBeVisible();
    await select.click();
    await expect(page.getByRole('menuitem')).toHaveText(['Suspender']);
    await expect(page.getByRole('menuitem', { name: /Conceder|Remover/ })).toHaveCount(0);
  });
});
