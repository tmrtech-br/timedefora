// Card 503 — A5 (listas com contagem e páginas), A9 (Jogos e Usuários sem rolagem interna) e
// A8 (filtro por data, busca e ordenação em Reservas e Consoles). API sempre mockada.
import { expect, type Page, test } from '@playwright/test';
import { installMockApi, makeUserSession } from './fixtures/mockApi';

const reservation = (i: number) => ({ id: `r${i}`, code: `TDF-${String(i).padStart(3, '0')}`, username: `jogador_${i}`, game_title: 'Jogo', console_name: 'Sala 1',
  starts_at: `2026-12-${String(1 + (i % 20)).padStart(2, '0')}T15:00:00Z`, ends_at: `2026-12-${String(1 + (i % 20)).padStart(2, '0')}T16:00:00Z`, total_cents: 1000, status: 'completed' });
const console_ = (id: string, name: string, created_at: string) => ({ id, code: `C-${id}`, name, model: 'CFI', platform_code: 'PS5', status: 'online', is_published: true, connection: {}, created_at });

async function open(page: Page, url: string, data: Record<string, unknown>, seen: string[] = []) {
  await installMockApi(page, makeUserSession(['superadmin']), async ({ route, path, url: requested }) => {
    seen.push(`${path}${requested.search}`);
    const key = Object.keys(data).find((k) => path.endsWith(k));
    if (!key) return false;
    const body = data[key];
    await route.fulfill({ json: typeof body === 'function' ? body(requested) : body });
    return true;
  });
  await page.goto(url);
}

test('A5: reservas mostram total e páginas pedidas ao servidor', async ({ page }) => {
  const seen: string[] = [];
  const all = Array.from({ length: 45 }, (_, i) => reservation(i + 1));
  await open(page, '/admin/reservas', { '/admin/reservations': (u: URL) => { const offset = Number(u.searchParams.get('offset')); return { items: all.slice(offset, offset + 20), total: all.length }; } }, seen);
  const pager = page.getByRole('navigation', { name: 'Páginas da lista' });
  await expect(pager).toContainText('1–20 de 45');
  await pager.getByRole('button', { name: 'Próxima' }).click();
  await expect(pager).toContainText('21–40 de 45');
  await expect(page.getByRole('cell', { name: 'TDF-021' })).toBeVisible();
  expect(seen.some((s) => s.includes('paged=true') && s.includes('offset=20'))).toBe(true);
});

test('A5: API antiga (lista cortada) pagina na tela e avisa do corte', async ({ page }) => {
  await open(page, '/admin/reservas', { '/admin/reservations': Array.from({ length: 100 }, (_, i) => reservation(i + 1)) });
  const pager = page.getByRole('navigation', { name: 'Páginas da lista' });
  await expect(pager).toContainText('1–20 de 100 mais recentes');
  await expect(pager).toContainText('Há registros mais antigos fora desta lista');
});

test('A8: reservas ordenam pela coluna e filtram por data no servidor', async ({ page }) => {
  const seen: string[] = [];
  await open(page, '/admin/reservas', { '/admin/reservations': { items: [reservation(1)], total: 1 } }, seen);
  await page.getByRole('button', { name: /^Jogador/ }).click();
  await expect.poll(() => seen.some((s) => s.includes('sort=username&direction=asc'))).toBe(true);
  await page.getByRole('textbox', { name: 'Reservas a partir de' }).fill('05/12/2026');
  await expect.poll(() => seen.some((s) => s.includes('date_from=2026-12-05'))).toBe(true);
});

test('A8: consoles buscam, filtram por data e ordenam', async ({ page }) => {
  await open(page, '/admin/consoles', { '/admin/consoles': [console_('1', 'Zeta', '2026-11-01T12:00:00Z'), console_('2', 'Alfa', '2026-12-10T12:00:00Z')] });
  const names = page.locator('.consoles-grid tbody tr td:first-child');
  await expect(names).toHaveText(['Alfa', 'Zeta']);
  await page.getByRole('button', { name: /^Nome/ }).click();
  await expect(names).toHaveText(['Zeta', 'Alfa']);
  await page.getByLabel('Buscar console').fill('alf');
  await expect(names).toHaveText(['Alfa']);
  await page.getByLabel('Buscar console').fill('');
  await page.getByRole('textbox', { name: 'Cadastrado até' }).fill('30/11/2026');
  await expect(names).toHaveText(['Zeta']);
});

test('A8: no celular a ordem é escolhida em lista suspensa', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 800 });
  await open(page, '/admin/consoles', { '/admin/consoles': [console_('1', 'Zeta', '2026-11-01T12:00:00Z'), console_('2', 'Alfa', '2026-12-10T12:00:00Z')] });
  await page.getByLabel('Ordenar por').selectOption('name:desc');
  await expect(page.locator('.consoles-grid tbody tr').first()).toContainText('Zeta');
});

const users = Array.from({ length: 45 }, (_, i) => ({ id: `u${i}`, full_name: `Pessoa ${i}`, username: `pessoa_${i}`, email: `p${i}@teste.local`, status: 'active', roles: ['client'], created_at: '2026-11-01T00:00:00Z' }));
const games = Array.from({ length: 45 }, (_, i) => ({ id: `g${i}`, slug: `jogo-${i}`, title: `Jogo ${String(i).padStart(2, '0')}`, status: 'published', commercial_license_status: 'authorized', platform_codes: ['PS5'], genres: [], console_names: [], owner_names: [] }));

for (const [name, size, url, data] of [['usuários', 5, '/admin/usuarios', { '/admin/users': users, '/admin/permission-profiles': { profiles: [], catalog: [] } }], ['jogos', 20, '/admin/jogos', { '/admin/games': games }]] as const) {
  test(`A9: ${name} em páginas, sem rolagem interna`, async ({ page }) => {
    await open(page, url, data);
    const pager = page.getByRole('navigation', { name: 'Páginas da lista' }).first();
    await expect(pager).toContainText(`1–${size} de 45`);
    const grid = page.locator('.scrollable-grid').first();
    await expect.poll(() => grid.evaluate((el) => el.scrollHeight - el.clientHeight)).toBeLessThanOrEqual(1);
    await pager.getByRole('button', { name: 'Próxima' }).click();
    await expect(pager).toContainText(`${size + 1}–${size * 2} de 45`);
  });
}

test('A5: auditoria mostra uma página e exporta buscando tudo', async ({ page }) => {
  const seen: string[] = [];
  const row = (i: number) => ({ id: i, created_at: '2026-12-01T12:00:00Z', actor_username: 'qa', action: 'user.update', entity: 'users', entity_id: String(i), changed_fields: [] });
  await open(page, '/admin/auditoria', { '/admin/audit': (u: URL) => u.searchParams.get('paged') ? { items: Array.from({ length: 20 }, (_, i) => row(i)), total: 640 } : [row(1)] }, seen);
  await expect(page.getByRole('navigation', { name: 'Páginas da lista' })).toContainText('1–20 de 640');
  const download = page.waitForEvent('download');
  await page.getByRole('button', { name: /Excel/ }).click();
  await download;
  expect(seen.some((s) => s.startsWith('/api/admin/audit?limit=1000') || s.includes('admin/audit?limit=1000'))).toBe(true);
});

test('A8: com a API antiga, data e ordem valem para a lista inteira, não só para a página', async ({ page }) => {
  const all = Array.from({ length: 45 }, (_, i) => reservation(i + 1));
  all[30] = { ...all[30], starts_at: '2026-11-05T15:00:00Z', ends_at: '2026-11-05T16:00:00Z' };
  all[40] = { ...all[40], total_cents: 9900 };
  await open(page, '/admin/reservas', { '/admin/reservations': all });
  await page.getByRole('button', { name: /^Total/ }).click();
  await page.getByRole('button', { name: /^Total/ }).click();
  await expect(page.locator('tbody tr').first()).toContainText('TDF-041');
  await page.getByRole('textbox', { name: 'Reservas até' }).fill('06/11/2026');
  await expect(page.getByRole('cell', { name: 'TDF-031' })).toBeVisible();
  await expect(page.getByRole('navigation', { name: 'Páginas da lista' })).toContainText('1–1 de 1');
});

test('A8: com a API antiga cortada, filtro sem resultado continua avisando do corte', async ({ page }) => {
  await open(page, '/admin/reservas', { '/admin/reservations': Array.from({ length: 100 }, (_, i) => reservation(i + 1)) });
  await page.getByRole('textbox', { name: 'Reservas até' }).fill('06/11/2026');
  await expect(page.getByText('Nenhum registro encontrado.').first()).toBeVisible();
  await expect(page.getByText(/Há registros mais antigos fora desta lista/)).toBeVisible();
});

const payment = (i: number, status = 'approved') => ({ id: `p${i}`, status, amount_cents: 1000, username: `pagador_${i}`, reservation_code: `PG-${i}`, method: 'pix', provider: 'mercadopago', created_at: '2026-12-01T12:00:00Z', refunded_cents: 0 });
const summary = { daily: [], payments_by_status: [], revenue_by_game: [], revenue_by_console: [], revenue_by_provider: [], gross_cents: 0, refunds_cents: 0, net_cents: 0, chargebacks: 0, minutes_played: 0, sessions: 0, no_shows: 0 };

test('A29: "só pendentes" vale para a lista inteira com a API antiga', async ({ page }) => {
  const all = Array.from({ length: 45 }, (_, i) => payment(i + 1, i === 40 ? 'pending' : 'approved'));
  await open(page, '/admin/financeiro?situacao=pendentes&view=test', { '/admin/payments': all, '/admin/refunds': [], '/admin/reports/summary': summary });
  await expect(page.getByRole('cell', { name: 'pagador_41' }).first()).toBeVisible();
  await expect(page.getByRole('cell', { name: 'pagador_1', exact: true })).toHaveCount(0);
});

test('A29: "só pendentes" é pedido ao servidor, que pagina o resultado', async ({ page }) => {
  const seen: string[] = [];
  await open(page, '/admin/financeiro?situacao=pendentes&view=test', { '/admin/payments': { items: [payment(1, 'pending')], total: 31 }, '/admin/refunds': { items: [], total: 0 }, '/admin/reports/summary': summary }, seen);
  await expect(page.getByRole('navigation', { name: 'Páginas da lista' })).toContainText('1–20 de 31');
  expect(seen.some((s) => s.includes('admin/payments?view=test&pending=true&paged=true'))).toBe(true);
});
