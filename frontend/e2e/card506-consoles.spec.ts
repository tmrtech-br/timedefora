import { expect, test, type Page } from '@playwright/test';
import { assertNotProduction } from './helpers/env';

// Card 506, P2.7: ações de Consoles e Agentes giram o botão clicado enquanto o servidor não responde. Tudo mockado.
test.beforeEach(() => assertNotProduction('card506-consoles'));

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

async function mock(page: Page, write: string) {
  let release = () => {};
  const answered = new Promise<void>((resolve) => { release = resolve; });
  const consoleData = makeAdminConsole({ pairingStatus: 'paired', tests: [{ test_type: 'connection', result: 'passed', simulated: false, message: 'ok', run_at: '2026-12-01T12:00:00Z' }] });
  await page.route('**/api/**', async (route) => {
    const path = new URL(route.request().url()).pathname.replace(/^\/api/, '');
    if (route.request().method() !== 'GET' && path === write) {
      await answered;
      return route.fulfill({ json: path.endsWith('diagnostic-runs') ? { id: 'run-1' } : [] });
    }
    const data: Record<string, unknown> = {
      '/me/session': { authenticated: true, user: { id: 'a1', username: 'admin', roles: ['superadmin'], admin_mfa_required: false, mfa_enabled: true, mfa_verified: true, permission_overrides: {} } },
      '/maintenance': { state: 'off' },
      '/admin/consoles': [consoleData], [`/admin/consoles/${CONSOLE_ID}`]: consoleData,
      '/admin/connection-methods': [{ method: 'remote_play_direct', label: 'Uso Remoto Direto', status: 'active', applicable: true, operational: true, guide: '', needs: ['internal_host', 'agent_id'] }],
      '/admin/agents': [{ id: 'agent-1', name: 'Agente 01', host_name: 'host', endpoint_url: 'https://agente.example.test', status: 'online', is_simulated: false, max_simultaneous_consoles: 4,
        occupancy: { capacity: 4, peak: 0, consoles: [], intervals: [] } }],
      '/admin/agents/agent-1/cloud-orphans': { agent_online: true, agent_supports_cloud_v1: true, legacy_in_use: [],
        orphans: [{ source: 'config', key: 'chave1', label: 'Entrada 1', reason: 'Sem console', has_other_fields: false, suspension_active: false }] },
    };
    return route.fulfill({ json: data[path] ?? [] });
  });
  return () => release();
}

async function spins(page: Page, name: string, label: string, release: () => void) {
  await page.getByRole('button', { name, exact: true }).click();
  const busy = page.locator('button[aria-busy="true"]', { hasText: label });
  await expect(busy).toHaveCount(1);
  await expect(busy.locator('[data-spinner]')).toBeVisible();
  release();
  await expect(busy).toHaveCount(0);
}

async function editConsole(page: Page, step: string) {
  await page.goto('/admin/consoles');
  await page.getByRole('button', { name: /^Ações de/ }).first().click();
  await page.getByRole('menuitem', { name: 'Editar', exact: true }).click();
  await page.locator('button:visible', { hasText: step }).first().click();
}

test('Pesquisar consoles na rede local', async ({ page }) => {
  const release = await mock(page, `/admin/consoles/${CONSOLE_ID}/discover-lan`);
  await editConsole(page, 'Conexão');
  await spins(page, 'Pesquisar consoles na rede local', 'Pesquisando…', release);
});

test('Executar todos os testes', async ({ page }) => {
  const release = await mock(page, `/admin/consoles/${CONSOLE_ID}/diagnostic-runs`);
  await editConsole(page, 'Testes e diagnóstico');
  await spins(page, 'Executar todos os testes', 'Iniciando…', release);
});

test('Limpar diagnóstico', async ({ page }) => {
  const release = await mock(page, `/admin/consoles/${CONSOLE_ID}/tests`);
  await editConsole(page, 'Testes e diagnóstico');
  await spins(page, 'Limpar diagnóstico', 'Limpando…', release);
});

async function manageAgent(page: Page) {
  await page.goto('/admin/agentes');
  await page.getByRole('button', { name: 'Ações de Agente 01' }).click();
  await page.getByRole('menuitem', { name: 'Gerenciar agente' }).click();
  return page.getByRole('dialog', { name: 'Ações do agente' });
}

test('Executar ação do agente', async ({ page }) => {
  const release = await mock(page, '/admin/agents/agent-1/rotate-credentials');
  const dialog = await manageAgent(page);
  await dialog.getByLabel('Ação', { exact: true }).selectOption('rotate');
  await spins(page, 'Executar', 'Executando…', release);
});

test('Confirmar remoção de entrada órfã', async ({ page }) => {
  const release = await mock(page, '/admin/agents/agent-1/cloud-orphans/remove');
  const dialog = await manageAgent(page);
  await dialog.locator('summary', { hasText: 'Entradas Cloud órfãs' }).click();
  await dialog.getByRole('button', { name: /Inspecionar|Verificar|Consultar/ }).click();
  await dialog.getByRole('button', { name: 'Remover', exact: true }).click();
  await dialog.getByLabel(/Digite a chave/).fill('chave1');
  await dialog.getByLabel(/Motivo da remoção/).fill('Entrada antiga sem uso');
  await spins(page, 'Confirmar remoção', 'Removendo…', release);
});
