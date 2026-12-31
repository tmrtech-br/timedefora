import { continueOwnerRegistration } from './helpers/ownerActions';
import { expect, test, type Page } from '@playwright/test';
import { payoutReady } from './helpers/payout';

async function setup(page: Page, owner: boolean, enabled: unknown = true, submitted = false, legacyPortForward = false, chiakiPsn = false, featureDelay = 0) {
  const saved: Record<string, unknown>[] = [];
  let platform = 'PS5';
  const connection = { method: legacyPortForward || chiakiPsn ? 'remote_play_chiaki' : 'remote_play_native', network_route: chiakiPsn ? 'internet_psn' : legacyPortForward ? 'internet_port_forward' : 'lan', agent_id: 'pc',
    internal_host: '192.0.2.1', console_identifier: 'Sala', resolution: '1080p', fps: 60,
    codec: 'h265', bitrate_kbps: 9000, version: 7, connection_status: 'offline' };
  const accounts = ['a', 'b'].map(id => ({ id, label: `Conta ${id}`, status: 'linked', agent_id: 'pc', owner_user_id: owner ? 'owner' : null }));
  let account = 'a';
  const record = () => ({ id: 'console', code: 'TESTE', name: 'Console Teste', platform_code: platform,
    agent_id: 'pc', owner_user_id: owner ? 'owner' : null, owner_requested_psn_account_id: account,
    review_status: submitted ? 'submitted' : 'draft', is_published: false, model: '', location: '', description: '',
    tests: [], hours: [], connection, pending: submitted ? { connection: { method: 'remote_play_native', network_route: 'internet_psn' } } : {} });
  await page.route('**/api/**', async route => {
    const request = route.request();
    const path = new URL(request.url()).pathname;
    const reply = (json: unknown) => route.fulfill({ json });
    if (path === '/api/me/session') return reply({ authenticated: true, user: { id: 'owner', username: 'teste', roles: [owner ? 'owner' : 'superadmin'], email_verified: true, mfa_enabled: true, mfa_verified: true } });
    if (path === '/api/maintenance') return reply({ state: 'off' });
    if (path === '/api/features') {
      if (featureDelay) await new Promise(resolve => setTimeout(resolve, featureDelay));
      return reply({ ps5_psn_enabled: enabled });
    }
    if (path === '/api/owner/program-terms') return reply({ is_owner: true, accepted_at: '2026-12-01' });
    if (path.endsWith('/psn-accounts')) return reply(accounts);
    if (path.endsWith('/connection-methods')) return reply([{ method: 'remote_play_native', label: 'Remote Play nativo', applicable: true, operational: true }]);
    if (path.endsWith('/agents')) return reply([{ id: 'pc', name: 'PC teste', is_simulated: false }]);
    if (path.endsWith('/video-quality')) return reply({ console_id: 'console', platform_code: 'PS5', mode: 'configured', active_session: false, agent_reachable: true, network_route: 'internet_psn', configured: { console_request: { resolution: '720p', fps: 30, bitrate_kbps: 6000, codec: 'h264' }, player_webrtc: {} }, effective: null, alerts: [] });
    if (path.endsWith('/consoles')) return reply([record()]);
    if (path.endsWith('/ps5-cloud-options')) return reply({ online_id: 'Teste', options: [] });
    if (path.endsWith('/ps5-options')) {
      const selected = request.postDataJSON().account_id;
      expect(accounts.some(a => a.id === selected)).toBe(true);
      return reply({ options: [
        { name: 'Sala', platform: 'PS5', remoteplay_enabled: true, option_id: `opaque-${selected}` },
        { name: 'Quarto', platform: 'PS5', remoteplay_enabled: false, option_id: null, reason: 'Uso Remoto desabilitado.' },
      ] });
    }
    if (path.endsWith('/connection-settings')) {
      if (request.method() === 'PUT') { saved.push(request.postDataJSON()); return reply({ pending: true }); }
      return reply({ current: connection, pending: submitted ? record().pending.connection : null });
    }
    if (path.endsWith('/connection') && request.method() === 'PUT') {
      const body = request.postDataJSON();
      if (owner) account = body.psn_account_id; else { account = body.psn_account_id; saved.push(body); }
      return reply(record());
    }
    if (path.startsWith('/api/owner/') && path.endsWith('/games')) return reply({ games: [], assignments: [], drafts: [] });
    if (path.endsWith('/hours')) return reply({ hours: [], pending: null });
    if (path.endsWith('/review')) return reply({ status: submitted ? 'submitted' : 'draft', missing: [], pending: {}, tests: [], pending_windows: [], setup: { connection: true, psn: true, games: false } });
    if (path.endsWith('/console') && request.method() === 'PATCH') { platform = request.postDataJSON().platform_code ?? platform; return reply(record()); }
    if (path.endsWith('/console')) return reply(record());
    return reply([]);
  });
  await payoutReady(page);
  await page.goto(owner ? '/proprietario#cadastro' : '/admin/consoles');
  if (owner) await continueOwnerRegistration(page);
  else {
    await page.getByRole('button', { name: /^Ações de / }).first().click();
    await page.getByRole('menuitem', { name: 'Editar', exact: true }).click();
  }

  if (owner) await page.getByRole('navigation', { name: 'Etapas do cadastro' }).getByRole('button', { name: 'Conexão e transmissão' }).click();
  else await page.getByRole('button', { name: /Método de conexão e transmissão/ }).first().click();
  return saved;
}

test('proprietário preserva rota LAN anterior ao salvar sem convertê-la', async ({ page }) => {
  const saved = await setup(page, true);
  await expect(page.getByText('A rota anterior está preservada.', { exact: false })).toBeVisible();
  await page.getByRole('button', { name: 'Salvar e continuar', exact: true }).click();
  await expect.poll(() => saved.length).toBe(1);
  expect(saved[0]).toMatchObject({ network_route: 'lan', internal_host: '192.0.2.1' });
});

test('proprietário preserva rota antiga incompatível até conversão explícita', async ({ page }) => {
  const saved = await setup(page, true, true, false, true);
  await expect(page.getByText('Esta configuração antiga continua preservada.', { exact: false })).toBeVisible();
  await expect(page.getByRole('button', { name: 'Salvar e continuar', exact: true })).toBeDisabled();
  expect(saved).toHaveLength(0);
  await page.getByRole('button', { name: 'Usar Outra rede (PSN)' }).click();
  await expect(page.getByLabel('Rota de rede', { exact: false })).toHaveValue('Outra rede (PSN)');
  await page.getByRole('button', { name: 'Consultar consoles PS5' }).click();
  await page.getByLabel('Console PS5 da conta').selectOption('opaque-a');
  await page.getByRole('button', { name: 'Salvar e continuar', exact: true }).click();
  await expect.poll(() => saved.length).toBe(1);
  expect(saved[0]).toMatchObject({ method: 'remote_play_native', network_route: 'internet_psn', ps5_option_id: 'opaque-a' });
});

test('proprietário preserva Chiaki em PSN até conversão explícita', async ({ page }) => {
  const saved = await setup(page, true, true, false, false, true);
  await expect(page.getByText('Esta configuração antiga continua preservada.', { exact: false })).toBeVisible();
  await expect(page.getByRole('button', { name: 'Salvar e continuar', exact: true })).toBeDisabled();
  expect(saved).toHaveLength(0);
  await page.getByRole('button', { name: 'Usar Outra rede (PSN)' }).click();
  await expect(page.getByLabel('Rota de rede', { exact: false })).toHaveValue('Outra rede (PSN)');
  await page.getByRole('button', { name: 'Consultar consoles PS5' }).click();
  await page.getByLabel('Console PS5 da conta').selectOption('opaque-a');
  await page.getByRole('button', { name: 'Salvar e continuar', exact: true }).click();
  await expect.poll(() => saved.length).toBe(1);
  expect(saved[0]).toMatchObject({ method: 'remote_play_native', network_route: 'internet_psn', ps5_option_id: 'opaque-a' });
});

test('proprietário com PSN desativado recebe orientação disponível para rota antiga', async ({ page }) => {
  const saved = await setup(page, true, false);
  await expect(page.getByText('Esta configuração antiga continua preservada.', { exact: false })).toContainText('procure a equipe');
  await expect(page.getByText('Esta configuração antiga continua preservada.', { exact: false })).not.toContainText('escolha Outra rede');
  await expect(page.getByRole('button', { name: 'Salvar e continuar', exact: true })).toBeDisabled();
  expect(saved).toHaveLength(0);
});

test('carregamento das opções não exibe aviso de rota antiga prematuramente', async ({ page }) => {
  await page.addInitScript(() => {
    (window as Window & { earlyLegacyWarning?: boolean }).earlyLegacyWarning = false;
    const observer = new MutationObserver(() => {
      const text = document.body?.textContent || '';
      if (text.includes('Esta configuração antiga continua preservada.') || text.includes('Por enquanto o aluguel pela internet (PSN) funciona só com PS4.')) (window as Window & { earlyLegacyWarning?: boolean }).earlyLegacyWarning = true;
    });
    observer.observe(document, { subtree: true, childList: true, characterData: true });
  });
  await setup(page, true, true, false, false, false, 3000);
  await expect(page.getByRole('button', { name: 'Usar Outra rede (PSN)' })).toBeVisible();
  expect(await page.evaluate(() => (window as Window & { earlyLegacyWarning?: boolean }).earlyLegacyWarning)).toBe(false);
});

for (const owner of [false, true]) {
  test(`${owner ? 'proprietário' : 'admin'}: PS5 oferece LAN e PSN, seleção explícita e qualidade efetiva`, async ({ page }) => {
    const saved = await setup(page, owner);
    if (owner) await page.getByRole('button', { name: 'Usar Outra rede (PSN)' }).click();
    else await page.getByLabel('Rota de rede', { exact: false }).selectOption('internet_psn');
    if (!owner) await page.getByLabel('Conta PSN vinculada', { exact: false }).selectOption('a');
    const quality = page.getByRole('region', { name: 'Qualidade de vídeo do PS5' });
    if (owner) await expect(quality).toHaveCount(0);   // card 504: fora da tela do proprietário
    else {
      await expect(quality.getByText('720p · 30 fps', { exact: true })).toBeVisible();
      await expect(quality.getByText('H.264', { exact: true })).toBeVisible();
      await expect(quality.getByText('6.000 kbps', { exact: false })).toBeVisible();
    }
    await expect(page.getByLabel('Resolução', { exact: true })).toHaveCount(0);
    await page.getByRole('button', { name: 'Consultar consoles PS5' }).click();
    const device = page.getByLabel('Console PS5 da conta');
    await expect(device).toHaveValue('');
    await expect(device.locator('option').last()).toBeDisabled();
    const save = page.getByRole('button', { name: owner ? 'Salvar e continuar' : 'Salvar configuração', exact: true });
    if (owner) await expect(save).toBeDisabled();
    else {
      await expect(save).toBeEnabled();
      await expect(page.getByText(/Sem escolher o PS5, a configuração ficará incompleta/)).toBeVisible();
    }
    await device.selectOption('opaque-a');
    await save.click();
    await expect.poll(() => saved.length).toBe(1);
    expect(saved[0]).toMatchObject({ network_route: 'internet_psn', ps5_option_id: 'opaque-a', resolution: '720p', fps: 30, bitrate_kbps: 6000 });
    expect(saved[0]).not.toHaveProperty('psn_device_uid');
    if (owner) expect(saved[0]).not.toHaveProperty('agent_id');
  });

  test(`${owner ? 'proprietário' : 'admin'}: chave desligada conserva a tela anterior`, async ({ page }) => {
    await setup(page, owner, false);
    if (owner) await expect(page.getByText('Por enquanto o aluguel pela internet', { exact: false })).toBeVisible();
    else await expect(page.getByLabel('Rota de rede', { exact: false }).locator('option[value="internet_psn"]')).toBeDisabled();
    await expect(page.getByRole('button', { name: 'Consultar consoles PS5' })).toHaveCount(0);
  });

  test(`${owner ? 'proprietário' : 'admin'}: trocar conta ou rota invalida o dispositivo`, async ({ page }) => {
    await setup(page, owner);
    const tabs = page.getByRole('navigation', { name: 'Etapas do cadastro' });
    if (owner) await page.getByRole('button', { name: 'Usar Outra rede (PSN)' }).click();
    else await page.getByLabel('Rota de rede', { exact: false }).selectOption('internet_psn');
    if (!owner) await page.getByLabel('Conta PSN vinculada', { exact: false }).selectOption('a');
    await page.getByRole('button', { name: 'Consultar consoles PS5' }).click();
    await page.getByLabel('Console PS5 da conta').selectOption('opaque-a');
    const save = page.getByRole('button', { name: owner ? 'Salvar e continuar' : 'Salvar configuração', exact: true });
    await expect(save).toBeEnabled();
    const attempts: Record<string, unknown>[] = [];
    const connectionRoute = '**/api/admin/consoles/console/connection';
    if (!owner) await page.route(connectionRoute, route => {
      attempts.push(route.request().postDataJSON());
      return route.fulfill({ status: 409, json: { detail: 'Falha simulada ao salvar' } });
    });
    if (!owner) {
      await page.getByLabel('Rota de rede', { exact: false }).selectOption('lan');
      await page.getByLabel('Rota de rede', { exact: false }).selectOption('internet_psn');
      await expect(page.getByLabel('Console PS5 da conta')).toHaveCount(0);
      await expect(page.getByText(/Sem escolher o PS5, a configuração ficará incompleta/)).toBeVisible();
      await save.click();
      await expect.poll(() => attempts.length).toBe(1);
      expect(attempts[0]).not.toHaveProperty('ps5_option_id');
    } else {
      await expect(page.getByLabel('Rota de rede', { exact: false })).toBeDisabled();   // card 525: rota única, somente leitura
    }
    if (owner) {
      await tabs.getByRole('button', { name: 'Configurações de uso' }).click();
      const account = page.getByLabel('Conta PSN que o console vai usar');
      await account.selectOption('b');
      await expect(account).toHaveValue('b');
      await tabs.getByRole('button', { name: 'Conexão e transmissão' }).click();
    } else await page.getByLabel('Conta PSN vinculada', { exact: false }).selectOption('b');
    if (owner) await expect(save).toBeDisabled();
    else {
      await expect(page.getByLabel('Console PS5 da conta')).toHaveCount(0);
      await expect(page.getByText(/Sem escolher o PS5, a configuração ficará incompleta/)).toBeVisible();
      await save.click();
      await expect.poll(() => attempts.length).toBe(2);
      expect(attempts[1]).not.toHaveProperty('ps5_option_id');
      await page.unroute(connectionRoute);
    }
    await page.getByRole('button', { name: 'Consultar consoles PS5' }).click();
    await expect(page.getByLabel('Console PS5 da conta')).toHaveValue('');
    await page.getByLabel('Console PS5 da conta').selectOption('opaque-b');
    await expect(save).toBeEnabled();
  });

  test(owner ? 'proprietário: plataforma PS5 permanece somente leitura' : 'admin: mudar plataforma remove a seleção PS5', async ({ page }) => {
    const saved = await setup(page, owner);
    if (owner) await page.getByRole('button', { name: 'Usar Outra rede (PSN)' }).click();
    else await page.getByLabel('Rota de rede', { exact: false }).selectOption('internet_psn');
    if (!owner) await page.getByLabel('Conta PSN vinculada', { exact: false }).selectOption('a');
    await page.getByRole('button', { name: 'Consultar consoles PS5' }).click();
    await page.getByLabel('Console PS5 da conta').selectOption('opaque-a');
    if (owner) {
      const tabs = page.getByRole('navigation', { name: 'Etapas do cadastro' });
      await tabs.getByRole('button', { name: 'Dados do console' }).click();
      const platform = page.getByLabel('Plataforma', { exact: true });
      await expect(platform).toHaveValue('PlayStation 5 (PS5)');
      await expect(platform).toHaveAttribute('readonly', '');
      await expect(platform).toHaveAttribute('aria-readonly', 'true');
      expect(saved).toHaveLength(0);
      return;
    } else {
      await page.getByRole('navigation', { name: 'Etapas do cadastro' }).getByRole('button', { name: 'Dados do console' }).click();
      await page.getByLabel('Tipo de console', { exact: false }).selectOption('PS4');
      await page.getByRole('button', { name: 'Salvar alterações', exact: true }).click();
      await page.getByRole('button', { name: /Método de conexão e transmissão/ }).first().click();
      await page.getByLabel('Rota de rede', { exact: false }).selectOption('internet_psn');
    }
    await expect(page.getByRole('button', { name: 'Consultar consoles PS5' })).toHaveCount(0);
    await expect(page.getByLabel('Resolução', { exact: true })).toBeVisible();
    await page.getByRole('button', { name: owner ? 'Salvar e continuar' : 'Salvar configuração', exact: true }).click();
    await expect.poll(() => saved.length).toBe(1);
    expect(saved[0]).not.toHaveProperty('ps5_option_id');
  });
}

test('proprietário: rascunho retoma sem seleção vencida e conta vem antes do dispositivo', async ({ page }) => {
  await page.addInitScript(() => localStorage.setItem('lp-owner-registration:owner', JSON.stringify({
    console: { version: 2, step: 1, furthest: 2, fields: { connection: { network_route: 'internet_psn', ps5_option_id: 'expired' } } },
  })));
  await setup(page, true);
  const tabs = page.getByRole('navigation', { name: 'Etapas do cadastro' });
  const titles = await tabs.getByRole('button').allTextContents();
  expect(titles.findIndex(t => t.includes('Configurações de uso'))).toBeLessThan(titles.findIndex(t => t.includes('Conexão e transmissão')));
  await expect(page.getByRole('button', { name: 'Salvar e continuar', exact: true })).toBeDisabled();
  await page.getByRole('button', { name: 'Consultar consoles PS5' }).click();
  await expect(page.getByLabel('Console PS5 da conta')).toHaveValue('');
});

test('proprietário: proposta submetida permanece bloqueada para edição', async ({ page }) => {
  await setup(page, true, true, true);
  await expect(page.getByText('Alteração de conexão em análise pela equipe.', { exact: false })).toBeVisible();
  await expect(page.getByLabel('Rota de rede', { exact: false })).toBeDisabled();
  await expect(page.getByRole('button', { name: 'Salvar e continuar', exact: true })).toBeDisabled();
});

test('proprietário: salva e retoma rascunho sem persistir a opção PS5', async ({ page }) => {
  await setup(page, true);
  await page.getByRole('button', { name: 'Usar Outra rede (PSN)' }).click();
  await page.getByRole('button', { name: 'Consultar consoles PS5' }).click();
  await page.getByLabel('Console PS5 da conta').selectOption('opaque-a');
  await page.getByRole('button', { name: 'Salvar rascunho', exact: true }).click();
  const draft = await page.evaluate(() => JSON.parse(localStorage.getItem('lp-owner-registration:owner')!));
  expect(draft.console.accountFirst).toBe(true);
  expect(draft.console.fields.connection.network_route).toBe('internet_psn');
  expect(JSON.stringify(draft)).not.toContain('opaque-a');
  await page.reload();
  await continueOwnerRegistration(page);
  await expect(page.getByLabel('Rota de rede', { exact: false })).toHaveValue('Outra rede (PSN)');
  await expect(page.getByRole('button', { name: 'Salvar e continuar', exact: true })).toBeDisabled();
  await page.getByRole('button', { name: 'Consultar consoles PS5' }).click();
  await expect(page.getByLabel('Console PS5 da conta')).toHaveValue('');
});

test('admin: consulta vazia, nomes duplicados e erro não escolhem um dispositivo', async ({ page }) => {
  const saved = await setup(page, false);
  await page.getByLabel('Rota de rede', { exact: false }).selectOption('internet_psn');
  await page.getByLabel('Conta PSN vinculada', { exact: false }).selectOption('a');
  await page.getByRole('button', { name: 'Consultar consoles PS5' }).click();
  await page.getByLabel('Console PS5 da conta').selectOption('opaque-a');
  let mode = 'empty';
  await page.route('**/api/admin/consoles/console/ps5-options', route => mode === 'error'
    ? route.fulfill({ status: 502, json: { detail: 'Falha simulada' } })
    : route.fulfill({ json: { options: mode === 'empty' ? [] : ['one', 'two'].map(id => ({ name: 'Sala', platform: 'PS5', remoteplay_enabled: true, option_id: id })) } }));
  const consult = page.getByRole('button', { name: 'Consultar consoles PS5' });
  await consult.click();
  await expect(page.getByText('Nenhum console PS5 disponível nesta conta.')).toBeVisible();
  mode = 'duplicate';
  await consult.click();
  const choices = page.getByLabel('Console PS5 da conta').locator('option');
  await expect(choices.nth(1)).toBeDisabled();
  await expect(choices.nth(2)).toBeDisabled();
  mode = 'error';
  await consult.click();
  await expect(page.getByText('Falha simulada', { exact: false })).toBeVisible();
  await expect(page.getByLabel('Console PS5 da conta')).toHaveCount(0);
  await expect(page.getByText(/Sem escolher o PS5, a configuração ficará incompleta/)).toBeVisible();
  await page.getByRole('button', { name: 'Salvar configuração', exact: true }).click();
  await expect.poll(() => saved.length).toBe(1);
  expect(saved[0]).not.toHaveProperty('ps5_option_id');
});

test('admin: seleção expirada pelo servidor exige escolher novamente', async ({ page }) => {
  await setup(page, false);
  await page.getByLabel('Rota de rede', { exact: false }).selectOption('internet_psn');
  await page.getByLabel('Conta PSN vinculada', { exact: false }).selectOption('a');
  await page.getByRole('button', { name: 'Consultar consoles PS5' }).click();
  await page.getByLabel('Console PS5 da conta').selectOption('opaque-a');
  await page.route('**/api/admin/consoles/console/connection', route => route.fulfill({ status: 409,
    json: { code: 'ps5_option_invalid', detail: 'Consulte os consoles novamente.' } }));
  const save = page.getByRole('button', { name: 'Salvar configuração', exact: true });
  await save.click();
  await expect(page.getByText('Consulte os consoles novamente.', { exact: false })).toBeVisible();
  await expect(page.getByLabel('Console PS5 da conta')).toHaveValue('');
  await expect(page.getByText(/Sem escolher o PS5, a configuração ficará incompleta/)).toBeVisible();
});

test('card 417 admin avisa e permite salvar sem PS5 quando não há reserva paga', async ({ page }) => {
  const saved = await setup(page, false);
  await page.getByLabel('Rota de rede', { exact: false }).selectOption('internet_psn');
  await page.getByLabel('Conta PSN vinculada', { exact: false }).selectOption('a');
  await expect(page.getByText(/Sem escolher o PS5, a configuração ficará incompleta/)).toBeVisible();
  const save = page.getByRole('button', { name: 'Salvar configuração', exact: true });
  await expect(save).toBeEnabled();
  await save.click();
  await expect.poll(() => saved.length).toBe(1);
  expect(saved[0]).not.toHaveProperty('ps5_option_id');
});

test('card 417 admin apresenta bloqueio do backend para reserva paga', async ({ page }) => {
  await setup(page, false);
  await page.getByLabel('Rota de rede', { exact: false }).selectOption('internet_psn');
  await page.getByLabel('Conta PSN vinculada', { exact: false }).selectOption('a');
  await page.route('**/api/admin/consoles/console/connection', route => route.fulfill({ status: 409,
    json: { code: 'ps5_selection_required_paid_reservation', detail: 'Há reserva paga futura neste console. Escolha o PS5 antes de alterar a conta PSN, o agente ou a rota.' } }));
  await page.getByRole('button', { name: 'Salvar configuração', exact: true }).click();
  await expect(page.getByText('Há reserva paga futura neste console. Escolha o PS5 antes de alterar a conta PSN, o agente ou a rota.')).toBeVisible();
});
