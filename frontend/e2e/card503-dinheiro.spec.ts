// Card 503 — A1 (abre na origem em uso), A2 (operador sem Financeiro não vê dinheiro) e A4 (sempre com
// centavos). Só exibição; API sempre mockada.
import { expect, type Page, test } from '@playwright/test';
import { installMockApi, makeUserSession } from './fixtures/mockApi';

const kpis = { revenue_month: 3600, revenue_today: 0, minutes_sold_month: 60, users_total: 1, users_online: 1, sessions_active: 0, queue_waiting: 0, consoles_total: 1, consoles_available: 1, consoles_busy: 0, consoles_maintenance: 0, consoles_offline: 0, payments_pending: 0, incidents_open: 0, deliveries_failed: 0, reservations_needing_resolution: 0, cancellation_requests_open: 0 };
const summary = { daily: [], payments_by_status: [], revenue_by_game: [], revenue_by_console: [], revenue_by_provider: [], gross_cents: 3600, refunds_cents: 0, net_cents: 3600, chargebacks: 0, minutes_played: 0, sessions: 1, no_shows: 0 };

async function open(page: Page, url: string, { roles = ['admin'], simulated = true } = {}) {
  const seen: string[] = [];
  await installMockApi(page, makeUserSession(roles), async ({ route, path, url: requested }) => {
    seen.push(`${path}${requested.search}`);
    let body: unknown;
    if (path.endsWith('/health')) body = { status: 'ok', database: true, payments_simulated: simulated };
    else if (path.endsWith('/admin/overview')) body = { period: requested.searchParams.get('month'), view: requested.searchParams.get('view'), kpis, daily: [], alerts: [], utilization_month: [], top_games_month: [{ title: 'Jogo', reservations: 1, revenue_cents: 3600 }] };
    else if (path.endsWith('/admin/reports/summary')) body = summary;
    else if (path.endsWith('/admin/payments') || path.endsWith('/admin/refunds')) body = [];
    else return false;
    await route.fulfill({ json: body });
    return true;
  });
  await page.goto(url);
  return seen;
}

for (const [url, api] of [['/admin', '/admin/overview'], ['/admin/financeiro', '/admin/payments']]) {
  test(`A1: ${url} abre em "Teste e simulação" com pagamentos reais desligados`, async ({ page }) => {
    const seen = await open(page, url);
    await expect(page.getByText('Pagamentos reais estão desligados')).toBeVisible();
    await expect.poll(() => seen.some((s) => s.includes(api) && s.includes('view=test'))).toBe(true);
    expect(seen.some((s) => s.includes(api) && s.includes('view=real'))).toBe(false);
  });
}

test('A1: com pagamentos reais ligados abre em "Pagamentos reais"', async ({ page }) => {
  const seen = await open(page, '/admin', { simulated: false });
  await expect.poll(() => seen.some((s) => s.includes('/admin/overview') && s.includes('view=real'))).toBe(true);
  await expect(page.getByText('Pagamentos reais estão desligados')).toHaveCount(0);
});

test('A2: operador não vê receita, ticket nem exportação', async ({ page }) => {
  await open(page, '/admin', { roles: ['operator'] });
  await expect(page.getByText('Tempo vendido')).toBeVisible();
  await expect(page.getByText(/R\$/)).toHaveCount(0);
  await expect(page.getByText('Ticket médio')).toHaveCount(0);
  await expect(page.getByRole('button', { name: /Excel|PDF/ })).toHaveCount(0);
  await expect(page.getByRole('button', { name: 'Receita' })).toHaveCount(0);
});

test('A2/A4: administrador vê a receita com centavos e pode exportar', async ({ page }) => {
  await open(page, '/admin');
  await expect(page.getByText(/R\$\s36,00/).first()).toBeVisible();
  await expect(page.getByRole('button', { name: /Excel/ })).toBeVisible();
});

const reservation = { id: 'r1', code: 'TDF-1', username: 'jogador', game_title: 'Jogo', console_name: 'Sala', starts_at: '2026-12-10T15:00:00Z', ends_at: '2026-12-10T16:00:00Z', total_cents: 3600, status: 'completed' };

for (const [who, roles, columns] of [['operador não vê', ['operator'], 0], ['administrador vê', ['admin'], 1]] as const) {
  test(`A2: ${who} o total das reservas`, async ({ page }) => {
    await installMockApi(page, makeUserSession([...roles]), async ({ route, path }) => {
      if (path.endsWith('/admin/reservations')) await route.fulfill({ json: [reservation] });
      else if (path.endsWith('/admin/cancellation-requests')) await route.fulfill({ json: [] });
      else return false;
      return true;
    });
    await page.goto('/admin/reservas');
    await expect(page.getByRole('cell', { name: 'TDF-1' })).toBeVisible();
    await expect(page.getByRole('columnheader', { name: 'Total' })).toHaveCount(columns);
    await expect(page.getByText(/R\$\s36,00/)).toHaveCount(columns);
  });
}

test('A1: os links CSV do Financeiro só aparecem com o período e a origem definidos', async ({ page }) => {
  let release = () => {};
  const wait = new Promise<void>((resolve) => { release = resolve; });
  await installMockApi(page, makeUserSession(['admin']), async ({ route, path }) => {
    if (path.endsWith('/health')) { await wait; await route.fulfill({ json: { payments_simulated: true } }); }
    else if (path.endsWith('/admin/reports/summary')) await route.fulfill({ json: summary });
    else if (path.endsWith('/admin/payments') || path.endsWith('/admin/refunds')) await route.fulfill({ json: [] });
    else return false;
    return true;
  });
  await page.goto('/admin/financeiro');
  await expect(page.getByRole('heading', { name: 'Reembolsos' })).toBeVisible();
  await expect(page.getByRole('link', { name: /\(CSV\)/ })).toHaveCount(0);
  release();
  await expect(page.getByRole('link', { name: 'Pagamentos (CSV)' })).toHaveAttribute('href', /date_from=.*view=test/);
});

test('A1: o ?view= do link vale sobre a origem automática', async ({ page }) => {
  const seen: string[] = [];
  await installMockApi(page, makeUserSession(['admin']), async ({ route, path, url }) => {
    seen.push(`${path}${url.search}`);
    if (path.endsWith('/health')) await route.fulfill({ json: { payments_simulated: true } });
    else if (path.endsWith('/admin/reports/summary')) await route.fulfill({ json: summary });
    else if (path.endsWith('/admin/payments') || path.endsWith('/admin/refunds')) await route.fulfill({ json: { items: [], total: 0 } });
    else return false;
    return true;
  });
  await page.goto('/admin/financeiro?view=real&situacao=pendentes');
  await expect(page.getByLabel('Origem dos relatórios')).toHaveValue('real');
  await expect.poll(() => seen.some((s) => s.includes('admin/payments?view=real&pending=true'))).toBe(true);
  expect(seen.filter((s) => s.includes('view=test'))).toEqual([]);
});
