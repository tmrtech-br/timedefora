// Card 503 — A23 (calendário abre em "agora" e detalhe no toque), A29 ("Precisa de atenção" leva à lista),
// O9 (calendário do proprietário) e O11 (abas roláveis). API sempre mockada.
import { expect, type Page, test } from '@playwright/test';
import { installMockApi, makeUserSession } from './fixtures/mockApi';

const NOW = new Date('2026-12-15T18:00:00-03:00');
const cal = { consoles: [{ id: 'c1', code: 'PS5-1', name: 'Sala 1', status: 'online', is_published: true }],
  events: [{ id: 'e1', console_id: 'c1', starts_at: '2026-12-15T17:00:00-03:00', ends_at: '2026-12-15T19:00:00-03:00', title: 'Jogo Teste', kind: 'reservation', status: 'confirmed' }] };

async function open(page: Page, url: string, data: Record<string, unknown>, roles = ['superadmin']) {
  await installMockApi(page, makeUserSession(roles), async ({ route, path }) => {
    const key = Object.keys(data).find((k) => path.endsWith(k));
    if (!key) return false;
    await route.fulfill({ json: data[key] });
    return true;
  });
  await page.goto(url);
}

test('A23: no celular o calendário abre em "agora" e o toque mostra o detalhe', async ({ page }) => {
  await page.clock.setFixedTime(NOW);
  await page.setViewportSize({ width: 390, height: 800 });
  await open(page, '/admin/agenda', { '/admin/calendar': cal, '/admin/games': [], '/admin/consoles': [], '/admin/assignments': [], '/admin/blackouts': [] });
  await expect.poll(() => page.locator('.cal2-now').evaluate((el) => { const x = el.getBoundingClientRect().left; return x > 0 && x < window.innerWidth; })).toBe(true);
  await expect(page.getByText(/passe o mouse/i)).toHaveCount(0);
  await page.getByRole('listitem', { name: /Reserva: Jogo Teste/ }).click();
  await expect(page.locator('.cal2-picked')).toContainText('Sala 1 · Reserva: Jogo Teste · 17:00–19:00');
});

const overview = { period: '2026-12', view: 'real', kpis: { payments_pending: 1, incidents_open: 1, deliveries_failed: 2, reservations_needing_resolution: 3, cancellation_requests_open: 1, queue_waiting: 0, consoles_maintenance: 0 }, daily: [], alerts: [], utilization_month: [], top_games_month: [] };

test('A29: itens de "Precisa de atenção" levam à lista filtrada', async ({ page }) => {
  await page.clock.setFixedTime(NOW);
  const seen: string[] = [];
  page.on('request', (r) => seen.push(r.url()));
  await open(page, '/admin', { '/health': { payments_simulated: false }, '/admin/overview': overview, '/admin/reservations': [], '/admin/cancellation-requests': [] });
  await expect(page.getByRole('link', { name: /Pagamentos pendentes/ })).toHaveAttribute('href', '/admin/financeiro?situacao=pendentes&view=real');
  await expect(page.getByRole('link', { name: /E-mails com falha/ })).toHaveAttribute('href', '/admin/notificacoes?status=failed');
  await page.getByRole('link', { name: /Reservas em resolução/ }).click();
  await expect(page).toHaveURL(/status=needs_resolution/);
  await expect(page.getByLabel('Status', { exact: true })).toHaveValue('needs_resolution');
  expect(seen.some((u) => u.includes('/admin/reservations?status=needs_resolution'))).toBe(true);
});

test('A29: pendentes e falhas chegam filtrados', async ({ page }) => {
  const payment = (id: string, status: string) => ({ id, status, amount_cents: 1000, username: id, reservation_code: id, method: 'pix', provider: 'mercadopago', created_at: '2026-12-01T12:00:00Z', refunded_cents: 0 });
  await open(page, '/admin/financeiro?situacao=pendentes&view=test', { '/admin/payments': [payment('pendente_1', 'pending'), payment('aprovado_1', 'approved')], '/admin/refunds': [], '/admin/reports/summary': { daily: [], payments_by_status: [], revenue_by_game: [], revenue_by_console: [], revenue_by_provider: [], gross_cents: 0, refunds_cents: 0, net_cents: 0, chargebacks: 0, minutes_played: 0, sessions: 0, no_shows: 0 } });
  await expect(page.getByRole('cell', { name: 'pendente_1' }).first()).toBeVisible();
  await expect(page.getByRole('cell', { name: 'aprovado_1' })).toHaveCount(0);
  await expect(page.getByRole('link', { name: 'Ver todos' })).toBeVisible();
});

test('O11: no celular as abas do proprietário ficam em uma linha', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 800 });
  await open(page, '/proprietario#ajuda', { '/owner/program-terms': { is_owner: true, accepted_at: '2026-11-01T00:00:00Z' } }, ['owner', 'client']);
  const tabs = page.getByRole('navigation', { name: 'Menu do proprietário' });
  await expect(tabs.locator('[aria-current]')).toBeInViewport();
  const tops = await tabs.locator('a').evaluateAll((links) => new Set(links.map((a) => Math.round(a.getBoundingClientRect().top))).size);
  expect(tops).toBe(1);
});

test('A29: operador vê a contagem, sem link para tela que não abre', async ({ page }) => {
  await page.clock.setFixedTime(NOW);
  await open(page, '/admin', { '/health': { payments_simulated: false }, '/admin/overview': overview, '/admin/reservations': [] }, ['operator']);
  await expect(page.getByRole('link', { name: /Reservas em resolução/ })).toBeVisible();
  await expect(page.getByText('E-mails com falha')).toBeVisible();
  await expect(page.getByRole('link', { name: /Pagamentos pendentes|E-mails com falha/ })).toHaveCount(0);
});
