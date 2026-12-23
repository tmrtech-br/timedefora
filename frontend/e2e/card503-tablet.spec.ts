import { expect, test, type Page } from '@playwright/test';
import { installMockApi, makeUserSession } from './fixtures/mockApi';

// Card 503, pacote 4 (A6, A7, A12): só API simulada, sem backend.
const review = { id: 's1', reservation_id: 'r1', reservation_code: 'LP-AAAAAA', owner_username: 'dono_com_nome_longo', game: 'Jogo', owner_cents: 1234, base_cents: 2000,
  status: 'held', version: 1, cause: 'x', hold_reason: 'Contestação do pagamento em análise pela equipe', origin: 'test', payout_status: null, can_release: true,
  release_block_reason: null, can_reject: true, reject_block_reason: null, session_ended_at: null, updated_at: '2026-12-20T12:00:00Z' };
const console_ = { id: 'c1', code: 'PS5-01', name: 'Console da sala', platform_code: 'PS5', status: 'available', is_published: true, model: 'CFI-1214A', serial_number: null,
  location: '', description: '', connection: { method: 'remote_play_native', method_label: 'PlayStation Remote Play', enabled: true } };
const audit = { id: 1, occurred_at: '2026-12-20T12:00:00Z', source: 'db_trigger', action: 'UPDATE', table_name: 'consoles', record_id: 'abcdef123456', actor_username: 'ana',
  changed_fields: ['status'], old_data: { status: 'a' }, new_data: { status: 'b' } };

async function open(page: Page, url: string) {
  await installMockApi(page, makeUserSession(['superadmin']), ({ route, path, method }) => {
    if (method !== 'GET' || !path.startsWith('/api/admin/')) return false;
    const body = path === '/api/admin/owner-payouts/review' ? [review] : path === '/api/admin/consoles' ? [console_] : path === '/api/admin/audit' ? [audit]
      : path === '/api/admin/permission-profiles' ? { profiles: [], catalog: [] } : path === '/api/admin/users' ? [{ id: 'u2', username: 'ana', full_name: 'Ana', email: 'a@b.com', roles: ['client'], status: 'active' }] : [];
    route.fulfill({ json: body });
    return true;
  });
  await page.goto(url);
}

for (const [url, text] of [['/admin/repasses', 'LP-AAAAAA'], ['/admin/consoles', 'Console da sala'], ['/admin/auditoria', 'ana']] as const) {
  test(`A6 e A7: ${url} vira cartões no tablet`, async ({ page }) => {
    await page.setViewportSize({ width: 820, height: 1180 });
    await open(page, url);
    const table = page.locator('.table-wrap', { hasText: text }).first();
    await expect(table).toBeVisible();
    expect((await table.locator('thead').boundingBox())!.width).toBeLessThanOrEqual(1);
    expect(await table.evaluate((el) => el.scrollWidth <= el.clientWidth + 1)).toBe(true);
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  });

  test(`A6 e A7: ${url} continua em tabela no computador`, async ({ page }) => {
    await page.setViewportSize({ width: 1440, height: 900 });
    await open(page, url);
    const header = page.locator('.table-wrap', { hasText: text }).first().locator('thead');
    expect((await header.boundingBox())!.width).toBeGreaterThan(200);
  });
}

test('A12: Excluir fica separado no fim do menu do usuário', async ({ page }) => {
  await open(page, '/admin/usuarios');
  await page.getByRole('button', { name: 'Ações de ana' }).click();
  const last = page.getByRole('menuitem').last();
  await expect(last).toHaveText('Excluir');
  expect(await last.evaluate((el) => getComputedStyle(el).borderTopStyle)).toBe('solid');
});
