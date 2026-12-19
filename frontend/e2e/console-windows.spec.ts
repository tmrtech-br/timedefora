import { expect, test, type Page } from '@playwright/test';

const MOCK_CONSOLE = {
  id: 'c-1',
  code: 'PS5-01',
  name: 'PlayStation 5 #01',
  platform_code: 'PS5',
  status: 'online',
  is_published: true,
  model: 'CFI-1214A',
  serial_number: null,
  location: 'Rack A',
  description: '',
  connection: {
    method: 'simulated',
    method_label: 'Simulado',
    connection_status: 'online',
    agent_id: null,
    validated_at: '2026-01-01T00:00:00Z',
    video_validated_at: null,
    audio_validated_at: null,
    control_validated_at: null,
    heartbeat_validated_at: null,
    version: 1,
  },
  tests: [],
  last_health: null,
  current_assignment: null,
  current_assignments: [],
  active_session: null,
  pairing: null,
  hours: [],
};

const GAMES = [
  { id: 'g-1', title: 'Astro Bot', platform_codes: ['PS5'] },
  { id: 'g-2', title: 'Gran Turismo 7', platform_codes: ['PS5'] },
  { id: 'g-3', title: 'Spider-Man 2', platform_codes: ['PS5'] },
  { id: 'g-4', title: 'God of War Ragnarök', platform_codes: ['PS5'] },
];

async function setupRoutes(page: Page) {
  const assignments: { id: string; game_id: string; game_title: string; starts_at: string; ends_at: string }[] = [];

  await page.route('**/api/**', async (route) => {
    const req = route.request();
    const url = new URL(req.url());
    const path = url.pathname.replace(/^\/api/, '');

    if (path === '/me/session') {
      return route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          authenticated: true,
          user: {
            id: 'u-admin',
            email: 'admin@test.local',
            username: 'admin',
            full_name: 'Admin Teste',
            roles: ['admin'],
            admin_mfa_required: false,
            mfa_enabled: true,
            mfa_verified: true,
            permission_overrides: {},
          },
        }),
      });
    }

    if (path === '/admin/consoles') {
      return route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify([MOCK_CONSOLE]) });
    }
    if (path === `/admin/consoles/${MOCK_CONSOLE.id}`) {
      return route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(MOCK_CONSOLE) });
    }
    if (path === '/admin/games') {
      return route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(GAMES) });
    }
    if (path === '/admin/assignments' && req.method() === 'GET') {
      return route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(assignments) });
    }
    if (path === '/admin/assignments' && req.method() === 'POST') {
      if (assignments.length >= 3) {
        return route.fulfill({
          status: 409,
          contentType: 'application/json',
          body: JSON.stringify({
            detail: 'Vínculo recusado: este console já atingiu o limite de jogos neste período.',
            code: 'assignment_conflict',
          }),
        });
      }
      const body = req.postDataJSON() as { game_id: string; starts_at: string; ends_at: string };
      const game = GAMES.find((g) => g.id === body.game_id);
      const created = {
        id: `a-${assignments.length + 1}`,
        game_id: body.game_id,
        game_title: game?.title ?? body.game_id,
        starts_at: body.starts_at,
        ends_at: body.ends_at,
      };
      assignments.push(created);
      return route.fulfill({ status: 201, contentType: 'application/json', body: JSON.stringify(created) });
    }

    return route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify([]) });
  });
}

async function fillWindowForm(page: Page, gameId: string) {
  const panel = page.getByRole('tabpanel', { name: 'Vínculo de jogos' });
  await panel.getByLabel(/Jogo/).selectOption(gameId);
  await panel.getByRole('textbox', { name: 'Data inicial', exact: true }).fill('01/12/2026');
  await panel.getByLabel(/Hora inicial/).fill('10:00');
  await panel.getByRole('textbox', { name: 'Data final', exact: true }).fill('01/12/2026');
  await panel.getByLabel(/Hora final/).fill('12:00');
  await panel.getByRole('button', { name: 'Vincular jogo' }).click();
}

async function assertNoHorizontalOverflow(page: Page) {
  const overflow = await page.evaluate(() => ({
    scrollWidth: document.documentElement.scrollWidth,
    clientWidth: document.documentElement.clientWidth,
  }));
  expect(overflow.scrollWidth).toBeLessThanOrEqual(overflow.clientWidth);
}

test('vincula 3 jogos no mesmo período, mostra erro inline persistente na recusa e não gera rolagem lateral', async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 800 });
  await setupRoutes(page);

  await page.goto('/admin/consoles');
  await page.getByRole('button', { name: /^Ações de/ }).first().click(); await page.getByRole('menuitem', { name: 'Editar', exact: true }).click();
  await page.getByRole('button', { name: /Vínculo de jogos/ }).first().click();

  const panel = page.getByRole('tabpanel', { name: 'Vínculo de jogos' });
  await expect(panel).toBeVisible();

  for (const game of GAMES.slice(0, 3)) {
    await fillWindowForm(page, game.id);
    await expect(panel.getByRole('table').getByRole('cell', { name: `${game.title} · Aguardando detecção`, exact: true })).toBeVisible();
  }

  await expect(panel.getByText('3 vínculo(s)')).toBeVisible();
  for (const game of GAMES.slice(0, 3)) {
    await expect(panel.getByRole('table').getByRole('cell', { name: `${game.title} · Aguardando detecção`, exact: true })).toBeVisible();
  }

  // 4º vínculo recusado: erro inline junto ao botão "Vincular jogo", sem depender de toast flutuante
  await fillWindowForm(page, GAMES[3].id);

  const form = panel.locator('form');
  const errorMsg = 'Vínculo recusado: este console já atingiu o limite de jogos neste período.';
  const inlineError = form.getByRole('alert');
  await expect(inlineError).toBeVisible();
  await expect(inlineError).toContainText(errorMsg);
  await expect(page.locator('.toaster').getByText(errorMsg)).toHaveCount(0);

  // Erro permanece visível (não desaparece com timer)
  await page.waitForTimeout(1000);
  await expect(inlineError).toBeVisible();

  // Sem rolagem lateral em desktop e celular (320 a 430 px)
  await assertNoHorizontalOverflow(page);
  for (const width of [320, 430]) {
    await page.setViewportSize({ width, height: 740 });
    await expect(inlineError).toBeVisible();
    await assertNoHorizontalOverflow(page);
  }
});
