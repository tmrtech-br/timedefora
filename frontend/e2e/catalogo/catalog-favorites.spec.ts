import { expect, test } from '@playwright/test';
import { assertNotProduction, isProductionTarget } from '../helpers/env';
import { installMockApi, makeUserSession } from '../fixtures/mockApi';

test.describe('[CATALOGO] Pesquisa, filtros, disponibilidade e favoritos @catalogo', () => {
  test.skip(isProductionTarget(), 'Testes com mutação de favoritos rodam apenas fora de produção.');

  test('[CATALOGO][CT-01] Pesquisa no catálogo filtra jogos e exibe estado vazio quando não há match', async ({ page }) => {
    assertNotProduction('catalog-filter');
    await page.goto('/jogos', { waitUntil: 'domcontentloaded' });
    await expect(page.getByRole('heading', { level: 1 })).toBeVisible({ timeout: 15_000 });

    const search = page.getByRole('searchbox').or(page.getByPlaceholder(/Buscar|Pesquisar|Nome/i)).first();
    await search.fill('JogoInexistenteXYZ999');
    await expect(page.getByText(/Nenhum jogo encontrado/i)).toBeVisible({ timeout: 10_000 });
  });

  test('[CATALOGO][CT-02] Página /favoritos lista jogos favoritados do cliente', async ({ page }) => {
    assertNotProduction('catalog-favorites');

    await installMockApi(page, makeUserSession(['client']), ({ route, path }) => {
      if (path === '/api/catalog/games') {
        route.fulfill({
          json: [
            {
              id: 'g-astro',
              slug: 'astro-bot',
              title: 'Astro Bot',
              cover_url: null,
              platforms: [{ code: 'PS5', name: 'PS5' }],
              status: 'available',
              status_label: 'Disponível',
              starting_price_cents: 500,
            },
          ],
        });
        return true;
      }
      if (path === '/api/me/favorites') {
        route.fulfill({ json: ['g-astro'] });
        return true;
      }
      return false;
    });

    await page.goto('/favoritos', { waitUntil: 'domcontentloaded' });
    await expect(page.getByRole('heading', { level: 1 })).toBeVisible({ timeout: 15_000 });
    await expect(page.getByText('Astro Bot')).toBeVisible({ timeout: 10_000 });
  });
});
