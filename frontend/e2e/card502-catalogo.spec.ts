import { expect, test, type Page } from '@playwright/test';
import { installMockApi, makeUserSession } from './fixtures/mockApi';

const game = (id: string, title: string, status: string) => ({
  id, slug: id, title, cover_url: null, platforms: [{ code: 'PS5', name: 'PS5' }],
  status, status_label: status === 'available' ? 'Disponível' : 'Com fila', price_per_minute_cents: 100,
});
const games = [game('a', 'Astro Bot', 'available'), game('b', 'Bloodborne', 'queue')];

async function mock(page: Page, list = games) {
  await installMockApi(page, makeUserSession(['client']), ({ route, path, url }) => {
    if (path === '/api/catalog/games') {
      const wanted = url.searchParams.get('availability');
      route.fulfill({ json: wanted ? list.filter((g) => g.status === wanted) : list });
      return true;
    }
    if (path === '/api/catalog/filters') {
      route.fulfill({ json: { platforms: [], genres: [], statuses: { available: 'Disponível' }, owners: [] } });
      return true;
    }
    return false;
  });
}

test('R9, R10, R11: "Disponíveis" e "Catálogo" mudam o filtro e a marca do menu sem recarregar', async ({ page }) => {
  await mock(page);
  await page.goto('/jogos');
  const menu = page.locator('#player-sidebar');
  const available = menu.getByRole('link', { name: 'Disponíveis' });
  const catalog = menu.getByRole('link', { name: 'Catálogo' });
  await expect(page.getByText('Bloodborne')).toBeVisible();

  await available.click();
  await expect(page.getByLabel('Disponibilidade')).toHaveValue('available');
  await expect(page.getByText('Bloodborne')).toHaveCount(0);
  await expect(available).toHaveAttribute('aria-current', 'page');
  await expect(catalog).not.toHaveAttribute('aria-current', 'page');

  await catalog.click();
  await expect(page.getByLabel('Disponibilidade')).toHaveValue('');
  await expect(page.getByText('Bloodborne')).toBeVisible();
  await expect(catalog).toHaveAttribute('aria-current', 'page');
  await expect(available).not.toHaveAttribute('aria-current', 'page');
});

test('R24, R25: contagem, filtro removível e cartão sem "Disponível ·" repetido', async ({ page }) => {
  await mock(page);
  await page.goto('/jogos?disponibilidade=available');
  await expect(page.getByRole('status').filter({ hasText: '1 jogo' })).toBeVisible();
  await expect(page.locator('.games-grid .small.muted')).toHaveText(/^R\$\s1,00\/min$/);
  await page.getByRole('button', { name: 'Remover filtro Disponível' }).click();
  await expect(page.getByText('Bloodborne')).toBeVisible();
  await expect(page).toHaveURL(/\/jogos$/);
});

test('R19: filtro vazio oferece ver todos os jogos', async ({ page }) => {
  await mock(page, [games[1]]);
  await page.goto('/jogos?disponibilidade=available');
  await expect(page.getByText('Nenhum jogo livre agora.')).toBeVisible();
  await page.getByRole('button', { name: 'Ver todos os jogos' }).click();
  await expect(page.getByText('Bloodborne')).toBeVisible();
});

test('busca digitada não é apagada pela sincronia com o endereço', async ({ page }) => {
  await mock(page);
  await page.goto('/jogos');
  const search = page.getByPlaceholder('Buscar jogos ou gêneros…');
  await search.pressSequentially('astro bot', { delay: 120 });
  await expect(page).toHaveURL(/q=astro\+bot/);
  await expect(search).toHaveValue('astro bot');
});
