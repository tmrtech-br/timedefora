import { expect, test, type Locator, type Page } from '@playwright/test';
import { assertNotProduction } from './helpers/env';

// Card 506, pacote 8.5: remarcar, sugerir solução, transmissão, cadastro de jogo instalado e IA. Tudo mockado.
assertNotProduction('card506-ops');

const consoleRecord = {
  id: 'c-1', code: 'PS5-0001', name: 'PS5 0001', platform_code: 'PS5', status: 'online', is_published: true, model: '', serial_number: null,
  location: 'Livres', description: '', review_status: 'draft', pending: {},
  connection: { method: 'simulated', method_label: 'Simulado', connection_status: 'online', agent_id: null, psn_account_id: 'a', validated_at: '2026-01-01T00:00:00Z',
    video_validated_at: null, audio_validated_at: null, control_validated_at: null, heartbeat_validated_at: null, version: 1 },
  tests: [], last_health: null, current_assignment: null, current_assignments: [], active_session: null, pairing: null,
  hours: [], publication_games: { offered_count: 1, excluded_games: [] },
};

const reads: Record<string, unknown> = {
  '/maintenance': { state: 'off' },
  '/me/session': { authenticated: true, user: { id: 'u', email: 't@example.test', username: 'teste', full_name: 'Teste', email_verified: true,
    roles: ['superadmin'], admin_mfa_required: false, mfa_enabled: true, mfa_verified: true, permission_overrides: {} } },
  '/admin/reservations': [{ id: 'r-1', code: 'RES-1', username: 'jogador', console_name: 'PS5 0001', game_title: 'Jogo', status: 'confirmed',
    starts_at: '2030-01-01T10:00:00Z', ends_at: '2030-01-01T11:00:00Z', total_cents: 1000 }],
  '/admin/incidents/cloud': [{ id: 'ci-1', created_at: '2026-01-01T10:00:00Z', game_id: 'g-1', game_title: 'Jogo', reason: 'timeout', rule: '', outcome: 'failed' }],
  '/admin/incidents/ai-status': { enabled: false },
  '/admin/consoles': [consoleRecord],
  '/admin/consoles/c-1': consoleRecord,
  '/admin/games': [{ id: 'g-1', title: 'Jogo Existente', platform_codes: ['PS5'] }],
  '/admin/psn-accounts/a/games': { result: 'success', games: [], psn_account_id: 'a', captured_at: new Date().toISOString(),
    expires_at: new Date(Date.now() + 300_000).toISOString(), pending: [{ code: 'PPSA00001_00', reason: 'unknown', name: 'Jogo Novo' }] },
  '/admin/ai/config': { provider: 'openai', model: '', endpoint: '', system_prompt: '', enabled: false, retention_days: 5,
    daily_message_limit: 30, api_key_configured: false },
};

// Segura a escrita até o teste liberar, para observar o botão ocupado.
async function mock(page: Page) {
  const writes: string[] = [];
  let release = () => {};
  const held = new Promise<void>((resolve) => { release = resolve; });
  await page.route('**/api/**', async (route) => {
    const req = route.request();
    const p = new URL(req.url()).pathname.replace(/^\/api/, '');
    if (req.method() !== 'GET') {
      writes.push(`${req.method()} ${p}`);
      await held;
      return route.fulfill({ json: { ok: true } });
    }
    return route.fulfill({ json: reads[p] ?? [] });
  });
  return { writes, release };
}

async function expectBusy(page: Page, label: string) {
  const busy = page.locator('button[aria-busy="true"]');
  await expect(busy).toHaveCount(1);
  await expect(busy.getByText(label)).toBeAttached();
  await expect(busy.locator('[data-spinner]')).toBeVisible();
}

async function submit(page: Page, button: Locator, label: string, writes: string[], write: string) {
  // Clique duplo não pode gerar dois pedidos.
  await button.dblclick();
  await expectBusy(page, label);
  expect(writes).toEqual([write]);
}

test('remarcar reserva: botão gira enquanto envia', async ({ page }) => {
  const { writes, release } = await mock(page);
  await page.goto('/admin/reservas');
  await page.getByRole('button', { name: 'Ações da reserva RES-1' }).click();
  await page.getByRole('menuitem', { name: 'Remarcar' }).click();
  const dialog = page.getByRole('dialog', { name: 'Remarcar reserva' });
  await dialog.getByLabel('Novo horário').fill('2030-02-01T10:00');
  await dialog.getByLabel('Justificativa').fill('teste automatizado');
  await submit(page, dialog.getByRole('button', { name: /^(Remarcar|Remarcando)/ }), 'Remarcando…', writes, 'POST /admin/reservations/r-1/reschedule');
  release();
  await expect(dialog).toBeHidden();
});

test('sugerir solução: botão gira enquanto envia', async ({ page }) => {
  const { writes, release } = await mock(page);
  await page.goto('/admin/sessoes');
  await page.getByRole('button', { name: 'Sugerir solução' }).click();
  await page.getByLabel('Orientação para a equipe').fill('Reiniciar o console.');
  await submit(page, page.getByRole('button', { name: 'Enviar para aprovação' }).first(), 'Enviando…', writes, 'POST /admin/incidents/solutions');
  release();
  await expect(page.locator('button[aria-busy="true"]')).toHaveCount(0);
});

test('cadastrar transmissão: botão gira enquanto salva', async ({ page }) => {
  const { writes, release } = await mock(page);
  await page.goto('/admin/transmissoes');
  await page.getByRole('button', { name: 'Novo cadastro' }).click();
  await page.getByLabel('Nome do canal').fill('canal');
  await page.getByLabel('Console', { exact: true }).selectOption('c-1');
  await submit(page, page.getByRole('button', { name: /^(Cadastrar|Salvando)/ }), 'Salvando…', writes, 'POST /admin/channels');
  release();
  await expect(page.locator('button[aria-busy="true"]')).toHaveCount(0);
});

test('cadastrar jogo instalado: botão gira enquanto vincula', async ({ page }) => {
  const { writes, release } = await mock(page);
  await page.goto('/admin/consoles');
  await page.getByRole('button', { name: /^Ações de/ }).first().click();
  await page.getByRole('menuitem', { name: 'Editar', exact: true }).click();
  await page.getByRole('navigation', { name: 'Etapas do cadastro' }).getByRole('button', { name: /Vínculo de jogos/ }).click();
  await page.getByRole('button', { name: 'Cadastrar jogo' }).click();
  const dialog = page.getByRole('dialog', { name: 'Cadastrar jogo instalado' });
  await dialog.getByRole('combobox').first().selectOption('g-1');
  await submit(page, dialog.locator('button[type="submit"]'), 'Vinculando…', writes, 'POST /admin/psn-accounts/a/games/register');
  release();
  await expect(dialog).toBeHidden();
});

test('configuração da IA: botão gira enquanto salva', async ({ page }) => {
  const { writes, release } = await mock(page);
  await page.goto('/admin/ia');
  await submit(page, page.getByRole('button', { name: /^(Salvar configuração|Salvando)/ }), 'Salvando…', writes, 'PUT /admin/ai/config');
  release();
  await expect(page.locator('button[aria-busy="true"]')).toHaveCount(0);
});

test('remarcar com erro: o botão volta ao normal', async ({ page }) => {
  await mock(page);
  await page.route('**/api/admin/reservations/r-1/reschedule', (route) => route.fulfill({ status: 409, json: { error: { code: 'x', message: 'Horário indisponível' } } }));
  await page.goto('/admin/reservas');
  await page.getByRole('button', { name: 'Ações da reserva RES-1' }).click();
  await page.getByRole('menuitem', { name: 'Remarcar' }).click();
  const dialog = page.getByRole('dialog', { name: 'Remarcar reserva' });
  await dialog.getByLabel('Novo horário').fill('2030-02-01T10:00');
  await dialog.getByLabel('Justificativa').fill('teste automatizado');
  const button = dialog.getByRole('button', { name: /^(Remarcar|Remarcando)/ });
  await button.click();
  await expect(button).toBeEnabled();
  await expect(button).not.toHaveAttribute('aria-busy', 'true');
});

for (const width of [390, 820, 1440]) {
  test(`remarcar em ${width}px: botão ocupado cabe na janela`, async ({ page }) => {
    await page.setViewportSize({ width, height: 844 });
    const { writes, release } = await mock(page);
    await page.goto('/admin/reservas');
    await page.getByRole('button', { name: 'Ações da reserva RES-1' }).click();
    await page.getByRole('menuitem', { name: 'Remarcar' }).click();
    const dialog = page.getByRole('dialog', { name: 'Remarcar reserva' });
    await dialog.getByLabel('Novo horário').fill('2030-02-01T10:00');
    await dialog.getByLabel('Justificativa').fill('teste automatizado');
    await submit(page, dialog.getByRole('button', { name: /^(Remarcar|Remarcando)/ }), 'Remarcando…', writes, 'POST /admin/reservations/r-1/reschedule');
    expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBeLessThanOrEqual(0);
    release();
  });
}
