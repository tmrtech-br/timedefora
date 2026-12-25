import { expect, test, type Locator, type Page, type Route } from '@playwright/test';
import { installMockApi, makeUserSession } from './fixtures/mockApi';
import { CONSOLE, mock, open, tab } from './helpers/card504';
import { assertNotProduction } from './helpers/env';
import game from './fixtures/mel0142-143-game.json';

// Card 506, pacote extra: giro nos botões que só trocavam o texto ou só travavam. Tudo mockado.
test.beforeEach(() => assertNotProduction('card506-giro-botoes'));

/** Segura os pedidos que casam com `match` até `release()` e conta quantos saíram. */
function gate(json: unknown = {}) {
  let release = () => {};
  const answered = new Promise<void>((resolve) => { release = resolve; });
  const seen: string[] = [];
  const hold = async (route: Route) => {
    seen.push(route.request().url());
    await answered;
    await route.fulfill({ json });
  };
  return { hold, seen, release: () => release() };
}

const width = (button: Locator) => button.evaluate((el) => (el as HTMLElement).offsetWidth);

/** `polled`: a tela também consulta o endereço sozinha, então não dá para contar um pedido só. */
async function spins(page: Page, label: string, held: ReturnType<typeof gate>, click: () => Promise<unknown>, button?: Locator, polled = false) {
  // A fonte termina de assentar depois do primeiro desenho; medir antes disso dá largura diferente.
  if (button) { await page.evaluate(() => document.fonts.ready); await page.waitForTimeout(500); }
  const before = button ? await width(button) : 0;
  await click();
  const busy = page.locator('button[aria-busy="true"]', { hasText: label });
  await expect(busy).toHaveCount(1);
  await expect(busy.locator('[data-spinner]')).toBeVisible();
  await expect(busy).toBeDisabled();
  if (button) expect(await width(busy)).toBe(before);
  expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBeLessThanOrEqual(0);
  if (!polled) expect(held.seen).toHaveLength(1);
  held.release();
  await expect(busy).toHaveCount(0);
}

const ticket = { id: 't1', subject: 'Controle', category: 'sessao', status: 'open', updated_at: '2026-12-20T15:00:00Z',
  technical_context: {}, attachments: [], messages: [] };

async function support(page: Page, roles: string[], url: string, held: ReturnType<typeof gate>) {
  await installMockApi(page, makeUserSession(roles), async ({ route, path, method }) => {
    if (method !== 'GET' && path.startsWith('/api/support/') || path.endsWith('/ai-draft')) { await held.hold(route); return true; }
    if (path === '/api/support/tickets') { await route.fulfill({ json: [ticket] }); return true; }
    if (path === '/api/support/tickets/t1' || path === '/api/admin/support/tickets/t1') { await route.fulfill({ json: ticket }); return true; }
    return false;
  });
  await page.goto(url);
}

for (const size of [390, 820, 1440]) test.describe(`${size}px`, () => {
  test.use({ viewport: { width: size, height: 900 } });

  test('suporte: remover da lista', async ({ page }) => {
    const held = gate();
    await support(page, ['client'], '/suporte', held);
    await page.getByRole('button', { name: 'Remover chamado: Controle' }).click();
    const button = page.getByRole('dialog').getByRole('button', { name: 'Remover da lista' });
    await spins(page, 'Removendo…', held, () => button.click(), button);
  });

  test('chamado: sugerir resposta', async ({ page }) => {
    const held = gate({ content: 'Rascunho' });
    await support(page, ['superadmin'], '/admin/suporte/t1', held);
    const button = page.getByRole('button', { name: 'Sugerir resposta (IA)' });
    await spins(page, 'Gerando rascunho…', held, () => button.click(), button);
  });

  for (const action of ['trocar', 'remover'] as const) test(`perfil: ${action} foto`, async ({ page }) => {
    const held = gate();
    await installMockApi(page, makeUserSession(['client'], { avatar_url: '/favicon.ico' }), async ({ route, path, method }) => {
      if (method !== 'GET' && path.includes('avatar')) { await held.hold(route); return true; }
      if (path === '/api/me/stats') { await route.fulfill({ json: { minutes_played: 0, sessions: 0, total_spent_cents: 0, favorites: 0, top_games: [] } }); return true; }
      return false;
    });
    await page.goto('/perfil');
    const button = page.getByRole('button', { name: action === 'trocar' ? 'Trocar foto' : 'Remover foto' });
    await expect(button).toBeVisible();
    await spins(page, action === 'trocar' ? 'Enviando…' : 'Removendo…', held, () => action === 'remover' ? button.click()
      : page.locator('input[type=file]').setInputFiles({ name: 'a.png', mimeType: 'image/png',
        buffer: Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhWpA4QAAAABJRU5ErkJggg==', 'base64') }), button);
  });

  test('jogo: reservar', async ({ page }) => {
    const held = gate({ id: 'r1' });
    await installMockApi(page, makeUserSession(['client'], { adult_confirmed: true }), async ({ route, path }) => {
      if (path === '/api/reservations') { await held.hold(route); return true; }
      if (path === `/api/catalog/games/${game.slug}/quote`) { await route.fulfill({ json: { available: true, price_cents: 1500,
        starts_at: '2099-01-01T15:30:00Z', ends_at: '2099-01-01T16:00:00Z', console_name: 'PS5-QA', timezone: 'America/Fortaleza' } }); return true; }
      if (path === `/api/catalog/games/${game.slug}`) { await route.fulfill({ json: { ...game, cancellation_accepted: true } }); return true; }
      return false;
    });
    await page.goto(`/jogos/${game.slug}`);
    await page.getByRole('radio', { name: /Informar minutos/ }).check();
    await page.getByRole('spinbutton', { name: /Quantidade de minutos/ }).fill('30');
    const button = page.getByRole('button', { name: 'Reservar e ir para o pagamento' });
    await expect(button).toBeEnabled();
    await spins(page, 'Reservando…', held, () => button.click(), button);
  });

  test('reserva: pedir cancelamento', async ({ page }) => {
    const held = gate({ message: 'Pedido registrado.' });
    const starts = Date.now() + 86_400_000;
    await installMockApi(page, makeUserSession(), async ({ route, path }) => {
      if (path === '/api/reservations/r1/cancel') { await held.hold(route); return true; }
      if (path === '/api/reservations/r1/waiting-room') { await route.fulfill({ json: { id: 'r1', code: 'ABC', status: 'confirmed', console_name: 'PS5',
        game: { title: 'Jogo', slug: 'jogo' }, starts_at: new Date(starts).toISOString(), ends_at: new Date(starts + 1_800_000).toISOString(),
        duration_minutes: 30, total_cents: 1000, discount_cents: 0, minutes: 30, mode: 'scheduled', public_queue: [], session: null,
        server_time: new Date().toISOString(), seconds_to_start: 86400, cancellation_request: null, can_request_cancellation: true } }); return true; }
      return false;
    });
    await page.goto('/sessoes/r1');
    await page.getByRole('button', { name: 'Entendi' }).click();
    await page.getByText('Cancelar reserva ou pedir arrependimento (CDC)').click();
    await page.getByLabel(/Motivo do cancelamento/).fill('Imprevisto');
    const button = page.getByRole('button', { name: 'Solicitar cancelamento' });
    await spins(page, 'Enviando…', held, async () => {
      await button.click();
      await page.getByRole('dialog').getByRole('button', { name: 'Solicitar cancelamento' }).click();
    });
  });

  test('proprietário: atualizar status', async ({ page }) => {
    await mock(page, { draftStep: 7, review: { status: 'approved', approved_at: '2026-12-01T00:00:00Z', tests_validated: false, pending_windows: [] } });
    await open(page);
    const button = page.getByRole('button', { name: 'Atualizar status' });
    await expect(button).toBeVisible();
    const held = gate(null);
    await page.route(`**/api/owner/consoles/${CONSOLE}/diagnostics`, held.hold);
    await spins(page, 'Atualizando…', held, () => button.click(), button, true);
  });

  test('proprietário: consultar consoles PS5', async ({ page }) => {
    await mock(page, { draftStep: 2, setup: { psn: true } });
    const held = gate({ options: [] });
    await page.route(`**/api/owner/consoles/${CONSOLE}/ps5-options`, held.hold);
    await page.route(`**/api/owner/consoles/${CONSOLE}/ps5-cloud-options`, (route) => route.fulfill({ json: { online_id: 'Online', options: [] } }));
    await open(page);
    const button = page.getByRole('button', { name: 'Consultar consoles PS5' });
    await expect(button).toBeEnabled();
    await spins(page, 'Consultando consoles…', held, () => button.click(), button);
  });

  test('admin: revisar período', async ({ page }) => {
    const held = gate({ state: 'off' });
    await installMockApi(page, makeUserSession(['superadmin']), async ({ route, path, method }) => {
      if (path === '/api/admin/maintenance' && method !== 'GET') { await held.hold(route); return true; }
      if (path === '/api/admin/maintenance' || path === '/api/maintenance') { await route.fulfill({ json: { state: 'scheduled', starts_at: '2099-01-01T10:00:00Z', ends_at: '2099-01-01T12:00:00Z' } }); return true; }
      if (path === '/api/admin/db/connections') { await route.fulfill({ status: 500, json: { detail: 'Indisponível' } }); return true; }
      return false;
    });
    await page.goto('/admin/sistema');
    // "Alterar término" já abre com o período preenchido.
    await page.getByRole('button', { name: 'Alterar término' }).click();
    await spins(page, 'Salvando…', held, async () => {
      await page.getByRole('button', { name: 'Revisar período' }).click();
      await page.getByRole('button', { name: 'Confirmar', exact: true }).click();
    });
  });

  test('admin: inspecionar entradas órfãs', async ({ page }) => {
    const held = gate({ agent_online: true, agent_supports_cloud_v1: true, legacy_in_use: [], orphans: [] });
    await installMockApi(page, makeUserSession(['superadmin']), async ({ route, path }) => {
      if (path === '/api/admin/agents/a1/cloud-orphans') { await held.hold(route); return true; }
      if (path === '/api/admin/agents') { await route.fulfill({ json: [{ id: 'a1', name: 'Agente 01', host_name: 'h', endpoint_url: 'https://a.example.test',
        status: 'online', is_simulated: false, max_simultaneous_consoles: 4, occupancy: { capacity: 4, peak: 0, consoles: [], intervals: [] } }] }); return true; }
      return false;
    });
    await page.goto('/admin/agentes');
    await page.getByRole('button', { name: 'Ações de Agente 01' }).click();
    await page.getByRole('menuitem', { name: 'Gerenciar agente' }).click();
    await page.getByRole('dialog').locator('summary', { hasText: 'Entradas Cloud órfãs' }).click();
    const button = page.getByRole('button', { name: 'Inspecionar entradas órfãs' });
    await spins(page, 'Inspecionando…', held, () => button.click(), button);
  });
});
