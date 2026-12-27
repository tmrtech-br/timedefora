import { expect, test, type Page } from '@playwright/test';
import { installMockApi, makeUserSession } from './fixtures/mockApi';
import { assertNotProduction } from './helpers/env';
import game from './fixtures/mel0142-143-game.json';

// Entrada fria: só o visitante pede a URL que a CDN pode guardar. Tudo mockado.
test.beforeEach(() => assertNotProduction('card-entrada-fria'));

async function detailSearches(page: Page, session: unknown) {
  const seen: string[] = [];
  await installMockApi(page, session as ReturnType<typeof makeUserSession>, async ({ route, path }) => {
    if (path !== `/api/catalog/games/${game.slug}`) return false;
    seen.push(new URL(route.request().url()).search);
    await route.fulfill({ json: game });
    return true;
  });
  await page.goto(`/jogos/${game.slug}`);
  await expect(page.getByRole('heading', { level: 1, name: game.title })).toBeVisible();
  return seen;
}

test('visitante pede a cópia pública do jogo', async ({ page }) => {
  const seen = await detailSearches(page, { authenticated: false });
  expect(seen.length).toBeGreaterThan(0);
  expect(seen.every((search) => search === '?part=public')).toBe(true);
});

test('quem tem conta nunca pede a cópia pública', async ({ page }) => {
  const seen = await detailSearches(page, makeUserSession(['client']));
  expect(seen.length).toBeGreaterThan(0);
  expect(seen.every((search) => search === '')).toBe(true);
});
