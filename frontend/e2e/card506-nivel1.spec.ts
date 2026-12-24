import { expect, test, type Locator, type Page, type Route } from '@playwright/test';
import { installMockApi, makeUserSession } from './fixtures/mockApi';

/** Card 506, nível 1: giro no próprio botão nas ações rápidas, sem mudar a largura nem permitir duplo envio. */
const sleep = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms));
// offsetWidth: a inclinação 3D do cartão no hover muda a caixa na tela, não a largura do botão.
const width = (button: Locator) => button.evaluate((el) => (el as HTMLElement).offsetWidth);

async function expectBusy(button: Locator, label: string, before: number) {
  await expect(button).toHaveAttribute('aria-busy', 'true');
  await expect(button).toBeDisabled();
  await expect(button.getByText(label)).toBeAttached();
  await expect(button.locator('[data-spinner]')).toBeVisible();
  expect(await width(button)).toBe(before);
}

async function slow(route: Route, posts: string[], ms: number, status = 200, json: unknown = {}) {
  posts.push(route.request().method());
  await sleep(ms);
  await route.fulfill({ status, json });
}

async function openLogin(page: Page, delay: number) {
  const posts: string[] = [];
  await page.route('**/api/**', async (route) => {
    const path = new URL(route.request().url()).pathname;
    if (path === '/api/me/session') return route.fulfill({ json: { authenticated: false, user: null } });
    if (path === '/api/auth/login') return slow(route, posts, delay, 401, { detail: 'E-mail ou senha incorretos.' });
    return route.fulfill({ json: {} });
  });
  await page.goto('/entrar');
  await page.getByLabel(/e-mail/i).first().fill('qa@example.test');
  await page.locator('input[type=password]').fill('Senha-de-teste-1');
  return posts;
}

test('entrar: botão gira, mantém a largura e envia uma vez', async ({ page }) => {
  const posts = await openLogin(page, 2000);
  const button = page.locator('form button.btn.primary.block');
  const before = await width(button);
  await button.click();
  await expectBusy(button, 'Entrando…', before);
  await expect(button).not.toHaveAttribute('aria-busy', 'true', { timeout: 10_000 });
  await expect(button).toBeEnabled();
  expect(posts).toHaveLength(1);
});

test('resposta rápida não mostra o giro', async ({ page }) => {
  await openLogin(page, 50);
  await page.evaluate(() => {
    const seen = window as unknown as { spun: boolean };
    seen.spun = false;
    new MutationObserver(() => { if (document.querySelector('[data-spinner]')) seen.spun = true; })
      .observe(document.body, { childList: true, subtree: true });
  });
  await page.locator('form button.btn.primary.block').click();
  await expect(page.getByText('E-mail ou senha incorretos.')).toBeVisible();
  expect(await page.evaluate(() => (window as unknown as { spun: boolean }).spun)).toBe(false);
});

test('favoritar no catálogo: o coração vira giro sem mudar de tamanho', async ({ page }) => {
  const posts: string[] = [];
  const game = { id: 'g1', slug: 'astro', title: 'Astro Bot', platforms: [], status: 'available', status_label: 'Disponível',
    cover_url: null, price_per_minute_cents: 10, coming_soon: false, rating: null, rating_count: 0 };
  await installMockApi(page, makeUserSession(['client']), async ({ route, path }) => {
    if (path === '/api/catalog/games') { await route.fulfill({ json: [game] }); return true; }
    if (path === '/api/catalog/filters') { await route.fulfill({ json: { platforms: [], genres: [], statuses: {}, owners: [] } }); return true; }
    if (path === '/api/me/favorites') { await route.fulfill({ json: [] }); return true; }
    if (path === '/api/me/favorites/g1') { await slow(route, posts, 2000); return true; }
    return false;
  });
  await page.goto('/jogos');
  const button = page.locator('.fav-btn');
  await expect(button).toBeVisible();
  const before = await width(button);
  await button.click();
  await expectBusy(button, 'Salvando favorito…', before);
  await expect(button).toHaveAttribute('aria-pressed', 'true', { timeout: 10_000 });
  expect(posts).toHaveLength(1);
});

test('avaliar a partida: botão gira e envia uma vez', async ({ page }) => {
  const posts: string[] = [];
  await installMockApi(page, makeUserSession(), async ({ route, path }) => {
    if (path === '/api/sessions/jogo') {
      await route.fulfill({ json: { id: 'jogo', status: 'ended', game: 'Astro Bot', console: 'PS5', remaining_seconds: 0,
        server_time: new Date().toISOString(), contract_ends_at: new Date().toISOString(), input_device: 'gamepad', simulated: true,
        metrics: null, end_reason: null } });
      return true;
    }
    if (path === '/api/sessions/jogo/feedback') {
      if (route.request().method() === 'GET') await route.fulfill({ json: { can_rate: true, feedback: null } });
      else await slow(route, posts, 2000, 422, { detail: 'Falha simulada.' });
      return true;
    }
    return false;
  });
  await page.goto('/jogar/jogo');
  await page.getByRole('radio').last().check({ force: true });
  const button = page.locator('form button[type=submit]');
  const before = await width(button);
  await button.click();
  await expectBusy(button, 'Enviando…', before);
  await expect(page.getByText('Falha simulada.')).toBeVisible({ timeout: 10_000 });
  expect(posts).toHaveLength(1);
});

test('filtro que consulta o servidor: "Filtrar" gira só depois do clique', async ({ page }) => {
  const asked: string[] = [];
  await installMockApi(page, makeUserSession(['superadmin']), async ({ route, path, url }) => {
    if (path !== '/api/admin/owner-payouts') return false;
    if (url.searchParams.get('search')) await slow(route, asked, 2000, 200, []);
    else await route.fulfill({ json: [] });
    return true;
  });
  await page.goto('/admin/repasses');
  const button = page.locator('form button[type=submit]');
  await page.getByRole('searchbox').first().fill('astro');
  await expect(button).not.toHaveAttribute('aria-busy', 'true');
  const before = await width(button);
  await button.click();
  await expectBusy(button, 'Filtrando…', before);
  await expect(button).toBeEnabled({ timeout: 10_000 });
  expect(asked).toHaveLength(1);
});
