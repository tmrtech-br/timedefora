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

test('atualizar alterações exibe quantidade pendente no sucesso com 2 itens', async ({ page }) => {
  let changes: ReturnType<typeof makeGameChange>[] = [];

  await page.route('**/api/**', (route) => {
    const path = new URL(route.request().url()).pathname;
    if (path === '/api/me/session') return route.fulfill({ json: { authenticated: true, user: adminUser } });
    if (path === '/api/admin/owner-reviews/game-changes') return route.fulfill({ json: changes });
    return route.fulfill({ json: [] });
  });

  await page.goto('/admin/aprovacoes');
  const card = page.locator('section.card', { has: page.getByRole('heading', { name: 'Alterações de jogos para conferir' }) });
  const refreshBtn = card.getByRole('button', { name: 'Atualizar alterações' });
  await expect(refreshBtn).toBeVisible();

  changes = [makeGameChange('1', 'Jogo Um'), makeGameChange('2', 'Jogo Dois')];
  await refreshBtn.click();

  await expect(page.locator('.toaster').getByRole('status')).toHaveText('2 alterações de jogo pendentes.');
  await expect(card.getByText('Jogo Um')).toBeVisible();
  await expect(card.getByText('Jogo Dois')).toBeVisible();
  await expect(refreshBtn).toBeEnabled();
});

test('atualizar alterações avisa quando não há nenhuma pendente', async ({ page }) => {
  let changes = [makeGameChange('1', 'Jogo Um')];

  await page.route('**/api/**', (route) => {
    const path = new URL(route.request().url()).pathname;
    if (path === '/api/me/session') return route.fulfill({ json: { authenticated: true, user: adminUser } });
    if (path === '/api/admin/owner-reviews/game-changes') return route.fulfill({ json: changes });
    return route.fulfill({ json: [] });
  });

  await page.goto('/admin/aprovacoes');
  const card = page.locator('section.card', { has: page.getByRole('heading', { name: 'Alterações de jogos para conferir' }) });
  await expect(card.getByText('Jogo Um')).toBeVisible();

  changes = [];
  const refreshBtn = card.getByRole('button', { name: 'Atualizar alterações' });
  await refreshBtn.click();

  await expect(page.locator('.toaster').getByRole('status')).toHaveText('Nenhuma alteração de jogo pendente.');
  await expect(card.getByText('Nenhuma alteração de jogo aguardando conferência.')).toBeVisible();
  await expect(refreshBtn).toBeEnabled();
});

test('atualizar alterações mostra erro no 500, libera botão e não anuncia sucesso', async ({ page }) => {
  let fail = false;

  await page.route('**/api/**', (route) => {
    const path = new URL(route.request().url()).pathname;
    if (path === '/api/me/session') return route.fulfill({ json: { authenticated: true, user: adminUser } });
    if (path === '/api/admin/owner-reviews/game-changes') {
      if (fail) return route.fulfill({ status: 500, json: { detail: 'Erro ao buscar alterações.' } });
      return route.fulfill({ json: [] });
    }
    return route.fulfill({ json: [] });
  });

  await page.goto('/admin/aprovacoes');
  const card = page.locator('section.card', { has: page.getByRole('heading', { name: 'Alterações de jogos para conferir' }) });
  const refreshBtn = card.getByRole('button', { name: 'Atualizar alterações' });
  await expect(refreshBtn).toBeVisible();

  fail = true;
  await refreshBtn.click();

  await expect(card.getByRole('alert')).toHaveText('Erro ao buscar alterações.');
  await expect(page.locator('.toaster').getByRole('status')).toHaveCount(0);
  await expect(refreshBtn).toBeEnabled();
});

test('clique repetido durante a busca dispara apenas uma requisição e polling de 20s não mostra aviso', async ({ page }) => {
  let gameChangesRequests = 0;
  let releaseSecondRequest: (() => void) | null = null;

  await page.clock.install();
  await page.route('**/api/**', async (route) => {
    const path = new URL(route.request().url()).pathname;
    if (path === '/api/me/session') return route.fulfill({ json: { authenticated: true, user: adminUser } });
    if (path === '/api/admin/owner-reviews/game-changes') {
      gameChangesRequests += 1;
      if (gameChangesRequests === 2) {
        await new Promise<void>((resolve) => {
          releaseSecondRequest = resolve;
        });
        return route.fulfill({ json: [makeGameChange('1', 'Jogo Único')] });
      }
      return route.fulfill({ json: [] });
    }
    return route.fulfill({ json: [] });
  });

  await page.goto('/admin/aprovacoes');
  const card = page.locator('section.card', { has: page.getByRole('heading', { name: 'Alterações de jogos para conferir' }) });
  const refreshBtn = card.getByRole('button', { name: 'Atualizar alterações' });
  await expect(refreshBtn).toBeVisible();
  expect(gameChangesRequests).toBe(1);

  await refreshBtn.click();
  const loadingBtn = card.getByRole('button', { name: 'Atualizando…' });
  await expect(loadingBtn).toBeVisible();
  await expect(loadingBtn).toBeDisabled();

  await loadingBtn.click({ force: true });
  expect(gameChangesRequests).toBe(2);

  releaseSecondRequest!();
  await expect(page.locator('.toaster').getByRole('status')).toHaveText('1 alteração de jogo pendente.');
  await expect(refreshBtn).toBeEnabled();
  expect(gameChangesRequests).toBe(2);

  await page.clock.fastForward(21000);
  expect(gameChangesRequests).toBe(3);
  await expect(refreshBtn).toBeEnabled();
  await expect(page.locator('.toaster').getByRole('status')).toHaveCount(0);
  await expect(page.locator('.toaster').getByRole('alert')).toHaveCount(0);
});
