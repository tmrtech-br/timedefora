import { expect, test } from '@playwright/test';

for (const platform of ['PS4', 'PS5']) {
  for (const owner of ['owner-test', null]) {
    for (const selected of ['chosen', '']) {
    test(`${platform} LAN: conta filtrada por agente, dono e vínculo (${owner ?? 'operação'}, ${selected || 'automática'})`, async ({ page }) => {
      const saved: Record<string, unknown>[] = [];
      const consoleData = {
        id: 'console-mel0050', code: `${platform}-TESTE`, name: 'Console Teste', platform_code: platform,
        owner_user_id: owner, owner_requested_psn_account_id: 'chosen', status: 'offline', is_published: false, model: '', serial_number: null,
        location: '', description: '', tests: [], hours: [], pairing: null, last_health: null,
        active_session: null, current_assignment: null, method_history: [],
        connection: { method: 'remote_play_native', network_route: 'lan', connection_status: 'offline',
          agent_id: 'agent-test', console_identifier: 'console', internal_host: '192.0.2.1',
          psn_account_id: null, resolution: '720p', fps: 30, codec: 'h264', bitrate_kbps: 6000, version: 1 },
      };
      const account = { id: 'chosen', label: 'Conta permitida', agent_id: 'agent-test', owner_user_id: owner, status: 'linked' };
      await page.route('**/api/**', async (route) => {
        const request = route.request();
        const path = new URL(request.url()).pathname;
        if (path === '/api/maintenance') return route.fulfill({ json: { state: 'off' } });
        if (path === '/api/me/session') return route.fulfill({ json: { authenticated: true, user: {
          id: 'admin-test', full_name: 'Admin Teste', username: 'admin', email: 'admin@example.test',
          status: 'active', email_verified: true, roles: ['superadmin'], mfa_enabled: true,
          mfa_verified: true, admin_mfa_required: false, permission_overrides: {},
        } } });
        if (path === '/api/admin/consoles') return route.fulfill({ json: [consoleData] });
        if (path === '/api/admin/consoles/console-mel0050/connection') {
          saved.push(request.postDataJSON());
          Object.assign(consoleData.connection, request.postDataJSON());
          consoleData.connection.version++;
          return route.fulfill({ json: consoleData });
        }
        if (path === '/api/admin/consoles/console-mel0050') return route.fulfill({ json: consoleData });
        if (path === '/api/admin/connection-methods') return route.fulfill({ json: [{
          method: 'remote_play_native', label: 'Remote Play nativo', applicable: true, operational: true, guide: '',
        }] });
        if (path === '/api/admin/agents') return route.fulfill({ json: [
          { id: 'agent-test', name: 'Agente Teste', is_simulated: false },
        ] });
        if (path === '/api/admin/psn-accounts') return route.fulfill({ json: [account,
          { ...account, id: 'other-agent', label: 'Outro agente', agent_id: 'outro' },
          { ...account, id: 'other-owner', label: 'Outro dono', owner_user_id: owner ? null : 'outro' },
          { ...account, id: 'pending', label: 'Sem vínculo', status: 'pending' },
        ] });
        return route.fulfill({ json: [] });
      });
      await page.goto('/admin/consoles');
      await page.getByRole('button', { name: /^Ações de/ }).first().click(); await page.getByRole('menuitem', { name: 'Editar', exact: true }).click();
      await page.getByRole('button', { name: /Método de conexão e transmissão/ }).first().click();
      const select = page.getByLabel('Conta PSN do console', { exact: false });
      await expect(select).toBeVisible();
      await expect(select.locator('option')).toHaveText(['Seleção automática (comportamento atual)', 'Conta permitida']);
      await expect(select).toHaveValue('');
      if (platform === 'PS4') {
        await page.getByLabel('Rota de rede', { exact: false }).selectOption('internet_psn');
        await expect(page.getByLabel('Conta PSN vinculada', { exact: false })).toBeVisible();
        await expect(select).toHaveCount(0);
        await page.getByLabel('Rota de rede', { exact: false }).selectOption('lan');
      }
      await select.selectOption(selected);
      await page.getByRole('button', { name: 'Salvar configuração', exact: true }).click();
      await expect.poll(() => saved.length).toBe(1);
      expect(saved[0]).toMatchObject({ network_route: 'lan', psn_account_id: selected || null, agent_id: 'agent-test' });
    });
    }
  }
}

test('card 506: salvar a conexão do console bloqueia a tela até a resposta e envia uma vez só', async ({ page }) => {
  let saved = 0;
  const consoleData = {
    id: 'console-506', code: 'PS5-TESTE', name: 'Console Teste', platform_code: 'PS5', owner_user_id: null, status: 'offline',
    is_published: false, model: '', serial_number: null, location: '', description: '', tests: [], hours: [], pairing: null,
    last_health: null, active_session: null, current_assignment: null, method_history: [],
    connection: { method: 'remote_play_native', network_route: 'lan', connection_status: 'offline', agent_id: 'agent-test',
      console_identifier: 'console', internal_host: '192.0.2.1', psn_account_id: null, resolution: '720p', fps: 30, codec: 'h264',
      bitrate_kbps: 6000, version: 1 },
  };
  await page.route('**/api/**', async (route) => {
    const path = new URL(route.request().url()).pathname;
    if (path === '/api/maintenance') return route.fulfill({ json: { state: 'off' } });
    if (path === '/api/me/session') return route.fulfill({ json: { authenticated: true, user: {
      id: 'admin-test', full_name: 'Admin Teste', username: 'admin', email: 'admin@example.test', status: 'active',
      email_verified: true, roles: ['superadmin'], mfa_enabled: true, mfa_verified: true, admin_mfa_required: false,
      permission_overrides: {} } } });
    if (path === '/api/admin/consoles') return route.fulfill({ json: [consoleData] });
    if (path === '/api/admin/consoles/console-506/connection') {
      saved += 1;
      await new Promise((resolve) => setTimeout(resolve, 3000));
      return route.fulfill({ json: consoleData });
    }
    if (path === '/api/admin/consoles/console-506') return route.fulfill({ json: consoleData });
    if (path === '/api/admin/connection-methods') return route.fulfill({ json: [{
      method: 'remote_play_native', label: 'Remote Play nativo', applicable: true, operational: true, guide: '' }] });
    if (path === '/api/admin/agents') return route.fulfill({ json: [{ id: 'agent-test', name: 'Agente Teste', is_simulated: false }] });
    return route.fulfill({ json: [] });
  });
  await page.goto('/admin/consoles');
  await page.getByRole('button', { name: /^Ações de/ }).first().click();
  await page.getByRole('menuitem', { name: 'Editar', exact: true }).click();
  await page.getByRole('button', { name: /Método de conexão e transmissão/ }).first().click();
  await page.getByRole('button', { name: 'Salvar configuração', exact: true }).click();
  const busy = page.getByRole('dialog', { name: 'Salvando conexão' });
  await expect(busy).toBeVisible();
  for (let i = 0; i < 3; i += 1) await page.keyboard.press('Escape');
  await expect(busy).toBeVisible();
  await expect(busy).toBeHidden({ timeout: 15_000 });
  expect(saved).toBe(1);
});
