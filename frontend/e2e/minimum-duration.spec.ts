import { continueOwnerRegistration } from './helpers/ownerActions';
import { expect, test, type Page } from '@playwright/test';
import { payoutReady } from './helpers/payout';

const MESSAGE = 'A duração mínima é de 10 minutos.';

async function mockGame(page: Page) {
  await page.clock.install({ time: new Date('2026-12-07T07:00:00-03:00') });
  await page.route('**/api/**', (route) => {
    const url = new URL(route.request().url());
    const reply = (json: unknown) => route.fulfill({ json });
    if (url.pathname === '/api/me/session') return reply({ authenticated: true, user: { id: 'u', username: 'qa', roles: ['client'], email_verified: true, adult_confirmed: true } });
    if (url.pathname === '/api/catalog/games/minimo/quote') {
      if (url.searchParams.has('duration_limit')) return reply({ start_at: url.searchParams.get('start_at'), max_minutes: 60 });
      return reply({ available: true, price_cents: 1000 });
    }
    if (url.pathname === '/api/catalog/games/minimo') return reply({
      id: 'game', title: 'Jogo mínimo', status: 'available', status_label: 'Disponível', platforms: [], genres: [],
      rate_cents_per_minute: 100, min_minutes: 1, max_minutes: 120, packages: [],
      availability: { server_time: '2026-12-07T07:00:00-03:00', consoles: [{
        console_id: 'console', console_name: 'Console', messages: [], queue: [], queue_size: 0, packages: [], queue_max_minutes: 120,
        scheduled_windows: [{ starts_at: '2026-12-07T08:00:00-03:00', ends_at: '2026-12-07T12:00:00-03:00' }],
      }] },
    });
    return reply({});
  });
  await page.goto('/jogos/minimo');
}

test('minutos: nove bloqueia a reserva e dez libera', async ({ page }) => {
  await mockGame(page);
  await page.getByRole('radio', { name: /Informar minutos/ }).check();
  const input = page.getByLabel('Quantidade de minutos');
  await expect(input).toHaveAttribute('min', '10');
  await input.fill('9');
  await expect(page.getByText(MESSAGE)).toBeVisible();
  await expect(page.getByRole('button', { name: 'Reservar e ir para o pagamento' })).toBeDisabled();
  await input.fill('10');
  await page.clock.runFor(250);
  await expect(page.getByText(MESSAGE)).toHaveCount(0);
  await expect(page.getByRole('button', { name: 'Reservar e ir para o pagamento' })).toBeEnabled();
});

test('início/fim digitados: nove bloqueia a reserva e dez libera', async ({ page }) => {
  await mockGame(page);
  await page.getByRole('radio', { name: /Digitar início e fim/ }).check();
  await page.getByLabel('Data inicial', { exact: true }).fill('07122026');
  await page.getByLabel('Hora inicial', { exact: true }).fill('08:00');
  await page.getByLabel('Data final', { exact: true }).fill('07122026');
  const end = page.getByLabel('Hora final', { exact: true });
  await expect(end).toHaveAttribute('min', '08:10');
  await end.fill('08:09');
  await expect(page.getByText(MESSAGE)).toBeVisible();
  await expect(page.getByRole('button', { name: 'Reservar e ir para o pagamento' })).toBeDisabled();
  await end.fill('08:10');
  await page.clock.runFor(250);
  await expect(page.getByText(MESSAGE)).toHaveCount(0);
  await expect(page.getByRole('button', { name: 'Reservar e ir para o pagamento' })).toBeEnabled();
});

test('cadastro do proprietário: mínimo nove não envia, dez salva', async ({ page }) => {
  let saved: Record<string, unknown> | undefined;
  await page.addInitScript(() => localStorage.setItem('lp-owner-registration:owner', JSON.stringify({
    console: { version: 2, step: 5, furthest: 5, fields: {} },
  })));
  await page.route('**/api/**', (route) => {
    const request = route.request();
    const path = new URL(request.url()).pathname;
    const reply = (json: unknown) => route.fulfill({ json });
    if (path === '/api/me/session') return reply({ authenticated: true, user: { id: 'owner', username: 'dono', roles: ['owner'], email_verified: true } });
    if (path === '/api/owner/program-terms') return reply({ accepted_at: new Date().toISOString(), is_owner: true });
    if (path === '/api/owner/consoles') return reply([{ id: 'console', code: 'PS4-01', name: 'Console', platform_code: 'PS4', review_status: 'draft', pending: {} }]);
    if (path.endsWith('/review')) return reply({ status: 'draft', setup: { connection: true, psn: true, games: true, price: false, availability: false }, missing: [], pending: {} });
    if (path.endsWith('/availability')) {
      if (request.method() === 'PUT') saved = request.postDataJSON();
      return reply(saved ?? null);
    }
    return reply([]);
  });
  await payoutReady(page);
  await page.goto('/proprietario#cadastro');
  await continueOwnerRegistration(page);
  await page.getByRole('navigation', { name: 'Etapas do cadastro' }).getByRole('button', { name: /Preço/ }).click();
  const minimum = page.getByLabel('Sessão mínima (min) *', { exact: true });
  await expect(minimum).toHaveAttribute('min', '10');
  await minimum.fill('9');
  await expect(page.getByText(MESSAGE)).toBeVisible();
  await page.getByRole('button', { name: 'Salvar preço', exact: true }).click();
  expect(saved).toBeUndefined();
  await minimum.fill('10');
  await page.getByRole('button', { name: 'Salvar preço', exact: true }).click();
  await expect.poll(() => saved?.min_minutes).toBe(10);
});
