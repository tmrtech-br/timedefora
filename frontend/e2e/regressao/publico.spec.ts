import { expect, test, type Page } from '@playwright/test';

const VIEWPORTS = [
  { name: '390x844', width: 390, height: 844 },
  { name: '820x1180', width: 820, height: 1180 },
  { name: '1366x768', width: 1366, height: 768 },
] as const;

const PUBLIC_ROUTES = [
  '/',
  '/jogos',
  '/como-funciona',
  '/alugue-seu-console',
  '/suporte',
  '/entrar',
  '/cadastrar',
  '/termos',
  '/privacidade',
  '/politica-cancelamento',
  '/conta-excluida',
] as const;

type GuardState = {
  blockedNonGet: string[];
  jsErrors: string[];
  consoleErrors: string[];
};

async function attachReadOnlyGuards(page: Page): Promise<GuardState> {
  const state: GuardState = {
    blockedNonGet: [],
    jsErrors: [],
    consoleErrors: [],
  };

  await page.route('**/*', (route) => {
    const method = route.request().method().toUpperCase();
    if (method !== 'GET') {
      state.blockedNonGet.push(`${method} ${route.request().url()}`);
      return route.abort('blockedbyclient');
    }
    return route.continue();
  });

  page.on('pageerror', (error) => {
    state.jsErrors.push(error.message || String(error));
  });

  page.on('console', (msg) => {
    if (msg.type() === 'error') {
      state.consoleErrors.push(msg.text());
    }
  });

  return state;
}

async function assertNoHorizontalOverflow(page: Page, contextLabel: string) {
  const layout = await page.evaluate(() => ({
    scrollWidth: document.documentElement.scrollWidth,
    clientWidth: document.documentElement.clientWidth,
  }));
  expect(
    layout.scrollWidth,
    `Rolagem lateral detectada em ${contextLabel}: ${layout.scrollWidth}px > ${layout.clientWidth}px`,
  ).toBeLessThanOrEqual(layout.clientWidth);
}

async function assertCleanGuards(state: GuardState, contextLabel: string) {
  expect(state.blockedNonGet, `Requisição não-GET bloqueada em ${contextLabel}`).toEqual([]);
  expect(state.jsErrors, `Erro de JavaScript em ${contextLabel}`).toEqual([]);
  expect(state.consoleErrors, `Erro de console em ${contextLabel}`).toEqual([]);
}

async function checkPublicRoute(page: Page, path: string, state: GuardState) {
  const response = await page.goto(path, { waitUntil: 'domcontentloaded' });
  expect(response, `Sem resposta HTTP em ${path}`).not.toBeNull();
  expect(response!.ok(), `Status HTTP ${response!.status()} em ${path}`).toBe(true);

  const heading = page.getByRole('heading', { level: 1 }).first();
  await expect(heading, `Título principal ausente em ${path}`).toBeVisible({ timeout: 15_000 });
  await expect(heading, `Título principal vazio em ${path}`).not.toHaveText(/^\s*$/);

  await assertNoHorizontalOverflow(page, path);
  await assertCleanGuards(state, path);
}

async function discoverGamePath(page: Page): Promise<string | null> {
  await page.goto('/jogos', { waitUntil: 'domcontentloaded' });
  await expect(page.getByRole('heading', { level: 1 }).first()).toBeVisible({ timeout: 15_000 });

  const catalogLink = page.getByRole('link', { name: /^Ver detalhes de /i }).first();
  const emptyCatalog = page.getByText('Nenhum jogo encontrado para estes filtros.');
  await expect(catalogLink.or(emptyCatalog)).toBeVisible({ timeout: 15_000 });

  if (await catalogLink.isVisible()) {
    const href = await catalogLink.getAttribute('href');
    if (href && href.startsWith('/jogos/')) return href.split('#')[0];
  }

  await page.goto('/', { waitUntil: 'domcontentloaded' });
  await expect(page.getByRole('heading', { level: 1 }).first()).toBeVisible({ timeout: 15_000 });
  const heroLink = page.getByRole('link', { name: /^Jogar agora:/i }).first();
  if (await heroLink.isVisible()) {
    const href = await heroLink.getAttribute('href');
    if (href && href.startsWith('/jogos/')) return href.split('#')[0];
  }

  return null;
}

for (const viewport of VIEWPORTS) {
  test.describe(`Regressão pública (somente leitura) · ${viewport.name}`, () => {
    test.use({ viewport: { width: viewport.width, height: viewport.height } });

    test('páginas públicas carregam sem rolagem lateral nem erros de console', async ({ page }) => {
      const state = await attachReadOnlyGuards(page);

      for (const route of PUBLIC_ROUTES) {
        await checkPublicRoute(page, route, state);
      }

      const gamePath = await discoverGamePath(page);
      expect(gamePath, 'Nenhum jogo disponível no catálogo para validar página de jogo').toBeTruthy();
      await checkPublicRoute(page, gamePath!, state);
    });

    test('links do cabeçalho funcionam sem requisições não-GET', async ({ page }) => {
      const state = await attachReadOnlyGuards(page);
      await checkPublicRoute(page, '/', state);

      const banner = page.getByRole('banner');
      const logoLink = banner.getByRole('link', { name: /timedefora/i });
      await expect(logoLink).toBeVisible();

      const topNav = banner.getByRole('navigation', { name: 'Navegação principal' });
      const navItems = [
        { label: 'Jogos', expectedPath: '/jogos' },
        { label: 'Como Funciona', expectedPath: '/como-funciona' },
        { label: 'Suporte', expectedPath: '/suporte' },
        { label: 'Início', expectedPath: '/' },
      ] as const;

      if (await topNav.isVisible()) {
        for (const item of navItems) {
          await topNav.getByRole('link', { name: item.label, exact: true }).click();
          await expect(page).toHaveURL(new RegExp(`${item.expectedPath === '/' ? '/$' : `${item.expectedPath}$`}`));
          await expect(page.getByRole('heading', { level: 1 }).first()).toBeVisible({ timeout: 15_000 });
          await assertNoHorizontalOverflow(page, `cabeçalho → ${item.expectedPath}`);
        }
      } else {
        const menuToggle = banner.getByRole('button', { name: 'Abrir menu' });
        await expect(menuToggle).toBeVisible();
        const mobileItems = [
          { label: 'Catálogo', expectedPath: '/jogos' },
          { label: 'Como Funciona', expectedPath: '/como-funciona' },
          { label: 'Suporte', expectedPath: '/suporte' },
          { label: 'Início', expectedPath: '/' },
        ] as const;
        for (const item of mobileItems) {
          await menuToggle.click();
          const sidebar = page.getByRole('complementary', { name: 'Menu do jogador' });
          await sidebar.getByRole('link', { name: item.label, exact: true }).first().click();
          await expect(page).toHaveURL(new RegExp(`${item.expectedPath === '/' ? '/$' : `${item.expectedPath}$`}`));
          await expect(page.getByRole('heading', { level: 1 }).first()).toBeVisible({ timeout: 15_000 });
          await assertNoHorizontalOverflow(page, `menu mobile → ${item.expectedPath}`);
        }
      }

      const loginLink = banner.getByRole('link', { name: 'Entrar', exact: true });
      await expect(loginLink).toBeVisible();
      await loginLink.click();
      await expect(page).toHaveURL(/\/entrar$/);
      await expect(page.getByRole('heading', { level: 1 }).first()).toBeVisible({ timeout: 15_000 });

      const signupLink = banner.getByRole('link', { name: 'Cadastrar', exact: true });
      if (await signupLink.isVisible()) {
        await signupLink.click();
        await expect(page).toHaveURL(/\/cadastrar$/);
        await expect(page.getByRole('heading', { level: 1 }).first()).toBeVisible({ timeout: 15_000 });
      }

      await logoLink.click();
      await expect(page).toHaveURL(/\/$/);
      await expect(page.getByRole('heading', { level: 1 }).first()).toBeVisible({ timeout: 15_000 });

      await assertCleanGuards(state, `navegação do cabeçalho (${viewport.name})`);
    });
  });
}
