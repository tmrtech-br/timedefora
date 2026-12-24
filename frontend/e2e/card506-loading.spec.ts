import { expect, test, type Page } from '@playwright/test';

/** Card 506: bloqueio total só na ação crítica, sem duplo envio; ação rápida não pisca. */
const user = { authenticated: true, user: { id: 'u', username: 'qa', roles: ['client'], email_verified: true, adult_confirmed: true } };
const sleep = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms));
const at = (hours: number) => new Date(Date.now() + hours * 3_600_000).toISOString();

async function shots(page: Page, name: string) {
  if (!process.env.CARD506_SHOTS) return;
  for (const width of [1440, 820, 390]) {
    await page.setViewportSize({ width, height: 844 });
    await page.screenshot({ path: `${process.env.CARD506_SHOTS}/card506-${name}-${width}.png` });
  }
}

async function openCheckout(page: Page, delayMs: number) {
  const posts: string[] = [];
  await page.route('**/api/**', async (route) => {
    const path = new URL(route.request().url()).pathname;
    if (path === '/api/me/session') return route.fulfill({ json: user });
    if (path === '/api/reservations/r1') return route.fulfill({ json: {
      id: 'r1', code: 'LP-1', status: 'pending_payment', mode: 'scheduled', minutes: 60, starts_at: at(3), ends_at: at(4),
      price_cents: 2500, discount_cents: 0, total_cents: 2500, hold_expires_at: at(1), server_time: at(0),
      game: { title: 'Jogo', slug: 'jogo', cover_url: null }, console_name: 'PS5-01', payment: null,
    } });
    if (path === '/api/reservations/r1/checkout') {
      posts.push(route.request().method());
      await sleep(delayMs);
      return route.fulfill({ status: 422, json: { code: 'x', detail: 'Falha simulada.' } });
    }
    return route.fulfill({ json: {} });
  });
  await page.goto('/checkout/r1');
  return posts;
}

test('Pagar com Pix bloqueia a tela enquanto gera a cobrança e envia uma vez só', async ({ page }) => {
  await page.emulateMedia({ reducedMotion: 'reduce' });
  const posts = await openCheckout(page, 10_000);
  await page.getByRole('button', { name: 'Pagar com Pix' }).dblclick();
  const dialog = page.getByRole('dialog', { name: 'Iniciando o pagamento' });
  await expect(dialog).toContainText('Gerando a cobrança Pix…');
  await expect(dialog.getByRole('button')).toHaveCount(0);
  for (let i = 0; i < 5; i += 1) await page.keyboard.press('Escape');
  await expect(dialog).toBeVisible();
  await shots(page, 'pagar');
  await expect(dialog).toContainText('Está demorando mais que o normal. Aguarde e não feche esta página.', { timeout: 12_000 });
  await expect(dialog).toHaveCount(0);
  expect(posts).toEqual(['POST']);
});

test('requisição travada: a tela é liberada aos 30 s, sem reenviar nem cancelar', async ({ page }) => {
  await page.clock.install();
  const posts = await openCheckout(page, 45_000);
  await page.getByRole('button', { name: 'Pagar com Pix' }).click();
  const dialog = page.getByRole('dialog', { name: 'Iniciando o pagamento' });
  await page.clock.runFor(1_000);
  await expect(dialog).toBeVisible();
  await page.clock.runFor(30_000);
  await expect(dialog).toHaveCount(0);
  await expect(page.getByText('Confira em Minhas sessões antes de pagar de novo.')).toBeVisible();
  await expect(page.getByRole('link', { name: 'Ver minhas sessões' })).toBeVisible();
  await expect(page.getByRole('button', { name: 'Pagar com Pix' })).toBeDisabled();
  await shots(page, 'liberado');
  expect(posts).toEqual(['POST']);
});

test('resposta rápida não mostra o bloqueio', async ({ page }) => {
  await openCheckout(page, 0);
  await page.evaluate(() => {
    const seen = window as unknown as { dialogs: number };
    seen.dialogs = 0;
    new MutationObserver(() => { if (document.querySelector('dialog[aria-label="Iniciando o pagamento"]')) seen.dialogs += 1; })
      .observe(document.body, { childList: true, subtree: true });
  });
  await page.getByRole('button', { name: 'Pagar com Pix' }).click();
  await expect(page.getByText('Falha simulada.')).toBeVisible();
  await page.waitForTimeout(600);
  expect(await page.evaluate(() => (window as unknown as { dialogs: number }).dialogs)).toBe(0);
});

for (const mode of ['queue', 'scheduled'] as const) test(`Reservar (${mode}): aviso do nível certo enquanto cria a reserva, uma vez só`, async ({ page }) => {
  let posts = 0;
  const day = at(48).slice(0, 10);
  await page.route('**/api/**', async (route) => {
    const url = new URL(route.request().url());
    if (url.pathname === '/api/me/session') return route.fulfill({ json: user });
    if (url.pathname === '/api/catalog/games/jogo/quote') return route.fulfill({ json: url.searchParams.has('duration_limit')
      ? { start_at: url.searchParams.get('start_at'), max_minutes: 60 } : { available: true, price_cents: 1000, start_at: `${day}T12:00:00Z` } });
    if (url.pathname === '/api/catalog/games/jogo') return route.fulfill({ json: {
      id: 'game', title: 'Jogo', status: 'available', status_label: 'Disponível', platforms: [], genres: [],
      rate_cents_per_minute: 100, min_minutes: 1, max_minutes: 120, packages: [], cancellation_accepted: true,
      availability: { server_time: `${day}T10:00:00Z`, consoles: [{ console_id: 'c', console_name: 'Console', messages: [], queue: [], queue_size: 0,
        packages: [], queue_max_minutes: 120, scheduled_windows: [{ starts_at: `${day}T11:00:00Z`, ends_at: `${day}T15:00:00Z` }] }] },
    } });
    if (url.pathname === '/api/reservations') {
      posts += 1;
      await sleep(3_000);
      return route.fulfill({ status: 422, json: { code: 'x', detail: 'Falha simulada.' } });
    }
    return route.fulfill({ json: {} });
  });
  await page.goto('/jogos/jogo');
  if (mode === 'queue') await page.getByRole('button', { name: '30 min', exact: true }).click();
  else {
    await page.getByRole('radio', { name: /Digitar início e fim/ }).check();
    const group = page.getByRole('group', { name: 'Digitar início e fim' });
    const date = day.split('-').reverse().join('/');
    await group.getByLabel('Data inicial', { exact: true }).fill(date);
    await group.getByLabel('Hora inicial').fill('09:00');
    await group.getByLabel('Data final', { exact: true }).fill(date);
    await group.getByLabel('Hora final').fill('09:30');
  }
  await page.getByRole('button', { name: 'Reservar e ir para o pagamento' }).click();
  // Entrar na fila é nível 2 (cartão que não bloqueia); confirmar horário marcado é nível 3.
  const dialog = page.getByRole('dialog', { name: 'Confirmando a reserva' });
  const notice = mode === 'queue' ? page.getByText('Colocando você na fila…') : dialog.getByText('Criando sua reserva…');
  await expect(notice).toBeVisible();
  if (mode === 'queue') {
    await expect(page.getByText('Entrando na fila', { exact: true })).toBeVisible();
    await expect(dialog).toHaveCount(0);
  }
  await shots(page, `reservar-${mode}`);
  await expect(notice).toHaveCount(0);
  await expect(page.getByText('Falha simulada.')).toBeVisible();
  expect(posts).toBe(1);
});

test('nível 2: filas lentas mostram o cartão central sem bloquear a tela', async ({ page }) => {
  await page.route('**/api/**', async (route) => {
    const path = new URL(route.request().url()).pathname;
    if (path === '/api/me/session') return route.fulfill({ json: user });
    if (path === '/api/me/queues') {
      await sleep(4000);
      return route.fulfill({ json: [] });
    }
    return route.fulfill({ json: {} });
  });
  await page.goto('/minhas-filas');
  const card = page.getByText('Carregando suas filas…');
  await expect(card).toBeVisible();
  await expect(page.locator('dialog[open]')).toHaveCount(0);
  await expect(card).toBeHidden({ timeout: 15_000 });
  await expect(page.getByText('Você não está em nenhuma fila.')).toBeVisible();
});

test('desistência em curso: a outra reserva fica desabilitada, sem segundo envio', async ({ page }) => {
  let posts = 0;
  const reservation = (id: string, hours: number) => ({
    id, code: `LP-${id}`, status: 'pending_payment', mode: 'scheduled', minutes: 60, starts_at: at(hours), ends_at: at(hours + 1),
    price_cents: 2500, discount_cents: 0, total_cents: 2500, console_name: 'PS5-01', game: { title: 'Jogo', slug: 'jogo', cover_url: null },
  });
  await page.route('**/api/**', async (route) => {
    const path = new URL(route.request().url()).pathname;
    if (path === '/api/me/session') return route.fulfill({ json: user });
    if (path === '/api/me/reservations') return route.fulfill({ json: [reservation('1', 3), reservation('2', 6)] });
    if (path.endsWith('/cancel')) {
      posts += 1;
      await sleep(4000);
      return route.fulfill({ json: {} });
    }
    return route.fulfill({ json: {} });
  });
  await page.goto('/sessoes');
  await page.getByRole('button', { name: 'Ações da reserva LP-1' }).click();
  await page.getByRole('menuitem', { name: 'Desistir' }).click();
  await page.getByRole('button', { name: 'Desistir da reserva' }).click();
  await page.getByRole('button', { name: 'Ações da reserva LP-2' }).click();
  await expect(page.getByRole('menuitem', { name: 'Desistir (aguarde o cancelamento)' })).toBeDisabled();
  expect(posts).toBe(1);
});
