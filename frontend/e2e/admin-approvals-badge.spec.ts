import { expect, test } from '@playwright/test';

const adminUser = {
  id: 'admin',
  username: 'admin',
  roles: ['superadmin'],
  mfa_enabled: true,
  mfa_verified: true,
};

function makeReview(id: string, status: 'submitted' | 'changes_pending' = 'submitted') {
  return {
    id,
    code: `PS4-${id}`,
    name: `Console ${id}`,
    model: 'Slim',
    location: 'SP',
    description: '',
    is_published: false,
    platform_code: 'PS4',
    status,
    notes: '',
    submitted_at: '2026-12-01T10:00:00-03:00',
    approved_at: null,
    pending: {},
    owner_name: 'Dono Teste',
    psn_status: 'linked',
    current_method: 'remote_play',
    current_route: 'internet_psn',
    current_resolution: '1080p',
    current_fps: 60,
    current_bitrate: 8000,
    validated_at: null,
    hours: [],
    agent_id: 'agent',
    agent_name: 'Agente',
    owner_username: 'dono',
    owner_email: 'dono@example.com',
    psn_label: 'PSN',
    psn_online_id: 'dono_psn',
    min_minutes: 10,
    max_minutes: 60,
    rate_unit: 'hour',
    rate_cents: 1000,
    windows: [
      {
        id: `w-${id}`,
        game_id: 'game',
        status: 'pending_review',
        starts_at: '2026-12-01T08:00:00-03:00',
        ends_at: '2026-12-01T22:00:00-03:00',
        title: 'Jogo Teste',
        game_status: 'published',
        slug: 'jogo-teste',
        cover_url: null,
        banner_url: null,
        short_description: '',
        age_rating: null,
        min_minutes: 10,
        max_minutes: 60,
      },
    ],
  };
}

test('selo conta apenas cadastros submitted, aparece no grupo fechado e no item, e mantém rótulo acessível', async ({ page }) => {
  await page.route('**/api/**', (route) => {
    const path = new URL(route.request().url()).pathname;
    if (path === '/api/admin/owner-reviews/agent-pending') return route.fulfill({ json: { consoles: [], released_agents: 0 } });
    if (path === '/api/me/session') return route.fulfill({ json: { authenticated: true, user: adminUser } });
    if (path === '/api/admin/owner-reviews') {
      return route.fulfill({
        json: [
          makeReview('1', 'submitted'),
          makeReview('2', 'submitted'),
          makeReview('3', 'changes_pending'),
        ],
      });
    }
    if (path === '/api/admin/owner-reviews/detections') {
      return route.fulfill({
        json: [{ id: 'det-1', code: 'PS4-99', name: 'Deteccao', owner_name: 'Dono', owner_username: 'dono', owner_email: 'dono@example.com', games: [] }],
      });
    }
    return route.fulfill({ json: [] });
  });

  await page.goto('/admin/jogos');
  const nav = page.getByRole('navigation', { name: 'Seções do painel' });
  const groupButton = nav.getByRole('button', { name: 'Consoles (2 consoles aguardando aprovação)' });
  await expect(groupButton).toBeVisible();
  await expect(groupButton).toContainText('2');

  await groupButton.click();
  await expect(nav.getByRole('button', { name: /Consoles/ })).not.toContainText('2');
  const approvalsLink = nav.getByRole('link', { name: 'Aprovação de consoles (2 consoles aguardando aprovação)' });
  await expect(approvalsLink).toBeVisible();
  await expect(approvalsLink).toContainText('2');
});

test('selo exibe 99+ acima de 99 e preserva quantidade exata no rótulo acessível', async ({ page }) => {
  const many = Array.from({ length: 105 }, (_, i) => makeReview(String(i + 1), 'submitted'));
  await page.route('**/api/**', (route) => {
    const path = new URL(route.request().url()).pathname;
    if (path === '/api/admin/owner-reviews/agent-pending') return route.fulfill({ json: { consoles: [], released_agents: 0 } });
    if (path === '/api/me/session') return route.fulfill({ json: { authenticated: true, user: adminUser } });
    if (path === '/api/admin/owner-reviews') return route.fulfill({ json: many });
    return route.fulfill({ json: [] });
  });

  await page.goto('/admin/jogos');
  const nav = page.getByRole('navigation', { name: 'Seções do painel' });
  const groupButton = nav.getByRole('button', { name: 'Consoles (105 consoles aguardando aprovação)' });
  await expect(groupButton).toBeVisible();
  await expect(groupButton).toContainText('99+');
});

test('selo some quando a fila está vazia ou ocorre erro, mantendo o menu funcional', async ({ page }) => {
  let fail = false;
  await page.route('**/api/**', (route) => {
    const path = new URL(route.request().url()).pathname;
    if (path === '/api/admin/owner-reviews/agent-pending') return route.fulfill({ json: { consoles: [], released_agents: 0 } });
    if (path === '/api/me/session') return route.fulfill({ json: { authenticated: true, user: adminUser } });
    if (path === '/api/admin/owner-reviews') {
      if (fail) return route.fulfill({ status: 500, json: { detail: 'Erro interno' } });
      return route.fulfill({ json: [makeReview('1', 'changes_pending')] });
    }
    return route.fulfill({ json: [] });
  });

  await page.goto('/admin/jogos');
  const nav = page.getByRole('navigation', { name: 'Seções do painel' });
  const groupButton = nav.getByRole('button', { name: 'Consoles', exact: true });
  await expect(groupButton).toBeVisible();
  await groupButton.click();
  await expect(nav.getByRole('link', { name: 'Aprovação de consoles', exact: true })).toBeVisible();

  fail = true;
  await page.goto('/admin/consoles');
  await expect(nav.getByRole('button', { name: 'Consoles', exact: true })).toBeVisible();
  await nav.getByRole('button', { name: 'Consoles', exact: true }).click();
  await nav.getByRole('link', { name: 'Aprovação de consoles', exact: true }).click();
  await expect(page).toHaveURL(/\/admin\/aprovacoes$/);
});

test('selo atualiza sem recarregar ao recusar cadastro, evita requisições duplicadas e atualiza no polling', async ({ page }) => {
  let reviews = [makeReview('1', 'submitted')];
  let reviewRequests = 0;

  await page.clock.install();
  await page.route('**/api/**', (route) => {
    const request = route.request();
    const path = new URL(request.url()).pathname;
    if (path === '/api/admin/owner-reviews/agent-pending') return route.fulfill({ json: { consoles: [], released_agents: 0 } });
    if (path === '/api/me/session') return route.fulfill({ json: { authenticated: true, user: adminUser } });
    if (path === '/api/admin/agents') return route.fulfill({ json: [{ id: 'agent', name: 'Agente' }] });
    if (path === '/api/admin/owner-reviews') {
      reviewRequests += 1;
      return route.fulfill({ json: reviews });
    }
    if (path === '/api/admin/owner-reviews/1/reject' && request.method() === 'POST') {
      reviews = [];
      return route.fulfill({ json: { ok: true, status: 'rejected' } });
    }
    return route.fulfill({ json: [] });
  });

  await page.goto('/admin/aprovacoes');
  const nav = page.getByRole('navigation', { name: 'Seções do painel' });
  await expect(nav.getByRole('link', { name: 'Aprovação de consoles (1 console aguardando aprovação)' })).toBeVisible();
  expect(reviewRequests).toBeGreaterThanOrEqual(1);
  expect(reviewRequests).toBeLessThanOrEqual(2);
  const requestsAfterLoad = reviewRequests;

  await page.getByRole('button', { name: 'Ações de Console 1' }).click();
    await page.getByRole('menuitem', { name: 'Ver cadastro' }).click();
  await page.getByRole('tab', { name: 'Decisão' }).click();
  await page.getByLabel('Motivo da recusa / observações').fill('Ajustar horário de funcionamento.');
  await page.getByRole('button', { name: 'Recusar com motivo' }).click();

  await expect(nav.getByRole('link', { name: 'Aprovação de consoles', exact: true })).toBeVisible();
  expect(reviewRequests).toBe(requestsAfterLoad + 1);

  reviews = [makeReview('2', 'submitted'), makeReview('3', 'submitted')];
  await page.clock.fastForward(21000);
  await expect(nav.getByRole('link', { name: 'Aprovação de consoles (2 consoles aguardando aprovação)' })).toBeVisible();
  expect(reviewRequests).toBe(requestsAfterLoad + 2);
});

test('selo fica visível com menu principal recolhido e no menu do celular', async ({ page }) => {
  await page.route('**/api/**', (route) => {
    const path = new URL(route.request().url()).pathname;
    if (path === '/api/admin/owner-reviews/agent-pending') return route.fulfill({ json: { consoles: [], released_agents: 0 } });
    if (path === '/api/me/session') return route.fulfill({ json: { authenticated: true, user: adminUser } });
    if (path === '/api/admin/owner-reviews') return route.fulfill({ json: [makeReview('1', 'submitted')] });
    return route.fulfill({ json: [] });
  });

  await page.goto('/admin/jogos');
  // MEL-0087 (6209f8f8) removeu o botão "Recolher menu lateral" do painel; só existe "Recolher menu principal".
  await expect(page.getByRole('button', { name: 'Recolher menu lateral' })).toHaveCount(0);
  await page.getByRole('button', { name: 'Recolher menu principal' }).click();

  const nav = page.getByRole('navigation', { name: 'Seções do painel' });
  const groupButton = nav.getByRole('button', { name: 'Consoles (1 console aguardando aprovação)' });
  await expect(groupButton).toBeVisible();
  await expect(groupButton).toContainText('1');

  await page.setViewportSize({ width: 390, height: 844 });
  await page.getByRole('button', { name: /Menu:/ }).click();
  await expect(groupButton).toBeVisible();
  await expect(groupButton).toContainText('1');
  await groupButton.click();
  const mobileLink = nav.getByRole('link', { name: 'Aprovação de consoles (1 console aguardando aprovação)' });
  await expect(mobileLink).toBeVisible();
  await expect(mobileLink).toContainText('1');
});

test('selo limpa contagem sincronizada ao trocar de conta sem sair de /admin/aprovacoes', async ({ page }) => {
  let currentUser: Record<string, unknown> = {
    ...adminUser,
    id: 'admin-1',
    username: 'admin1',
    roles: ['superadmin'],
    maintenance_access: true,
  };
  let maintenanceState: 'off' | 'active' = 'off';
  let reviews = [makeReview('1', 'submitted'), makeReview('2', 'submitted')];

  await page.clock.install();
  await page.route('**/api/**', (route) => {
    const path = new URL(route.request().url()).pathname;
    if (path === '/api/maintenance') return route.fulfill({ json: { state: maintenanceState } });
    if (path === '/api/admin/owner-reviews/agent-pending') return route.fulfill({ json: { consoles: [], released_agents: 0 } });
    if (path === '/api/me/session') return route.fulfill({ json: { authenticated: true, user: currentUser } });
    if (path === '/api/admin/agents') return route.fulfill({ json: [{ id: 'agent', name: 'Agente' }] });
    if (path === '/api/admin/owner-reviews') return route.fulfill({ json: reviews });
    return route.fulfill({ json: [] });
  });

  await page.goto('/admin/aprovacoes');
  const nav = page.getByRole('navigation', { name: 'Seções do painel' });
  await expect(nav.getByRole('link', { name: 'Aprovação de consoles (2 consoles aguardando aprovação)' })).toBeVisible();

  // Simula atualização de sessão in-place (ex.: retorno de manutenção) trocando de conta sem sair de /admin/aprovacoes.
  maintenanceState = 'active';
  await page.clock.fastForward(5100);
  await expect(page.getByText('Sistema em manutenção.')).toBeVisible();

  currentUser = {
    ...adminUser,
    id: 'admin-2',
    username: 'admin2',
    roles: ['admin'],
    maintenance_access: false,
  };
  reviews = [];
  maintenanceState = 'off';
  await page.clock.fastForward(5100);

  await expect(page.getByText('Papel: admin')).toBeVisible();
  await expect(nav.getByRole('link', { name: 'Aprovação de consoles', exact: true })).toBeVisible({ timeout: 3000 });
});

test('usuário sem acesso à aprovação de consoles não faz requisição para /admin/owner-reviews', async ({ page }) => {
  let reviewRequests = 0;
  await page.route('**/api/**', (route) => {
    const path = new URL(route.request().url()).pathname;
    if (path === '/api/admin/owner-reviews/agent-pending') return route.fulfill({ json: { consoles: [], released_agents: 0 } });
    if (path === '/api/me/session') {
      return route.fulfill({
        json: {
          authenticated: true,
          user: { id: 'op', username: 'operador', roles: ['operator'], mfa_enabled: true, mfa_verified: true },
        },
      });
    }
    if (path === '/api/admin/owner-reviews') {
      reviewRequests += 1;
      return route.fulfill({ json: [makeReview('1', 'submitted')] });
    }
    return route.fulfill({ json: [] });
  });

  await page.goto('/admin/jogos');
  const nav = page.getByRole('navigation', { name: 'Seções do painel' });
  await expect(nav.getByRole('link', { name: 'Jogos', exact: true })).toBeVisible();
  expect(reviewRequests).toBe(0);
});
