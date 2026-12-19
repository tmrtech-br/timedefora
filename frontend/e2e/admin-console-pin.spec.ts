import { expect, test, type Page } from '@playwright/test';

const CONSOLE_ID = '22222222-2222-2222-2222-222222222222';

type ConsoleFixtureOptions = {
  pairingStatus?: 'paired' | 'revoked' | null;
  connectionStatus?: string;
  validatedAt?: string | null;
  tests?: Array<{ test_type: string; result: string; simulated: boolean; message: string; run_at: string }>;
};

function makeAdminConsole(opts: ConsoleFixtureOptions = {}) {
  return {
    id: CONSOLE_ID,
    code: 'PS4-ADM-01',
    name: 'PS4 Teste PIN',
    platform_code: 'PS4',
    status: 'online',
    is_published: false,
    model: 'Slim',
    serial_number: null,
    owner_user_id: null,
    owner_onboarding_agent_id: null,
    owner_requested_psn_account_id: null,
    location: 'Rack 1',
    description: '',
    connection: {
      version: 1,
      method: 'remote_play_direct',
      method_label: 'Uso Remoto Direto',
      network_route: 'lan',
      connection_status: opts.connectionStatus ?? 'offline',
      agent_id: 'agent-1',
      agent_name: 'Agente 01',
      psn_account_id: null,
      internal_host: '192.168.1.50',
      console_identifier: 'PS4-01',
      discovery_mode: 'manual',
      resolution: '1080p',
      fps: 60,
      codec: 'h264',
      bitrate_kbps: 15000,
      low_latency: true,
      audio_enabled: true,
      validated_at: opts.validatedAt ?? null,
      video_validated_at: null,
      audio_validated_at: null,
      control_validated_at: null,
      heartbeat_validated_at: null,
    },
    tests: opts.tests ?? [],
    last_health: null,
    current_assignment: null,
    active_session: null,
    pairing: opts.pairingStatus ? { status: opts.pairingStatus } : null,
    method_history: [],
    operating_starts_at: null,
    operating_ends_at: null,
    hours: [],
  };
}

async function setupAdminMocks(page: Page, consoleData: ReturnType<typeof makeAdminConsole>) {
  const diagnosticPayloads: Array<Record<string, unknown>> = [];

  await page.route('**/api/**', async (route) => {
    const url = new URL(route.request().url());
    const path = url.pathname;
    const method = route.request().method();

    if (path === '/api/maintenance') {
      return route.fulfill({ json: { state: 'off' } });
    }
    if (path === '/api/me/session') {
      return route.fulfill({
        json: {
          authenticated: true,
          user: {
            id: 'admin-1',
            roles: ['admin'],
            username: 'AdminTeste',
            email: 'admin@example.test',
            email_verified: true,
            admin_mfa_required: false,
            mfa_enabled: false,
            mfa_verified: false,
            permission_overrides: {},
          },
        },
      });
    }
    if (path === '/api/admin/consoles') {
      return route.fulfill({ json: [consoleData] });
    }
    if (path === `/api/admin/consoles/${CONSOLE_ID}`) {
      return route.fulfill({ json: consoleData });
    }
    if (path === '/api/admin/connection-methods') {
      return route.fulfill({
        json: [{
          method: 'remote_play_direct',
          label: 'Uso Remoto Direto',
          status: 'active',
          applicable: true,
          operational: true,
          guide: '',
          needs: [],
        }],
      });
    }
    if (path === '/api/admin/agents') {
      return route.fulfill({ json: [{ id: 'agent-1', name: 'Agente 01', is_simulated: false }] });
    }
    if (path === `/api/admin/consoles/${CONSOLE_ID}/diagnostic-runs` && method === 'POST') {
      diagnosticPayloads.push(route.request().postDataJSON() as Record<string, unknown>);
      return route.fulfill({ json: { id: 'run-1' } });
    }
    if (path === `/api/admin/consoles/${CONSOLE_ID}/diagnostic-runs/run-1`) {
      return route.fulfill({
        json: {
          id: 'run-1',
          status: 'completed',
          results: [{ test_type: 'connection', result: 'passed', message: 'Conexão validada.' }],
        },
      });
    }
    return route.fulfill({ status: 200, json: [] });
  });

  return { diagnosticPayloads };
}

async function openDiagnosticsTab(page: Page) {
  await page.goto('/admin/consoles');
  await page.getByRole('button', { name: /^Ações de/ }).first().click(); await page.getByRole('menuitem', { name: 'Editar', exact: true }).click();
  await page.locator('button:visible', { hasText: 'Testes e diagnóstico' }).first().click();
}

test('console já pareado libera testes sem PIN e envia code null', async ({ page }) => {
  const { diagnosticPayloads } = await setupAdminMocks(
    page,
    makeAdminConsole({ pairingStatus: 'paired', connectionStatus: 'online' }),
  );

  await openDiagnosticsTab(page);

  const pinInput = page.getByRole('textbox', { name: 'Dígito 1 de 8' });
  await expect(pinInput).toBeDisabled();
  await expect(page.getByText('Console já pareado. Os testes estão liberados sem PIN.')).toBeVisible();
  await expect(page.getByRole('button', { name: 'Parear novamente' })).toBeVisible();
  await page.getByRole('button', { name: 'Selecionar teste' }).click();
  await expect(page.getByRole('menuitem', { name: 'Parear', exact: true })).toBeDisabled();
  await page.keyboard.press('Escape');

  const runAllButton = page.getByRole('button', { name: 'Executar todos os testes' });
  const testPicker = page.getByRole('button', { name: 'Selecionar teste' });
  await expect(runAllButton).toBeEnabled();
  await expect(testPicker).toBeEnabled();

  await testPicker.click(); await page.getByRole('menuitem', { name: 'Testar conexão', exact: true }).click();
  await expect.poll(() => diagnosticPayloads.length).toBe(1);
  expect(diagnosticPayloads[0]).toEqual({ code: null, test_type: 'connection' });
});

test('Parear novamente reabilita o campo e exige PIN de 8 dígitos', async ({ page }) => {
  await setupAdminMocks(
    page,
    makeAdminConsole({ pairingStatus: 'paired', connectionStatus: 'online' }),
  );

  await openDiagnosticsTab(page);

  const pinInput = page.getByRole('textbox', { name: 'Dígito 1 de 8' });
  const runAllButton = page.getByRole('button', { name: 'Executar todos os testes' });
  const pairButton = page.getByRole('menuitem', { name: 'Parear', exact: true });
  const testPicker = page.getByRole('button', { name: 'Selecionar teste' });

  await page.getByRole('button', { name: 'Parear novamente' }).click();

  await expect(pinInput).toBeEnabled();
  await expect(page.getByRole('button', { name: 'Cancelar' })).toBeVisible();
  await expect(runAllButton).toBeDisabled();
  await expect(page.getByRole('button', { name: 'Selecionar teste' })).toBeDisabled();

  for (let digit = 1; digit <= 8; digit++) await page.getByRole('textbox', { name: `Dígito ${digit} de 8` }).fill(String(digit));
  await expect(runAllButton).toBeEnabled();
  await testPicker.click();
  await expect(pairButton).toBeEnabled();
  await page.keyboard.press('Escape');

  await page.getByRole('button', { name: 'Cancelar' }).click();
  await expect(pinInput).toBeDisabled();
  await expect(pinInput).toHaveValue('');
  await expect(runAllButton).toBeEnabled();
  await testPicker.click();
  await expect(pairButton).toBeDisabled();
});

test('console não pareado continua bloqueado até informar PIN de 8 dígitos', async ({ page }) => {
  await setupAdminMocks(
    page,
    makeAdminConsole({ pairingStatus: null, connectionStatus: 'offline', validatedAt: null, tests: [] }),
  );

  await openDiagnosticsTab(page);

  const pinInput = page.getByRole('textbox', { name: 'Dígito 1 de 8' });
  const runAllButton = page.getByRole('button', { name: 'Executar todos os testes' });
  const testPicker = page.getByRole('button', { name: 'Selecionar teste' });
  const pairButton = page.getByRole('menuitem', { name: 'Parear', exact: true });

  await expect(pinInput).toBeEnabled();
  await expect(page.getByText(/O PIN é necessário para liberar os testes\./)).toBeVisible();
  await expect(runAllButton).toBeDisabled();
  await expect(testPicker).toBeDisabled();

  for (let digit = 1; digit <= 8; digit++) await page.getByRole('textbox', { name: `Dígito ${digit} de 8` }).fill(String(digit));
  await expect(runAllButton).toBeEnabled();
  await expect(testPicker).toBeEnabled();
  await testPicker.click();
  await expect(pairButton).toBeEnabled();
});

test('seção de testes com PIN em 390px não gera rolagem lateral', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await setupAdminMocks(
    page,
    makeAdminConsole({ pairingStatus: 'paired', connectionStatus: 'online' }),
  );

  await openDiagnosticsTab(page);
  await expect(page.getByText('Console já pareado. Os testes estão liberados sem PIN.')).toBeVisible();

  const noOverflow = await page.evaluate(
    () => document.documentElement.scrollWidth <= document.documentElement.clientWidth,
  );
  expect(noOverflow).toBe(true);
});
