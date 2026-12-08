import { expect, test, type Page } from '@playwright/test';

const CONSOLE_ID = '11111111-1111-4111-8111-111111111111';

function buildConsole(activeSession: { id: string } | null) {
  return {
    id: CONSOLE_ID,
    code: 'PS4-TESTE',
    name: 'PS4 Teste',
    platform_code: 'PS4',
    status: 'online',
    is_published: true,
    model: 'CUH-2215',
    serial_number: null,
    location: 'Sala 1',
    description: '',
    connection: {
      method: 'remote_play_native',
      method_label: 'Remote Play nativo',
      network_route: 'internet_psn',
      connection_status: 'online',
      agent_id: 'agent-1',
      psn_account_id: 'psn-1',
      validated_at: '2026-01-01T00:00:00Z',
      video_validated_at: '2026-01-01T00:00:00Z',
      audio_validated_at: '2026-01-01T00:00:00Z',
      control_validated_at: '2026-01-01T00:00:00Z',
      heartbeat_validated_at: '2026-01-01T00:00:00Z',
      version: 1,
    },
    tests: [],
    last_health: null,
    current_assignment: null,
    active_session: activeSession,
    pairing: null,
    method_history: [],
    hours: [],
  };
}

async function mockAdminConsoles(page: Page, activeSession: { id: string } | null) {
  const consoleData = buildConsole(activeSession);

  await page.route('**/api/**', async (route) => {
    const url = new URL(route.request().url());
    const path = url.pathname;
    const method = route.request().method();

    if (path === '/api/maintenance') {
      return route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ state: 'off' }) });
    }

    if (path === '/api/me/session') {
      return route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          authenticated: true,
          user: {
            id: 'admin-1',
            full_name: 'Admin Teste',
            username: 'admin',
            email: 'admin@locaplay.test',
            status: 'active',
            avatar_url: null,
            email_verified: true,
            roles: ['admin'],
            mfa_enabled: true,
            mfa_verified: true,
            has_password: true,
            admin_mfa_required: false,
            permission_overrides: {},
            unread_notifications: 0,
            marketing_opt_in: false,
            created_at: '2026-01-01T00:00:00Z',
          },
        }),
      });
    }

    if (path === '/api/admin/owner-reviews') {
      return route.fulfill({ status: 200, contentType: 'application/json', body: '[]' });
    }

    if (path === '/api/admin/consoles' && method === 'GET') {
      return route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify([consoleData]) });
    }

    if (path === `/api/admin/consoles/${CONSOLE_ID}` && method === 'GET') {
      return route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(consoleData) });
    }

    if (path.startsWith('/api/admin/connection-methods')) {
      return route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify([
          {
            method: 'remote_play_native',
            label: 'Remote Play nativo',
            status: 'beta',
            applicable: true,
            operational: true,
            guide: '',
            needs: [],
          },
        ]),
      });
    }

    if (path === '/api/admin/agents') {
      return route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify([{ id: 'agent-1', name: 'Agente 1', is_simulated: false }]),
      });
    }

    if (
      path === '/api/admin/psn-accounts' ||
      path === '/api/admin/capture-devices' ||
      path === '/api/admin/control-adapters' ||
      path === '/api/admin/games' ||
      path.startsWith('/api/admin/assignments')
    ) {
      return route.fulfill({ status: 200, contentType: 'application/json', body: '[]' });
    }

    if (path === `/api/admin/consoles/${CONSOLE_ID}/launch-scripts`) {
      return route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          console: { id: CONSOLE_ID, name: 'PS4 Teste', platform_code: 'PS4' },
          games: [],
          agent_ready: true,
          buttons: [],
          psn_online_id: null,
        }),
      });
    }

    return route.fulfill({ status: 200, contentType: 'application/json', body: '[]' });
  });
}

async function openDiagnosticsTab(page: Page) {
  await page.goto('/admin/consoles');
  await page.getByRole('combobox', { name: /^Ações de/ }).first().selectOption({ label: 'Editar' });
  await page.getByRole('button', { name: 'Executar', exact: true }).first().click();
  await page.getByRole('button', { name: /Testes e diagnóstico/i }).first().click();
  await expect(page.getByRole('button', { name: 'Executar todos os testes' })).toBeVisible();
}

test.describe('BUG-0054: Diagnóstico do console no admin', () => {
  test('com sessão ativa, os 3 botões exibem aviso claro em até 2 s', async ({ page }) => {
    let diagnosticPosts = 0;
    await mockAdminConsoles(page, { id: 'sess-1' });
    await page.route(`**/api/admin/consoles/${CONSOLE_ID}/diagnostic-runs`, async (route) => {
      diagnosticPosts += 1;
      await route.fulfill({ status: 202, contentType: 'application/json', body: JSON.stringify({ id: 'run-1', status: 'queued' }) });
    });

    await openDiagnosticsTab(page);

    for (const testName of [null, 'Testar imagem e áudio', 'Testar controles']) {
      if (testName) {
        await page.getByRole('combobox', { name: 'Selecionar teste' }).selectOption({ label: testName });
        await page.getByRole('button', { name: 'Executar', exact: true }).click();
      } else await page.getByRole('button', { name: 'Executar todos os testes' }).click();
      await expect(page.getByText(/não foi executado.*sessão de jogo em andamento.*aguarde a sessão terminar/i)).toBeVisible({
        timeout: 2000,
      });
    }

    expect(diagnosticPosts).toBe(0);
  });

  test('sem sessão ativa, o fluxo normal de diagnóstico não muda', async ({ page }) => {
    await mockAdminConsoles(page, null);
    await page.route(`**/api/admin/consoles/${CONSOLE_ID}/diagnostic-runs`, async (route) => {
      await route.fulfill({
        status: 202,
        contentType: 'application/json',
        body: JSON.stringify({ id: 'run-ok', status: 'queued' }),
      });
    });
    await page.route(`**/api/admin/consoles/${CONSOLE_ID}/diagnostic-runs/run-ok`, async (route) => {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          id: 'run-ok',
          status: 'completed',
          results: [{ test_type: 'video_audio', result: 'passed', message: 'OK' }],
        }),
      });
    });

    await openDiagnosticsTab(page);
    await page.getByRole('combobox', { name: 'Selecionar teste' }).selectOption({ label: 'Testar imagem e áudio' });
    await page.getByRole('button', { name: 'Executar', exact: true }).click();

    await expect(page.getByText('Resultado do diagnóstico')).toBeVisible({ timeout: 5000 });
    await expect(page.getByText(/sessão de jogo em andamento/i)).toHaveCount(0);
  });

  test('em erro de rede, o botão exibe retorno claro de erro', async ({ page }) => {
    await mockAdminConsoles(page, null);
    await page.route(`**/api/admin/consoles/${CONSOLE_ID}/diagnostic-runs`, async (route) => {
      await route.abort('failed');
    });

    await openDiagnosticsTab(page);
    await page.getByRole('button', { name: 'Executar todos os testes' }).click();

    await expect(page.getByText(/Sem conexão com o servidor/i).first()).toBeVisible({ timeout: 2000 });
  });

  test('quando o pedido é cancelado sem executar, exibe retorno visível ao admin', async ({ page }) => {
    await mockAdminConsoles(page, null);
    await page.route(`**/api/admin/consoles/${CONSOLE_ID}/diagnostic-runs`, async (route) => {
      await route.fulfill({
        status: 202,
        contentType: 'application/json',
        body: JSON.stringify({ id: 'run-cancelled', status: 'queued' }),
      });
    });
    await page.route(`**/api/admin/consoles/${CONSOLE_ID}/diagnostic-runs/run-cancelled`, async (route) => {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          id: 'run-cancelled',
          status: 'cancelled',
          results: [],
        }),
      });
    });

    await openDiagnosticsTab(page);
    await page.getByRole('combobox', { name: 'Selecionar teste' }).selectOption({ label: 'Testar controles' });
    await page.getByRole('button', { name: 'Executar', exact: true }).click();

    await expect(page.getByText(/não foi executado.*cancelado antes de iniciar/i)).toBeVisible({ timeout: 5000 });
  });
});
