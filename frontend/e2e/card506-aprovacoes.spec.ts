import { expect, test, type Page } from '@playwright/test';
import { installMockApi, makeUserSession } from './fixtures/mockApi';
import { assertNotProduction } from './helpers/env';

// Card 506, P2.7: decisões de Aprovações giram o botão clicado enquanto o servidor não responde. Tudo mockado.
test.beforeEach(() => assertNotProduction('card506-aprovacoes'));

const review = {
  id: 'c1', code: 'PS4-1', name: 'PS4 do proprietário', model: 'Slim', location: 'SP', description: '', is_published: false,
  platform_code: 'PS4', status: 'submitted', notes: '', submitted_at: '2026-12-22T10:00:00-03:00', approved_at: null, pending: {},
  owner_name: 'Dono Teste', owner_username: 'dono', owner_email: 'dono@example.test', psn_status: 'linked', psn_label: 'PSN',
  psn_online_id: 'dono_psn', agent_id: 'agent', agent_name: 'Agente', current_method: 'remote_play', current_route: 'internet_psn',
  current_resolution: '1080p', current_fps: 60, current_bitrate: 8000, validated_at: null, hours: [],
  windows: [{ id: 'w1', game_id: 'g1', title: 'Jogo Um', game_status: 'draft', starts_at: '2026-12-22T10:00:00-03:00', ends_at: '2026-12-29T10:00:00-03:00' }],
  min_minutes: 10, max_minutes: 60, rate_unit: 'hour', rate_cents: 1000, paused: false, cloud_binding: null,
};
const change = { game_id: 'g1', revision_id: 'r1', title: 'EA FC', console_name: 'PS4 do proprietário',
  submitted_at: '2026-12-22T10:00:00-03:00', before: { description: 'a' }, after: { description: 'b' } };
const game = { id: 'g1', title: 'Jogo Um', slug: 'jogo-um', status: 'draft', platform_codes: [], genres: [], description: '', short_description: '' };

async function open(page: Page, url: string, write: string) {
  let release = () => {};
  const answered = new Promise<void>((resolve) => { release = resolve; });
  await installMockApi(page, makeUserSession(['superadmin']), async ({ route, path }) => {
    if (route.request().method() !== 'GET' && path === write) {
      await answered;
      await route.fulfill({ json: {} });
      return true;
    }
    const data: Record<string, unknown> = {
      '/api/admin/owner-reviews': [review], '/api/admin/owner-reviews/game-changes': [change], '/api/admin/games/g1': game,
      '/api/admin/owner-reviews/agent-pending': { consoles: [], released_agents: 0 },
      '/api/admin/owner-reviews/c1/agent-capacity': [{ id: 'agent', name: 'Agente', max_simultaneous_consoles: 1, peak: 1, projected_peak: 2,
        suggestions: [], conflicts: [{ starts_at: '2026-12-23T10:00:00Z', ends_at: '2026-12-23T11:00:00Z', consoles: ['PS4'] }] }],
      '/api/admin/consoles': [{ id: 'c1', name: 'PS4 do proprietário', code: 'PS4-1', platform_code: 'PS4' }],
      '/api/admin/consoles/c1/profile': { version: 3, requirement_enabled: false, deadline: null, expired_at: null,
        profile: { id: 'p1', version: 3, display_name: 'Perfil', psn_online_id: 'online', state: 'proposto', is_current: true, warning_code: null, rejection_reason: null } },
    };
    if (!path.startsWith('/api/admin/')) return false;
    await route.fulfill({ json: data[path] ?? [] });
    return true;
  });
  await page.goto(url);
  return () => release();
}

async function spins(page: Page, name: string, label: string, release: () => void) {
  await page.getByRole('button', { name, exact: true }).click();
  const busy = page.locator('button[aria-busy="true"]');
  await expect(busy).toHaveCount(1);
  await expect(busy).toContainText(label);
  await expect(busy.locator('[data-spinner]')).toBeVisible();
  release();
  await expect(busy).toHaveCount(0);
}

const decision = async (page: Page) => { await page.getByRole('tab', { name: /Decisão/ }).click(); };

test('Devolver por falta de vaga', async ({ page }) => {
  const release = await open(page, '/admin/aprovacoes?console=c1', '/api/admin/owner-reviews/c1/await-capacity');
  await decision(page);
  await spins(page, 'Devolver por falta de vaga', 'Devolvendo…', release);
});

test('Recusar console com motivo', async ({ page }) => {
  const release = await open(page, '/admin/aprovacoes?console=c1', '/api/admin/owner-reviews/c1/reject');
  await decision(page);
  await page.getByRole('dialog').locator('textarea').fill('Ajuste os horários');
  await spins(page, 'Recusar com motivo', 'Recusando…', release);
});

for (const [name, label] of [['Aprovar alteração', 'Aprovando…'], ['Recusar com motivo', 'Recusando…']]) {
  test(`${name} de jogo`, async ({ page }) => {
    const release = await open(page, '/admin/aprovacoes?jogo=g1', '/api/admin/owner-reviews/game-changes/g1/decision');
    await page.getByRole('dialog').locator('textarea').fill('Motivo do teste');
    await spins(page, name, label, release);
  });
}

test('Publicar jogo', async ({ page }) => {
  const release = await open(page, '/admin/aprovacoes?console=c1', '/api/admin/games/g1');
  await page.getByRole('tab', { name: /Jogos/ }).click();
  await page.getByRole('button', { name: /Ver cadastro de Jogo Um/ }).click();
  await spins(page, 'Publicar jogo', 'Publicando…', release);
});

for (const [name, label] of [['Aprovar perfil para teste', 'Aprovando…'], ['Confirmar recusa', 'Recusando…']]) {
  test(`${name}`, async ({ page }) => {
    const release = await open(page, '/admin/aprovacoes', '/api/admin/consoles/c1/profile/review');
    await page.getByRole('button', { name: 'Recarregar fila de perfis' }).click();
    if (name === 'Confirmar recusa') {
      await page.getByRole('button', { name: 'Recusar perfil' }).click();
      await page.getByLabel(/Motivo da recusa/).fill('Nome diferente do console');
    } else await page.getByLabel(/Conferi na bancada/).check();
    await spins(page, name, label, release);
  });
}
