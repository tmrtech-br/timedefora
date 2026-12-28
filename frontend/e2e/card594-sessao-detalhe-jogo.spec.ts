import { expect, test, type Page } from '@playwright/test';
import game from './fixtures/mel0142-143-game.json';
import { installMockApi, makeUserSession } from './fixtures/mockApi';
import { assertNotProduction } from './helpers/env';

// Card 594: detalhe do jogo só usa ?part=public quando /me/session responde não autenticado (401 ou authenticated: false).
// Em erro != 401 (500/rede), não cai em ?part=public nem mostra favorito/aceite falsos.
test.beforeEach(() => assertNotProduction('card594-sessao-detalhe-jogo'));

const VIEWPORTS = [
  ['390x844', 390, 844],
  ['1440x900', 1440, 900],
] as const;

const POLICY = {
  title: 'Política de agendamento e cancelamento',
  body: 'Regras de cancelamento de teste.',
  version: '2026-12',
};

const PUBLIC_DETAIL = {
  ...game,
  is_favorite: false,
  cancellation_accepted: false,
  cancellation_policy: POLICY,
  public_stream: null,
};

const AUTH_DETAIL = {
  ...game,
  is_favorite: true,
  cancellation_accepted: true,
  cancellation_policy: POLICY,
  public_stream: null,
};

const QUOTE_OK = {
  available: true,
  console_name: 'PS5-QA',
  starts_at: '2099-01-01T15:00:00Z',
  ends_at: '2099-01-01T15:10:00Z',
  price_cents: 500,
};

for (const [label, width, height] of VIEWPORTS) {
  test(`${label}: erro 500 em /me/session não cai em part=public nem mostra favorito/aceite falsos e recupera ao tentar de novo`, async ({ page }) => {
    await page.setViewportSize({ width, height });
    let sessionMode: 'error500' | 'authenticated' = 'error500';
    let sessionCalls = 0;
    let reservationPosts = 0;
    const catalogSearches: string[] = [];

    await installMockApi(page, { authenticated: false }, async ({ route, path, url, method }) => {
      if (path === '/api/maintenance') {
        await route.fulfill({ json: { state: 'off' } });
        return true;
      }
      if (path === '/api/me/session') {
        sessionCalls += 1;
        if (sessionMode === 'error500') {
          await route.fulfill({ status: 500, json: { detail: 'Erro temporário ao consultar sessão.' } });
        } else {
          await route.fulfill({ json: makeUserSession(['client']) });
        }
        return true;
      }
      if (path === '/api/catalog/games/jogo-qa') {
        catalogSearches.push(url.search);
        const isPublic = url.searchParams.get('part') === 'public';
        await route.fulfill({ json: isPublic ? PUBLIC_DETAIL : AUTH_DETAIL });
        return true;
      }
      if (path === '/api/catalog/games/jogo-qa/quote') {
        await route.fulfill({ json: QUOTE_OK });
        return true;
      }
      if (path === '/api/reservations' && method === 'POST') {
        reservationPosts += 1;
        await route.fulfill({ json: { id: 'res-594' } });
        return true;
      }
      return false;
    });

    await page.goto('/jogos/jogo-qa');

    // Em 500 no /me/session, mostra erro + Tentar novamente e não consulta ?part=public.
    await expect(page.getByRole('alert').filter({ hasText: /\S/ })).toBeVisible();
    const retryBtn = page.getByRole('button', { name: 'Tentar novamente' });
    await expect(retryBtn).toBeVisible();
    expect(sessionCalls).toBeGreaterThanOrEqual(1);
    expect(catalogSearches).toEqual([]);
    await expect(page.getByRole('button', { name: /Favoritar|Favorito/ })).toHaveCount(0);
    await expect(page.getByRole('button', { name: /Entrar para reservar/ })).toHaveCount(0);
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth)).toBe(true);

    // Ao recuperar a sessão logada no "Tentar novamente", busca a URL autenticada (sem ?part=public) com favorito/aceite reais.
    sessionMode = 'authenticated';
    await retryBtn.click();

    const favBtn = page.getByRole('button', { name: 'Favorito' });
    await expect(favBtn).toBeVisible();
    await expect(favBtn).toHaveAttribute('aria-pressed', 'true');
    const reserveBtn = page.getByRole('button', { name: 'Reservar e ir para o pagamento' });
    await expect(reserveBtn).toBeVisible();
    await expect(reserveBtn).toBeEnabled();
    expect(catalogSearches.length).toBeGreaterThanOrEqual(1);
    expect(catalogSearches.every((search) => search === '')).toBe(true);
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth)).toBe(true);

    // Como cancellation_accepted é true, clicar em reservar vai direto sem abrir modal de aceite falso.
    await reserveBtn.click();
    await expect.poll(() => reservationPosts).toBe(1);
    await expect(page.getByRole('dialog', { name: /Política de agendamento/ })).toHaveCount(0);
    await expect(page).toHaveURL(/\/checkout\/res-594$/, { timeout: 20_000 });
  });

  test(`${label}: erro de rede em /me/session não cai em part=public nem mostra favorito/aceite falsos`, async ({ page }) => {
    await page.setViewportSize({ width, height });
    const catalogSearches: string[] = [];

    await installMockApi(page, { authenticated: false }, async ({ route, path, url }) => {
      if (path === '/api/maintenance') {
        await route.fulfill({ json: { state: 'off' } });
        return true;
      }
      if (path === '/api/me/session') {
        await route.abort('failed');
        return true;
      }
      if (path === '/api/catalog/games/jogo-qa') {
        catalogSearches.push(url.search);
        await route.fulfill({ json: PUBLIC_DETAIL });
        return true;
      }
      return false;
    });

    await page.goto('/jogos/jogo-qa');

    await expect(page.getByRole('alert').filter({ hasText: /\S/ })).toBeVisible();
    await expect(page.getByRole('button', { name: 'Tentar novamente' })).toBeVisible();
    expect(catalogSearches).toEqual([]);
    await expect(page.getByRole('button', { name: /Favoritar|Favorito/ })).toHaveCount(0);
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth)).toBe(true);
  });

  test(`${label}: 401 em /me/session continua indo para part=public normalmente`, async ({ page }) => {
    await page.setViewportSize({ width, height });
    const catalogSearches: string[] = [];

    await installMockApi(page, { authenticated: false }, async ({ route, path, url }) => {
      if (path === '/api/maintenance') {
        await route.fulfill({ json: { state: 'off' } });
        return true;
      }
      if (path === '/api/me/session') {
        await route.fulfill({ status: 401, json: { detail: 'Não autenticado.' } });
        return true;
      }
      if (path === '/api/catalog/games/jogo-qa') {
        catalogSearches.push(url.search);
        await route.fulfill({ json: PUBLIC_DETAIL });
        return true;
      }
      if (path === '/api/catalog/games/jogo-qa/quote') {
        await route.fulfill({ json: QUOTE_OK });
        return true;
      }
      return false;
    });

    await page.goto('/jogos/jogo-qa');

    await expect(page.getByRole('heading', { name: 'Jogo QA' })).toBeVisible();
    await expect(page.getByRole('button', { name: 'Entrar para reservar' })).toBeVisible();
    expect(catalogSearches.length).toBeGreaterThanOrEqual(1);
    expect(catalogSearches.every((search) => search === '?part=public')).toBe(true);
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth)).toBe(true);
  });
}

test('200 { authenticated: false } em /me/session continua indo para part=public normalmente', async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  const catalogSearches: string[] = [];

  await installMockApi(page, { authenticated: false }, async ({ route, path, url }) => {
    if (path === '/api/maintenance') {
      await route.fulfill({ json: { state: 'off' } });
      return true;
    }
    if (path === '/api/catalog/games/jogo-qa') {
      catalogSearches.push(url.search);
      await route.fulfill({ json: PUBLIC_DETAIL });
      return true;
    }
    if (path === '/api/catalog/games/jogo-qa/quote') {
      await route.fulfill({ json: QUOTE_OK });
      return true;
    }
    return false;
  });

  await page.goto('/jogos/jogo-qa');

  await expect(page.getByRole('heading', { name: 'Jogo QA' })).toBeVisible();
  await expect(page.getByRole('button', { name: 'Entrar para reservar' })).toBeVisible();
  expect(catalogSearches.length).toBeGreaterThanOrEqual(1);
  expect(catalogSearches.every((search) => search === '?part=public')).toBe(true);
});

test('/me/session sem resposta vira erro com "Tentar novamente" (não carrega para sempre)', async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  const catalogSearches: string[] = [];

  await installMockApi(page, { authenticated: false }, async ({ route, path, url }) => {
    if (path === '/api/maintenance') {
      await route.fulfill({ json: { state: 'off' } });
      return true;
    }
    if (path === '/api/me/session') return true; // nunca responde
    if (path === '/api/catalog/games/jogo-qa') {
      catalogSearches.push(url.search);
      await route.fulfill({ json: PUBLIC_DETAIL });
      return true;
    }
    return false;
  });

  await page.goto('/jogos/jogo-qa');

  await expect(page.getByRole('button', { name: 'Tentar novamente' })).toBeVisible({ timeout: 30_000 });
  expect(catalogSearches).toEqual([]);
});

test('logado: falha 500 num refresh posterior da sessão mantém favorito e aceite já conhecidos', async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  const session = makeUserSession(['client']);
  let failSession = false;
  let failedCalls = 0;
  let reservationPosts = 0;
  const catalogSearches: string[] = [];

  await installMockApi(page, { authenticated: false }, async ({ route, path, url, method }) => {
    if (path === '/api/maintenance') {
      await route.fulfill({ json: { state: 'off' } });
      return true;
    }
    if (path === '/api/me/session') {
      if (failSession) {
        failedCalls += 1;
        await route.fulfill({ status: 500, json: { detail: 'Erro temporário.' } });
      } else {
        await route.fulfill({ json: { ...session, user: { ...session.user, adult_confirmed: false } } });
      }
      return true;
    }
    if (path === '/api/me/confirm-adult') {
      failSession = true;
      await route.fulfill({ json: {} });
      return true;
    }
    if (path === '/api/catalog/games/jogo-qa') {
      catalogSearches.push(url.search);
      await route.fulfill({ json: url.searchParams.get('part') === 'public' ? PUBLIC_DETAIL : AUTH_DETAIL });
      return true;
    }
    if (path === '/api/catalog/games/jogo-qa/quote') {
      await route.fulfill({ json: QUOTE_OK });
      return true;
    }
    if (path === '/api/reservations' && method === 'POST') {
      reservationPosts += 1;
      await route.fulfill({ status: 409, json: { detail: 'Horário indisponível.' } });
      return true;
    }
    return false;
  });

  await page.goto('/jogos/jogo-qa');
  const favBtn = page.getByRole('button', { name: 'Favorito' });
  await expect(favBtn).toHaveAttribute('aria-pressed', 'true');

  // Confirmar a maioridade dispara um novo /me/session, que agora falha.
  await page.getByText('Declaro ter').click();
  await page.getByRole('button', { name: 'Reservar e ir para o pagamento' }).click();

  await expect.poll(() => reservationPosts).toBe(1);
  expect(failedCalls).toBeGreaterThanOrEqual(1);
  await expect(favBtn).toHaveAttribute('aria-pressed', 'true');
  await expect(page.getByRole('dialog', { name: /Política de agendamento/ })).toHaveCount(0);
  expect(catalogSearches.every((search) => search === '')).toBe(true);
});

/** Sessão válida que só responde depois de `delayMs` (acima do limite de 15 s). */
async function slowSession(page: Page, delayMs: number) {
  await installMockApi(page, { authenticated: false }, async ({ route, path, url }) => {
    if (path === '/api/maintenance') {
      await route.fulfill({ json: { state: 'off' } });
      return true;
    }
    if (path === '/api/me/session') {
      await new Promise((resolve) => setTimeout(resolve, delayMs));
      await route.fulfill({ json: makeUserSession(['client']) }).catch(() => {});
      return true;
    }
    if (path === '/api/catalog/games/jogo-qa') {
      await route.fulfill({ json: url.searchParams.get('part') === 'public' ? PUBLIC_DETAIL : AUTH_DETAIL });
      return true;
    }
    return false;
  });
}

test('logado com sessão lenta (>15 s) em página protegida não é mandado para /entrar', async ({ page }) => {
  await slowSession(page, 18_000);
  const answered = page.waitForResponse((response) => response.url().endsWith('/api/me/session'), { timeout: 45_000 });
  await page.goto('/perfil');
  await page.waitForTimeout(16_500);
  await expect(page).toHaveURL(/\/perfil$/);
  await answered;
  await page.waitForTimeout(1_000);
  await expect(page).toHaveURL(/\/perfil$/);
});

test('detalhe do jogo: erro por demora some sozinho quando a resposta chega', async ({ page }) => {
  await slowSession(page, 18_000);
  await page.goto('/jogos/jogo-qa');
  await expect(page.getByRole('button', { name: 'Tentar novamente' })).toBeVisible({ timeout: 17_500 });
  await expect(page.getByRole('button', { name: 'Favorito' })).toHaveAttribute('aria-pressed', 'true', { timeout: 15_000 });
});

test('depois do erro, a volta da conexão refaz a checagem uma vez (sem laço)', async ({ page }) => {
  let fail = true;
  let sessionCalls = 0;
  await installMockApi(page, { authenticated: false }, async ({ route, path }) => {
    if (path === '/api/maintenance') {
      await route.fulfill({ json: { state: 'off' } });
      return true;
    }
    if (path === '/api/me/session') {
      sessionCalls += 1;
      await route.fulfill(fail ? { status: 500, json: { detail: 'Erro temporário.' } } : { json: makeUserSession(['client']) });
      return true;
    }
    if (path === '/api/catalog/games/jogo-qa') {
      await route.fulfill({ json: AUTH_DETAIL });
      return true;
    }
    return false;
  });

  await page.goto('/jogos/jogo-qa');
  await expect(page.getByRole('button', { name: 'Tentar novamente' })).toBeVisible();
  await page.waitForTimeout(3_000);
  const before = sessionCalls;
  await page.waitForTimeout(3_000);
  expect(sessionCalls).toBe(before);

  fail = false;
  await page.evaluate(() => window.dispatchEvent(new Event('online')));
  await expect(page.getByRole('button', { name: 'Favorito' })).toHaveAttribute('aria-pressed', 'true');
  expect(sessionCalls).toBe(before + 1);
});
