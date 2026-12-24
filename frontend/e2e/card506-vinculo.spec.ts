import { expect, test, type Page, type Route } from '@playwright/test';
import { installMockApi, makeUserSession } from './fixtures/mockApi';
import { assertNotProduction } from './helpers/env';
import { continueOwnerRegistration } from './helpers/ownerActions';

// Card 506, P1.2 e P1.3: vincular/desvincular console e validar conta Sony bloqueiam a tela. Tudo mockado.
test.beforeEach(() => assertNotProduction('card506-vinculo'));

async function slow(route: Route, writes: string[], json: unknown = { ok: true }) {
  writes.push(`${route.request().method()} ${new URL(route.request().url()).pathname}`);
  await new Promise((resolve) => setTimeout(resolve, 1500));
  await route.fulfill({ json });
}

async function blocks(page: Page, title: string) {
  const dialog = page.getByRole('dialog', { name: title });
  await expect(dialog).toBeVisible();
  await expect(dialog).toHaveCount(0);
}

test('proprietário: usar conta PSN no console', async ({ page }) => {
  const writes: string[] = [];
  const consoleRow = { id: 'c1', code: 'PS5-NOVO', name: 'PS5 novo', platform_code: 'PS5', status: 'unconfigured', review_status: 'draft',
    is_published: false, model: '', serial_number: null, owner_notes: '', pending: {}, psn_account_id: null,
    owner_requested_psn_account_id: null, agent_state: 'assigned', approved_at: null };
  const account = { id: 'a1', label: 'Conta em uso', status: 'linked', agent_id: null, last_check_at: null, online_id: 'dono_psn', sony_tested: true,
    app_link_status: 'active', app_link_cleanup_pending: false, ps5_queried: true };
  await installMockApi(page, makeUserSession(['owner', 'client']), async ({ route, path, method }) => {
    if (method === 'PUT' && path === '/api/owner/consoles/c1/connection') { void slow(route, writes); return true; }
    const data: Record<string, unknown> = {
      '/api/features': { ps5_psn_enabled: true, psapp_link_enabled: true },
      '/api/owner/program-terms': { is_owner: true, accepted_at: '2026-11-01T00:00:00Z' },
      '/api/owner/consoles': [consoleRow], '/api/owner/payouts': [], '/api/owner/payout-destination': {},
      '/api/owner/psn-accounts': [account],
      '/api/owner/consoles/c1/review': { status: 'draft', setup: { connection: false, psn: false, games: false, price: false, availability: false },
        pending: {}, pending_windows: [], missing: [], agent_state: 'assigned',
        step2: { account_selected: false, sony_linked: false, sony_tested: false, psapp_linked: false, ps5_queried: false, can_continue: false } },
    };
    if (!(path in data)) return false;
    await route.fulfill({ json: data[path] });
    return true;
  });
  await page.goto('/proprietario#cadastro');
  await continueOwnerRegistration(page);
  await page.getByRole('button', { name: 'Ações da conta Conta em uso' }).click();
  await page.getByRole('menuitem', { name: 'Usar neste console' }).click();
  await blocks(page, 'Salvando conexão');
  expect(writes).toEqual(['PUT /api/owner/consoles/c1/connection']);
});

const consoleRecord = {
  id: 'c-1', code: 'PS5-0001', name: 'PS5 0001', platform_code: 'PS5', status: 'online', is_published: false, model: '', serial_number: null,
  location: 'Livres', description: '', review_status: 'draft', pending: {},
  connection: { method: 'remote_play_direct', method_label: 'Remote Play direto', connection_status: 'online', agent_id: null, psn_account_id: 'p1',
    validated_at: '2026-01-01T00:00:00Z', video_validated_at: null, audio_validated_at: null, control_validated_at: null, heartbeat_validated_at: null, version: 1 },
  tests: [], last_health: null, current_assignment: null, current_assignments: [], active_session: null, pairing: null, hours: [],
  publication_games: { offered_count: 0, excluded_games: [] },
};

for (const [button, confirm] of [['Desativar', null], ['Desvincular conta PSN', 'Desvincular']] as const) {
  test(`admin: ${button}`, async ({ page }) => {
    const writes: string[] = [];
    await installMockApi(page, makeUserSession(['superadmin']), async ({ route, path, method }) => {
      if (method === 'PUT' && path === '/api/admin/consoles/c-1/connection') { void slow(route, writes); return true; }
      if (path === '/api/admin/consoles') { await route.fulfill({ json: [consoleRecord] }); return true; }
      if (path === '/api/admin/consoles/c-1') { await route.fulfill({ json: consoleRecord }); return true; }
      return false;
    });
    await page.goto('/admin/consoles');
    await page.getByRole('button', { name: /^Ações de/ }).first().click();
    await page.getByRole('menuitem', { name: 'Editar', exact: true }).click();
    await page.locator('nav.ce-menu:visible').getByRole('button', { name: /Método de conexão/ }).first().click();
    await page.getByRole('button', { name: button, exact: true }).click();
    if (confirm) await page.getByRole('dialog').getByRole('button', { name: confirm, exact: true }).click();
    await blocks(page, 'Salvando conexão');
    expect(writes).toEqual(['PUT /api/admin/consoles/c-1/connection']);
  });
}

async function openPs4(page: Page, handle: (route: Route, path: string) => boolean) {
  const account = { id: 'psn', label: 'Conta de teste', agent_name: 'Windows', agent_id: 'agent', status: 'linked', sony_tested: true, platforms: ['PS4'] };
  await installMockApi(page, makeUserSession(['superadmin']), async ({ route, path, method }) => {
    if (method === 'POST' && handle(route, path)) return true;
    if (path === '/api/admin/psn-accounts') { await route.fulfill({ json: [account] }); return true; }
    if (path === '/api/admin/psn-accounts/options') { await route.fulfill({ json: { chiaki_import_enabled: false } }); return true; }
    if (path === '/api/admin/agents') { await route.fulfill({ json: [{ id: 'agent', name: 'Windows', is_simulated: false }] }); return true; }
    return false;
  });
  await page.goto('/admin/contas-psn');
  await page.getByRole('button', { name: 'Ações', exact: true }).click();
  const actions = page.getByRole('dialog', { name: `Ações da conta ${account.label}` });
  await expect(actions.getByLabel('Console')).toHaveValue('PS4');
  return actions;
}

test('admin: conta Sony PS4, Concluir vínculo', async ({ page }) => {
  const writes: string[] = [];
  const actions = await openPs4(page, (route, path) => {
    if (path.endsWith('/login/start')) { void route.fulfill({ json: { login_url: 'https://example.test/login' } }); return true; }
    if (path.endsWith('/login/finish')) { void slow(route, writes); return true; }
    return false;
  });
  await actions.getByRole('button', { name: 'Vincular', exact: true }).click();
  await actions.getByLabel('URL completa de retorno da Sony').fill('https://example.test/redirect?code=ficticio');
  await actions.getByRole('button', { name: 'Concluir vínculo' }).click();
  await blocks(page, 'Validando conta Sony');
  expect(writes).toEqual(['POST /api/admin/psn-accounts/psn/login/finish']);
});

test('admin: aviso de 30 s fica por cima da janela aberta', async ({ page }) => {
  await page.clock.install();
  const actions = await openPs4(page, (_route, path) => path.endsWith('/test'));   // nunca responde
  await actions.getByRole('button', { name: 'Testar autenticação', exact: true }).click();
  await page.clock.runFor(1000);
  await expect(page.getByRole('dialog', { name: 'Validando conta Sony' })).toBeVisible();
  await page.clock.runFor(31_000);
  const notice = page.getByText('Ainda sem resposta');
  await expect(notice).toBeVisible();
  expect(await notice.evaluate((node) => {
    const box = node.getBoundingClientRect();
    return node.contains(document.elementFromPoint(box.x + box.width / 2, box.y + box.height / 2));
  })).toBe(true);
});

for (const [button, suffix] of [['Testar autenticação', '/test'], ['Vincular', '/login/start']] as const) {
  test(`admin: conta Sony PS4, ${button}`, async ({ page }) => {
    const writes: string[] = [];
    const account = { id: 'psn', label: 'Conta de teste', agent_name: 'Windows', agent_id: 'agent', status: 'linked', sony_tested: true, platforms: ['PS4'] };
    await installMockApi(page, makeUserSession(['superadmin']), async ({ route, path, method }) => {
      if (method === 'POST' && path === `/api/admin/psn-accounts/psn${suffix}`) { void slow(route, writes, { ok: true, login_url: 'https://example.test/login' }); return true; }
      if (path === '/api/admin/psn-accounts') { await route.fulfill({ json: [account] }); return true; }
      if (path === '/api/admin/psn-accounts/options') { await route.fulfill({ json: { chiaki_import_enabled: false } }); return true; }
      if (path === '/api/admin/agents') { await route.fulfill({ json: [{ id: 'agent', name: 'Windows', is_simulated: false }] }); return true; }
      return false;
    });
    await page.goto('/admin/contas-psn');
    await page.getByRole('button', { name: 'Ações', exact: true }).click();
    const actions = page.getByRole('dialog', { name: `Ações da conta ${account.label}` });
    await expect(actions.getByLabel('Console')).toHaveValue('PS4');
    await actions.getByRole('button', { name: button, exact: true }).click();
    await blocks(page, 'Validando conta Sony');
    expect(writes).toEqual([`POST /api/admin/psn-accounts/psn${suffix}`]);
  });
}
