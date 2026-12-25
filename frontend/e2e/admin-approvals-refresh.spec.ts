import { expect, test } from '@playwright/test';

const adminUser = {
  id: 'admin',
  username: 'admin',
  roles: ['superadmin'],
  mfa_enabled: true,
  mfa_verified: true,
};

function makeGameChange(id: string, title: string) {
  return {
    game_id: `game-${id}`,
    revision_id: `rev-${id}`,
    title,
    console_name: `Console ${id}`,
    submitted_at: '2026-12-01T10:00:00-03:00',
    before: { short_description: 'Antes' },
    after: { short_description: 'Depois' },
  };
}

test('card lista 2 alterações pendentes simuladas e não exibe botão Atualizar alterações', async ({ page }) => {
  const changes = [makeGameChange('1', 'Jogo Um'), makeGameChange('2', 'Jogo Dois')];

  await page.route('**/api/**', (route) => {
    const path = new URL(route.request().url()).pathname;
    if (path === '/api/me/session') return route.fulfill({ json: { authenticated: true, user: adminUser } });
    if (path === '/api/admin/owner-reviews/agent-pending') return route.fulfill({ json: { consoles: [], released_agents: 0 } });
    if (path === '/api/admin/owner-reviews/game-changes') return route.fulfill({ json: changes });
    return route.fulfill({ json: [] });
  });

  await page.goto('/admin/aprovacoes');
  const card = page.locator('section.card', { has: page.getByRole('heading', { name: 'Alterações de jogos para conferir' }) });

  await expect(card.getByText('Jogo Um')).toBeVisible();
  await expect(card.getByText('Jogo Dois')).toBeVisible();
  await expect(card.getByRole('button', { name: 'Atualizar alterações' })).toHaveCount(0);
});

test('card vazio exibe mensagem padrão sem botão Atualizar alterações', async ({ page }) => {
  await page.route('**/api/**', (route) => {
    const path = new URL(route.request().url()).pathname;
    if (path === '/api/me/session') return route.fulfill({ json: { authenticated: true, user: adminUser } });
    if (path === '/api/admin/owner-reviews/agent-pending') return route.fulfill({ json: { consoles: [], released_agents: 0 } });
    if (path === '/api/admin/owner-reviews/game-changes') return route.fulfill({ json: [] });
    return route.fulfill({ json: [] });
  });

  await page.goto('/admin/aprovacoes');
  const card = page.locator('section.card', { has: page.getByRole('heading', { name: 'Alterações de jogos para conferir' }) });

  await expect(card.getByText('Nenhuma alteração de jogo aguardando conferência.')).toBeVisible();
  await expect(card.getByRole('button', { name: 'Atualizar alterações' })).toHaveCount(0);
});

test('polling de 20s continua buscando a rota e atualiza a lista com a segunda resposta', async ({ page }) => {
  test.setTimeout(60_000);
  // Troca de fase por flag (não por contagem): o modo dev do React dispara o efeito duas vezes.
  let phase: 'empty' | 'changed' = 'empty';
  let requestsAfterChange = 0;

  await page.route('**/api/**', (route) => {
    const path = new URL(route.request().url()).pathname;
    if (path === '/api/me/session') return route.fulfill({ json: { authenticated: true, user: adminUser } });
    if (path === '/api/admin/owner-reviews/agent-pending') return route.fulfill({ json: { consoles: [], released_agents: 0 } });
    if (path === '/api/admin/owner-reviews/game-changes') {
      if (phase === 'empty') return route.fulfill({ json: [] });
      requestsAfterChange += 1;
      return route.fulfill({ json: [makeGameChange('1', 'Jogo Atualizado')] });
    }
    return route.fulfill({ json: [] });
  });

  await page.goto('/admin/aprovacoes');
  const card = page.locator('section.card', { has: page.getByRole('heading', { name: 'Alterações de jogos para conferir' }) });
  await expect(card.getByText('Nenhuma alteração de jogo aguardando conferência.')).toBeVisible();
  await expect(card.getByRole('button', { name: 'Atualizar alterações' })).toHaveCount(0);

  // Sem botão: só o polling de 20 s traz a nova resposta.
  phase = 'changed';
  await expect.poll(() => requestsAfterChange, { timeout: 35_000 }).toBeGreaterThan(0);
  await expect(card.getByText('Jogo Atualizado')).toBeVisible();
});
