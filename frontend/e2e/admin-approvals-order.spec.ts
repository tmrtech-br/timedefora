import { expect, test, type Page } from '@playwright/test';

const adminUser = {
  id: 'admin',
  username: 'admin',
  roles: ['superadmin'],
  mfa_enabled: true,
  mfa_verified: true,
};

const pendingGameChange = {
  game_id: 'game-1',
  revision_id: 'rev-1',
  title: 'Jogo Alterado',
  console_name: 'Console 1',
  submitted_at: '2026-12-01T11:00:00-03:00',
  before: { short_description: 'Descrição antiga' },
  after: { short_description: 'Descrição nova' },
};

async function mockApprovalsRoutes(page: Page, gameChanges: unknown[]) {
  await page.route('**/api/**', (route) => {
    const path = new URL(route.request().url()).pathname;
    if (path === '/api/me/session') return route.fulfill({ json: { authenticated: true, user: adminUser } });
    if (path === '/api/admin/owner-reviews/game-changes') return route.fulfill({ json: gameChanges });
    if (path === '/api/admin/owner-reviews') return route.fulfill({ json: [] });
    if (path === '/api/admin/owner-reviews/detections') return route.fulfill({ json: [] });
    if (path === '/api/admin/owner-reviews/agent-pending') return route.fulfill({ json: { consoles: [], released_agents: 0 } });
    if (path === '/api/admin/agents') return route.fulfill({ json: [] });
    return route.fulfill({ json: [] });
  });
}

async function expectSectionOrderAndNoHorizontalScroll(page: Page, width: number) {
  await page.setViewportSize({ width, height: 844 });
  await page.goto('/admin/aprovacoes');

  const header = page.getByRole('heading', { level: 1, name: 'Aprovação de consoles' });
  const filter = page.getByLabel('Buscar cadastro');
  const reviewsHeading = page.getByRole('heading', { level: 2, name: 'Cadastros para aprovação' });
  const changesHeading = page.getByRole('heading', { level: 2, name: 'Alterações de jogos para conferir' });
  const detectionsHeading = page.getByRole('heading', { level: 2, name: 'Reconhecimentos de jogos para conferir' });

  await expect(header).toBeVisible();
  await expect(filter).toBeVisible();
  await expect(reviewsHeading).toBeVisible();
  await expect(changesHeading).toBeVisible();
  await expect(detectionsHeading).toBeVisible();

  const [headerBox, filterBox, reviewsBox, changesBox, detectionsBox] = await Promise.all([
    header.boundingBox(),
    filter.boundingBox(),
    reviewsHeading.boundingBox(),
    changesHeading.boundingBox(),
    detectionsHeading.boundingBox(),
  ]);

  expect(headerBox).not.toBeNull();
  expect(filterBox).not.toBeNull();
  expect(reviewsBox).not.toBeNull();
  expect(changesBox).not.toBeNull();
  expect(detectionsBox).not.toBeNull();

  expect(headerBox!.y).toBeLessThan(filterBox!.y);
  expect(filterBox!.y).toBeLessThan(reviewsBox!.y);
  expect(reviewsBox!.y).toBeLessThan(changesBox!.y);
  expect(changesBox!.y).toBeLessThan(detectionsBox!.y);

  const hasNoHorizontalScroll = await page.evaluate(
    () => document.documentElement.scrollWidth <= document.documentElement.clientWidth,
  );
  expect(hasNoHorizontalScroll).toBe(true);
}

for (const width of [1280, 390]) {
  test(`mantém ordem das seções com alteração de jogo pendente em ${width}px`, async ({ page }) => {
    await mockApprovalsRoutes(page, [pendingGameChange]);
    await expectSectionOrderAndNoHorizontalScroll(page, width);
    // Em 390px, o CSS inclui data-label ("Jogo") no nome acessível da célula; buscar o texto exato dentro da célula evita colisão com "Ações de Jogo Alterado".
    await expect(page.getByRole('cell').getByText('Jogo Alterado', { exact: true })).toBeVisible();
  });

  test(`mantém ordem das seções sem alteração de jogo pendente em ${width}px`, async ({ page }) => {
    await mockApprovalsRoutes(page, []);
    await expectSectionOrderAndNoHorizontalScroll(page, width);
    await expect(page.getByText('Nenhuma alteração de jogo aguardando conferência.')).toBeVisible();
  });
}
