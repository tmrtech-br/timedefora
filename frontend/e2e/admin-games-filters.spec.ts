import { expect, test } from '@playwright/test';

const ADMIN_EMAIL = process.env.E2E_ADMIN_EMAIL;
const ADMIN_PASSWORD = process.env.E2E_ADMIN_PASSWORD;

const MOCK_GAMES = [
  {
    id: 'game-1',
    slug: 'god-of-war-ragnarok',
    title: 'God of War Ragnarök',
    status: 'published',
    commercial_license_status: 'authorized',
    platform_codes: ['PS5', 'PS4'],
    genres: ['Ação', 'Aventura'],
    console_names: ['PS5 Sala 1'],
    owner_names: ['Time de Fora'],
    is_demo: false,
    is_coming_soon: false,
  },
  {
    id: 'game-2',
    slug: 'forza-horizon-5',
    title: 'Forza Horizon 5',
    status: 'draft',
    commercial_license_status: 'not_verified',
    platform_codes: ['XBOX_SERIES'],
    genres: ['Corrida'],
    console_names: ['Xbox Quarto'],
    owner_names: ['proprietario_alfa'],
    is_demo: false,
    is_coming_soon: false,
  },
  {
    id: 'game-3',
    slug: 'zelda-tears',
    title: 'Zelda: Tears of the Kingdom',
    status: 'draft',
    commercial_license_status: 'pending',
    platform_codes: ['SWITCH'],
    genres: ['Aventura', 'RPG'],
    console_names: ['Switch Pro'],
    owner_names: ['proprietario_alfa'],
    is_demo: false,
    is_coming_soon: false,
  },
  {
    id: 'game-4',
    slug: 'god-of-war-2018',
    title: 'God of War (2018)',
    status: 'published',
    commercial_license_status: 'authorized',
    platform_codes: ['PS4'],
    genres: ['Ação'],
    console_names: ['PS4 Sala 2'],
    owner_names: ['Time de Fora'],
    is_demo: true,
    is_coming_soon: false,
  },
];

test('filtros combinados, query string, estado vazio e limpar filtros em /admin/jogos', async ({ page }) => {
  test.skip(!ADMIN_EMAIL || !ADMIN_PASSWORD, 'Defina E2E_ADMIN_EMAIL e E2E_ADMIN_PASSWORD para executar.');

  await page.goto('/entrar?proximo=/admin/jogos');
  await page.getByLabel(/E-mail/).fill(ADMIN_EMAIL!);
  await page.getByLabel(/Senha/).fill(ADMIN_PASSWORD!);
  await page.getByRole('button', { name: 'Entrar', exact: true }).click();
  await page.waitForURL(/\/admin\/jogos/);

  await page.route('**/api/admin/games*', async (route) => {
    if (route.request().method() === 'GET') {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify(MOCK_GAMES),
      });
      return;
    }
    await route.continue();
  });

  await page.reload();
  await expect(page.getByRole('heading', { name: 'Jogos', exact: true })).toBeVisible();
  await expect(page.getByText('4 jogos cadastrados')).toBeVisible();

  await page.getByLabel(/Buscar por título/).fill('God of War');
  await page.getByLabel(/^Status$/).selectOption('published');
  await page.getByLabel(/^Console$/).selectOption('PS5 Sala 1');
  await page.getByLabel(/^Sistema$/).selectOption('PS5');
  await page.getByLabel(/^Proprietário$/).selectOption('Time de Fora');
  await page.getByLabel(/^Etiqueta \/ gênero$/).selectOption('Aventura');

  await expect(page).toHaveURL(/q=God\+of\+War/);
  await expect(page).toHaveURL(/status=published/);
  await expect(page).toHaveURL(/console=PS5\+Sala\+1/);
  await expect(page).toHaveURL(/sistema=PS5/);
  await expect(page).toHaveURL(/proprietario=Time\+de\+Fora/);
  await expect(page).toHaveURL(/genero=Aventura/);

  await expect(page.getByText('Exibindo 1 de 4 jogos')).toBeVisible();
  await expect(page.getByRole('cell', { name: 'God of War Ragnarök' })).toBeVisible();
  await expect(page.getByRole('cell', { name: 'God of War (2018)' })).toHaveCount(0);

  await page.reload();
  await expect(page.getByText('Exibindo 1 de 4 jogos')).toBeVisible();
  await expect(page.getByRole('cell', { name: 'God of War Ragnarök' })).toBeVisible();

  await page.getByLabel(/^Status$/).selectOption('pending');
  await expect(page.getByText('Exibindo 0 de 4 jogos')).toBeVisible();
  await expect(page.getByText('Nenhum jogo encontrado para os filtros aplicados.')).toBeVisible();

  await page.getByRole('button', { name: 'Limpar filtros' }).click();
  await expect(page).toHaveURL(/\/admin\/jogos$/);
  await expect(page.getByText('4 jogos cadastrados')).toBeVisible();
  await expect(page.getByRole('cell', { name: 'Forza Horizon 5' })).toBeVisible();

  await page.setViewportSize({ width: 360, height: 740 });
  const hasHorizontalOverflow = await page.evaluate(
    () => document.documentElement.scrollWidth > window.innerWidth,
  );
  expect(hasHorizontalOverflow).toBe(false);
});
