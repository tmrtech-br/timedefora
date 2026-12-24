import { expect, test, type Page } from '@playwright/test';
import { installMockApi, makeUserSession } from './fixtures/mockApi';
import { assertNotProduction } from './helpers/env';

// Card 506: o cartão de nível 2 fica ao menos 500 ms, mesmo quando a resposta chega logo depois de ele aparecer. Tudo mockado.
test.beforeEach(() => assertNotProduction('card506-nivel2-minimo'));

const at = (minutes: number) => new Date(Date.now() + minutes * 60_000).toISOString();
const late = () => new Promise((resolve) => setTimeout(resolve, 450));

async function shownFor(page: Page, path: string, message: string) {
  await page.addInitScript((text) => {
    const w = window as unknown as { cardOn?: number; cardMs?: number };
    new MutationObserver(() => {
      const on = !!document.body?.textContent?.includes(text);
      if (on && w.cardOn === undefined) w.cardOn = performance.now();
      if (!on && w.cardOn !== undefined && w.cardMs === undefined) w.cardMs = performance.now() - w.cardOn;
    }).observe(document, { childList: true, subtree: true, characterData: true });
  }, message);
  await page.goto(path);
  await page.waitForFunction(() => (window as unknown as { cardMs?: number }).cardMs !== undefined);
  return page.evaluate(() => (window as unknown as { cardMs: number }).cardMs);
}

test('sala de espera: cartão não pisca', async ({ page }) => {
  const room = { id: 'sala', code: 'LP-1', status: 'confirmed', mode: 'scheduled', minutes: 60, starts_at: at(90), ends_at: at(150),
    server_time: at(0), seconds_to_start: 5400, can_join: false, console_ready: false, total_cents: 2400, discount_cents: 0,
    game: { title: 'Jogo', slug: 'jogo', cover_url: null }, console_name: 'PS5', console_id: 'c1', allocation_policy: '',
    public_queue: [], session: null, cancellation_request: null };
  await installMockApi(page, makeUserSession(), async ({ route, path }) => {
    if (path !== '/api/reservations/sala/waiting-room') return false;
    await late();
    await route.fulfill({ json: room });
    return true;
  });
  expect(await shownFor(page, '/sessoes/sala', 'Carregando os dados da reserva…')).toBeGreaterThanOrEqual(450);
});

test('disponibilidade do jogo: cartão não pisca', async ({ page }) => {
  const game = { id: 'game', title: 'Jogo', status: 'available', status_label: 'Disponível', platforms: [], genres: [],
    rate_cents_per_minute: 100, min_minutes: 1, max_minutes: 120, packages: [], cancellation_accepted: true,
    availability: { server_time: at(0), consoles: [] } };
  await installMockApi(page, makeUserSession(), async ({ route, path }) => {
    if (path !== '/api/catalog/games/jogo') return false;
    await late();
    await route.fulfill({ json: game });
    return true;
  });
  expect(await shownFor(page, '/jogos/jogo', 'Carregando disponibilidade e fila…')).toBeGreaterThanOrEqual(450);
});

test('abrir o jogo: cartão não pisca', async ({ page }) => {
  const session = { id: 'jogo', status: 'active', game: 'Jogo', console: 'PS5', remaining_seconds: 3600, server_time: at(0),
    contract_ends_at: at(60), input_device: 'gamepad', simulated: true, metrics: null, end_reason: null };
  await installMockApi(page, makeUserSession(), async ({ route, path }) => {
    if (path !== '/api/sessions/jogo') return false;
    await late();
    await route.fulfill({ json: session });
    return true;
  });
  expect(await shownFor(page, '/jogar/jogo', 'Carregando a sessão…')).toBeGreaterThanOrEqual(450);
});
